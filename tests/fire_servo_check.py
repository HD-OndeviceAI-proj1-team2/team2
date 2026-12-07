# 불 감지 → 서보 추적 단계별 점검 (실제 하드웨어, 펌프는 켜지 않음)
#
# 본 프로그램(main.py)과 같은 코드로 아래 단계를 하나씩 출력해서, 어디서 끊기는지 찾는다.
#   ① AI 카메라가 불을 찾았나        (input/rgb_camera.py read())
#   ② 불 좌표가 화면 안 제자리에 있나 (박스 좌표 해석)
#   ③ 그 자리 열화상 온도가 기준을 넘나 (software/roi_manager.py와 같은 계산: 반지름 FIRE_PROBE_PX 안 최고 온도 > T_FIRE)
#   ④ 조준 계산이 되나, 서보가 그 각도로 움직이나 (calibration/servo_aim.json)
#
# 실행 (프로젝트 폴더에서, main.py와 보정 웹은 끈 상태):
#   python3 tests/fire_servo_check.py              # 열화상 확인을 통과한 불만 조준 (본 프로그램과 같은 조건)
#   python3 tests/fire_servo_check.py --no-thermal # 열화상 확인 없이 불만 보이면 조준 (서보 추적만 따로 확인)
#   python3 tests/fire_servo_check.py --seconds 120
#
# 확인용 사진: logs/fire_servo_check.jpg (2초마다)
#   빨강 = 불 박스, 자홍 점 = 조준점(박스 바닥 가운데), 청록 선 = 열화상이 보는 영역
#   → 불이 청록 선 밖에 있으면 온도를 잴 수 없어 ③에서 막힘
#
# 안전: 펌프는 켜지 않지만 펌프 선은 빼 두세요. 라이터는 10초 안쪽으로, 종이·배선·가스 센서 근처 금지.

import argparse
import os
import sys
import time

# tests 폴더 안에서 실행해도 프로젝트 폴더의 모듈을 가져올 수 있게 함
PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_DIR)

import yaml  # noqa: E402

from calibration.servo_aim import loadAimCalculator  # noqa: E402
from calibration.thermal_to_rgb import ThermalToRgb  # noqa: E402
from output import actuators_config  # noqa: E402
from output.servo import Servo  # noqa: E402
from software.config import Config  # noqa: E402
from software.thermal import ThermalMap  # noqa: E402

INTERVAL_SEC = 0.3        # 읽기·출력 주기 (초)
SNAPSHOT_SEC = 2.0        # 확인용 사진 저장 주기 (초)
DETACH_SEC = 0.7          # 서보가 멈춘 뒤 신호를 끊는 시간 (떨림 방지)
AIM_FILE = os.path.join(PROJECT_DIR, actuators_config.AIM_CALIBRATION_FILE)
SNAPSHOT = os.path.join(PROJECT_DIR, "logs", "fire_servo_check.jpg")   # logs/는 깃에 안 올라감


def thermalOutline(conv):
    """열화상 화면 테두리(32x24)를 카메라 픽셀 점 목록으로"""
    pts = []
    for x in range(0, 33, 4):
        pts.append(conv.toRgb(x, 0))
    for y in range(0, 25, 4):
        pts.append(conv.toRgb(32, y))
    for x in range(32, -1, -4):
        pts.append(conv.toRgb(x, 24))
    for y in range(24, -1, -4):
        pts.append(conv.toRgb(0, y))
    return pts


def saveSnapshot(frame, detections, outline):
    """불 박스(빨강)·조준점(자홍)·열화상 영역(청록)을 그려 저장 (cv2는 여기서 import)"""
    import cv2
    import numpy as np
    img = frame.copy()
    cv2.polylines(img, [np.array(outline, np.int32)], True, (255, 255, 0), 1)
    for d in detections:
        x1, y1, x2, y2 = d["bbox"]
        color = (0, 0, 255) if d["class"] == "fire" else (0, 200, 0)
        cv2.rectangle(img, (x1, y1), (x2, y2), color, 2)
        cv2.putText(img, f"{d['class']} {d['conf']:.2f}", (x1, max(15, y1 - 5)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1)
        if d["class"] == "fire":
            px, py = d["point"]
            cv2.circle(img, (int(px), int(py)), 6, (255, 0, 255), -1)
    os.makedirs(os.path.dirname(SNAPSHOT), exist_ok=True)
    cv2.imwrite(SNAPSHOT, img)


def main():
    p = argparse.ArgumentParser(description="불 감지 → 서보 추적 단계별 점검 (펌프 안 켬)")
    p.add_argument("--no-thermal", action="store_true", help="열화상 확인 없이 불만 보이면 조준")
    p.add_argument("--seconds", type=float, default=60.0, help="실행 시간 (초)")
    args = p.parse_args()

    with open(os.path.join(PROJECT_DIR, "config.yaml"), encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    size = (int(cfg["rgb"]["width"]), int(cfg["rgb"]["height"]))
    c = Config()                                   # 본 프로그램과 같은 판단 기준값

    # ---- 보정 파일 ----
    aim = loadAimCalculator(AIM_FILE, rgb_size=size)
    if aim is None:
        print("[④ 막힘] 조준 보정 파일을 쓸 수 없습니다: " + AIM_FILE)
        print("        python3 -m calibration.servo_aim_web 으로 보정하거나 백업한 servo_aim.json을 복사하세요")
        return
    conv = ThermalToRgb.load(os.path.join(PROJECT_DIR, cfg["calibration"]["file"]), rgb_size=size)
    if conv is None and not args.no_thermal:
        print("[③ 막힘] 열화상 보정 파일을 쓸 수 없습니다. --no-thermal 로 서보만 먼저 확인할 수 있습니다")
        return

    # ---- 장치 ----
    from input.rgb_camera import RGBCamera
    from input.thermal_camera import ThermalCamera
    cam = RGBCamera(os.path.join(PROJECT_DIR, cfg["vision"]["imx500_model_path"]), size[0], size[1],
                    int(cfg["rgb"]["fps"]), threshold=float(cfg["vision"]["fire_min_conf"]),
                    bbox_normalization=cfg["vision"].get("bbox_normalization"),
                    bbox_order=cfg["vision"].get("bbox_order"))
    thermal = None if args.no_thermal else ThermalCamera(
        cfg["thermal"]["refresh_hz"], flip_horizontal=bool(cfg["thermal"].get("flip_horizontal", False)))
    tmap = ThermalMap(conv.toRgb) if conv else None
    outline = thermalOutline(conv) if conv else []
    servo = Servo(actuators_config.SERVO_PIN, min_pulse=actuators_config.SERVO_MIN_PULSE,
                  max_pulse=actuators_config.SERVO_MAX_PULSE, aim=aim, detach_sec=DETACH_SEC)

    print(f"불 신뢰도 기준 {cam.threshold} | 열화상 확인 {'끔' if args.no_thermal else f'켬 (반지름 {c.FIRE_PROBE_PX:.0f}px 안 > {c.T_FIRE}℃)'}")
    print(f"확인용 사진: {SNAPSHOT} ({SNAPSHOT_SEC:.0f}초마다)  /  끝내려면 Ctrl+C\n")
    last_snap, last_line = 0.0, None
    end = time.monotonic() + args.seconds
    try:
        cam.open()
        if thermal:
            thermal.open()
        while time.monotonic() < end:
            data = cam.read()
            temps = None
            if thermal:
                try:
                    temps = thermal.read()
                    tmap.load(temps)
                except ValueError:                 # MLX90640은 가끔 읽기 오류 → 다음 회차에 다시
                    temps = None
            now = time.monotonic()
            if now - last_snap >= SNAPSHOT_SEC:
                saveSnapshot(data["frame"], data.get("detections") or [], outline)
                last_snap = now

            if not data["valid"]:
                line = "[① 대기] AI 추론 결과가 아직 없음"
            else:
                fires = [d for d in data["detections"] if d["class"] == "fire"]
                workers = data["workers"]
                if not fires:
                    line = f"[① 막힘] 불 없음 (작업자 {workers}명)"
                else:
                    best = max(fires, key=lambda d: d["conf"])
                    px, py = best["point"]
                    line = f"불 {best['conf']:.2f} 조준점 ({px:.0f}, {py:.0f})"
                    if not (0 <= px <= size[0] and 0 <= py <= size[1]):
                        line = "[② 막힘] " + line + " ← 화면 밖. 박스 좌표 해석 문제 (config.yaml vision.bbox_*)"
                    else:
                        ok = True
                        if thermal and temps is not None:
                            t = tmap.max_in_circle((px, py), c.FIRE_PROBE_PX)
                            hot = max(map(max, temps))
                            ok = t > c.T_FIRE
                            line += f" | 그 자리 {t:.0f}℃ (열화상 최고 {hot:.0f}℃)"
                            if not ok:
                                line = "[③ 막힘] " + line + (
                                    f" ← {c.T_FIRE:.0f}℃ 이하라 오감지로 버려짐"
                                    + (" (불이 열화상 영역 밖이거나 보정이 어긋남)" if hot > c.T_FIRE else ""))
                        elif thermal:
                            line += " | 열화상 읽기 실패"
                            ok = False
                        if ok:
                            r = servo.aim_at(px, py)
                            if r is None:
                                line = "[④ 막힘] " + line + " ← 바닥 좌표로 바꿀 수 없음 (서보 보정 확인)"
                            elif r["out_of_range"]:
                                line = ("[④ 막힘] " + line + f" | 필요 {r['command']:+.0f}° ← 서보 범위 밖 "
                                        "(본 프로그램은 분사 안 함)")
                            else:
                                line = (f"[OK] {line} | 바닥 ({r['floor'][0]:.1f}, {r['floor'][1]:.1f})cm "
                                        f"| 서보 {r['angle']:+.0f}°")
                    if workers:
                        line += f" | 작업자 {workers}명 (본 프로그램은 인터록으로 조준 안 함)"
            if line != last_line:
                print(line)
                last_line = line
            time.sleep(INTERVAL_SEC)
    except KeyboardInterrupt:
        print()
    finally:
        servo.close()
        cam.close()
        if thermal:
            thermal.close()
        print("끝 (서보 반납, 카메라 종료)")


if __name__ == "__main__":
    main()
