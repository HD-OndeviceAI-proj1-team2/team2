# 불 끄기 시험: 불을 감지하면 서보가 불 좌표로 돌고, 물을 뿌려 끈다 (실제 하드웨어)
#
# 흐름 (본 프로그램 main.py와 같은 판단·조준 코드, 분사 순서는 DOC-02 REQ-031·038)
#   1. AI 카메라가 불을 찾음 → 불 박스 바닥 가운데 좌표 (input/rgb_camera.py)
#   2. 그 자리 열화상 온도가 T_FIRE를 넘는지 확인. 아니면 오감지로 무시 (software/roi_manager.py와 같은 계산)
#   3. 서보가 그 좌표로 조준 (calibration/servo_aim.json, 불 높이 FIRE_HEIGHT_CM 보정은 본 프로그램과 같음)
#   4. 불이 FIRE_CONFIRM_SEC 동안 계속 보이면 "5초 뒤 물 분사" 안내 → COUNTDOWN_SEC 동안 계속 조준
#      (이때부터 분사가 끝날 때까지 서보를 붙잡음: 힘이 풀린 서보는 물 압력·호스에 밀림)
#   5. 펌프 ON. 불이 움직이면 서보가 따라감
#   6. 불이 FIRE_GONE_SEC 동안 안 보이면 펌프 OFF (최소 MIN_SPRAY_SEC 분사) → 서보 중앙 → 다시 1번부터
#   안전장치: 한 번 분사는 PUMP_MAX_SEC까지, 최대 SPRAY_MAX_COUNT회 (본 프로그램과 같은 값)
#
# 실행 (프로젝트 폴더에서, main.py와 보정 웹은 끈 상태):
#   python3 tests/fire_servo_check.py                # 끝내려면 Ctrl+C
#   python3 tests/fire_servo_check.py --no-thermal   # 열화상 확인 없이 불만 보이면 조준·분사
#   python3 tests/fire_servo_check.py --seconds 300
#
# 확인용 사진: logs/fire_servo_check.jpg (2초마다)
#   빨강 = 불 박스, 자홍 점 = 조준점(박스 바닥 가운데), 청록 선 = 열화상이 보는 영역
#
# 펌프 연결에 맞춰 아래 PWM_FREQUENCY를 정하세요.
#   릴레이 모듈    : None (켜기/끄기만, 항상 100%). PWM을 주면 릴레이 접점이 망가짐
#   ULN2003·MOSFET : 500  (분사표로 거리에 맞게 세기 조절)
#   LOW에서 켜지는 릴레이면 output/actuators_config.py의 PUMP_ACTIVE_HIGH = False
#
# 안전
#   - 불은 바닥에 둔 캔들(촛불)로. 종이·배선·가스 센서 근처 금지.
#   - 펌프는 물에 잠근 상태로. 라즈베리파이·릴레이·어댑터는 노즐 반대편에 두고 바닥에 수건.
#   - Ctrl+C·오류로 끝나도 펌프는 꺼짐 (finally에서 펌프부터 끔).

import argparse
import os
import sys
import time

# tests 폴더 안에서 실행해도 프로젝트 폴더의 모듈을 가져올 수 있게 함
PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_DIR)

import yaml  # noqa: E402

from calibration.servo_aim import loadAimCalculator, loadSprayTable  # noqa: E402
from calibration.thermal_to_rgb import ThermalToRgb  # noqa: E402
from output import actuators_config  # noqa: E402
from output.output_controller import (  # noqa: E402  분사 시간·불 높이 값은 본 프로그램과 같은 값을 씀
    COUNTDOWN_SEC, FIRE_CONFIRM_SEC, FIRE_HEIGHT_CM, HOME_ANGLE, PUMP_MAX_SEC, SPRAY_MAX_COUNT, SPRAY_TABLE,
)
from output.servo import Servo  # noqa: E402
from output.water_pump import WaterPump  # noqa: E402
from software.config import Config  # noqa: E402
from software.thermal import ThermalMap  # noqa: E402

PWM_FREQUENCY = None      # 펌프 PWM 주파수(Hz). 릴레이 모듈이면 None, ULN2003·MOSFET이면 500 (위 설명 참고)
MIN_SPRAY_SEC = 0.5       # 한 번 켜면 최소 이 시간(초)은 분사 (DOC-02, REQ-038)
INTERVAL_SEC = 0.3        # 읽기 주기 (초)
SNAPSHOT_SEC = 2.0        # 확인용 사진 저장 주기 (초)
DETACH_SEC = 0.7          # 서보가 멈춘 뒤 신호를 끊는 시간 (떨림 방지)
AIM_FILE = os.path.join(PROJECT_DIR, actuators_config.AIM_CALIBRATION_FILE)
SNAPSHOT = os.path.join(PROJECT_DIR, "logs", "fire_servo_check.jpg")   # logs/는 깃에 안 올라감


class FireFighter:
    """불 좌표로 서보를 돌리고 물을 뿌림. 매 회차 step(불 좌표 또는 None, 지금 시각)을 부름.

    상태: 감시 → 카운트다운 → 분사 → 감시 (분사 SPRAY_MAX_COUNT회를 다 쓰면 분사한도)
    """

    def __init__(self, servo, pump, gone_sec):
        self.servo = servo
        self.pump = pump
        self.gone_sec = gone_sec       # 불이 이 시간(초) 연속으로 안 보이면 꺼진 것으로 봄 (물에 가려 깜빡이는 것 흡수)
        self.state = "감시"
        self.seen_since = None         # 불이 계속 보이기 시작한 시각
        self.gone_since = None         # 불이 안 보이기 시작한 시각
        self.t0 = 0.0                  # 카운트다운 / 분사 시작 시각
        self.last_count = None
        self.count = 0                 # 분사 횟수
        self.servo.move(HOME_ANGLE)    # 시작할 때는 각도 값과 상관없이 실제로 중앙으로 보냄

    def step(self, point, now):
        """point: 열화상 확인까지 통과한 불 좌표 (x, y) 카메라 픽셀. 불이 없으면 None
        돌려주는 값: 조준 결과 dict (서보 각도 등) 또는 None"""
        aim = self._aim(point) if point is not None else None
        seen = point is not None

        if seen:
            self.gone_since = None
        elif self.gone_since is None:
            self.gone_since = now
        gone = not seen and now - self.gone_since >= self.gone_sec

        if self.state == "분사한도":
            self._home()
            return aim

        # 불은 보이는데 조준할 수 없음(서보 범위 밖 등) → 엉뚱한 곳에 뿌리지 않게 바로 멈춤
        if seen and aim is None:
            if self.state == "분사":
                self._stopSpray("조준할 수 없는 곳으로 불이 옮겨 감 → 펌프 OFF")
            elif self.state == "카운트다운":
                self.servo.hold(False)
                self._go("감시", "조준할 수 없는 곳 → 카운트다운 취소")
            self.seen_since = None
            return None

        if self.state == "감시":
            if not seen:
                self.seen_since = None
                self._home()
            else:
                if self.seen_since is None:
                    self.seen_since = now
                if now - self.seen_since >= FIRE_CONFIRM_SEC:
                    self.servo.hold(True)          # 분사가 끝날 때까지 서보를 붙잡음
                    self.t0, self.last_count = now, None
                    self._go("카운트다운", f"불 확인! {COUNTDOWN_SEC}초 뒤 물 분사합니다 "
                                         f"(펌프에서 {aim['distance']:.0f} cm)")

        elif self.state == "카운트다운":
            if gone:
                self._home()
                self._go("감시", "카운트다운 중 불 사라짐 → 분사 취소, 서보 중앙")
                return aim
            left = COUNTDOWN_SEC - int(now - self.t0)
            if left > 0 and left != self.last_count:
                print(f"    [불 끄기] {left}")
                self.last_count = left
            if now - self.t0 >= COUNTDOWN_SEC and seen:
                if self.pump.on(self.pump.power_for(aim["distance"])):
                    self.count += 1
                    self.t0 = now
                    self._go("분사", f"펌프 ON {self.pump.power * 100:.0f}% "
                                    f"(서보 {aim['angle']:+.0f}°, {self.count}/{SPRAY_MAX_COUNT}회)")

        elif self.state == "분사":
            if not self.pump.is_on:
                # WaterPump가 PUMP_MAX_SEC가 지나 저절로 끔. off()를 불러야 다음에 다시 켤 수 있음
                self._stopSpray(f"안전장치: {PUMP_MAX_SEC:.0f}초 초과 → 펌프 강제 OFF")
            elif gone and now - self.t0 >= MIN_SPRAY_SEC:
                self._stopSpray(f"불 꺼짐 → 펌프 OFF (분사 {now - self.t0:.1f}초)")
            elif seen:
                self.pump.on(self.pump.power_for(aim["distance"]))   # 불이 움직이면 세기만 거리에 맞게
        return aim

    def _aim(self, point):
        """서보를 불 좌표로. 분사해도 되는 조준이면 결과 dict, 아니면 None"""
        r = self.servo.aim_at(point[0], point[1], height=FIRE_HEIGHT_CM)
        if r is None or r["out_of_range"]:
            return None
        return r

    def _home(self):
        """서보 중앙 (붙잡기도 풂). 이미 중앙이면 다시 보내지 않음 (매번 보내면 신호가 안 끊겨 떨림)"""
        self.servo.hold(False)
        if self.servo.angle != HOME_ANGLE:
            self.servo.move(HOME_ANGLE)

    def _stopSpray(self, msg):
        self.pump.off()
        self.seen_since = self.gone_since = None
        self._home()
        if self.count >= SPRAY_MAX_COUNT:
            self._go("분사한도", f"{msg}. 분사 {SPRAY_MAX_COUNT}회를 다 써서 더 뿌리지 않음 (다시 하려면 재실행)")
        else:
            self._go("감시", msg + ", 서보 중앙. 불이 다시 보이면 안내부터 다시")

    def _go(self, state, msg):
        self.state = state
        print(f"    [불 끄기] {state}: {msg}")


def findFire(data, tmap, temps, c, size):
    """카메라 결과에서 가장 확실한 불을 골라 (좌표 또는 None, 상태 설명)을 돌려줌.
    temps가 None이 아니면 그 자리 열화상 온도가 T_FIRE를 넘어야 진짜 불로 봄."""
    if not data["valid"]:
        return None, "AI 추론 결과 기다리는 중"
    fires = [d for d in data["detections"] if d["class"] == "fire"]
    workers = f" | 작업자 {data['workers']}명 (표시용)" if data["workers"] else ""
    if not fires:
        return None, "불 없음" + workers
    best = max(fires, key=lambda d: d["conf"])
    px, py = best["point"]
    msg = f"불 {best['conf']:.2f} ({px:.0f}, {py:.0f})"
    if not (0 <= px <= size[0] and 0 <= py <= size[1]):
        return None, msg + " ← 화면 밖 좌표. config.yaml의 vision.bbox_* 확인" + workers
    if temps is not None:
        t = tmap.max_in_circle((px, py), c.FIRE_PROBE_PX)
        msg += f" {t:.0f}℃"
        if t <= c.T_FIRE:
            return None, msg + f" ← {c.T_FIRE:.0f}℃ 이하라 오감지로 무시 (열화상 영역 밖이거나 보정 어긋남)" + workers
    return (px, py), msg + workers


def thermalOutline(conv):
    """열화상 화면 테두리(32x24)를 카메라 픽셀 점 목록으로"""
    pts = [conv.toRgb(x, 0) for x in range(0, 33, 4)]
    pts += [conv.toRgb(32, y) for y in range(0, 25, 4)]
    pts += [conv.toRgb(x, 24) for x in range(32, -1, -4)]
    pts += [conv.toRgb(0, y) for y in range(24, -1, -4)]
    return pts


def saveSnapshot(frame, detections, outline):
    """불 박스(빨강)·조준점(자홍)·열화상 영역(청록)을 그려 저장 (cv2는 여기서 import)"""
    import cv2
    import numpy as np
    img = frame.copy()
    if outline:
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
    p = argparse.ArgumentParser(description="불 감지 → 서보 조준 → 물 분사로 불 끄기")
    p.add_argument("--no-thermal", action="store_true", help="열화상 확인 없이 불만 보이면 조준·분사")
    p.add_argument("--seconds", type=float, default=600.0, help="실행 시간 (초)")
    args = p.parse_args()

    with open(os.path.join(PROJECT_DIR, "config.yaml"), encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    size = (int(cfg["rgb"]["width"]), int(cfg["rgb"]["height"]))
    c = Config()                                   # 본 프로그램과 같은 판단 기준값

    # ---- 보정 파일 ----
    aim = loadAimCalculator(AIM_FILE, rgb_size=size)
    if aim is None:
        print("조준 보정 파일을 쓸 수 없습니다: " + AIM_FILE)
        print("python3 -m calibration.servo_aim_web 으로 보정하거나 백업한 servo_aim.json을 복사하세요")
        return
    conv = ThermalToRgb.load(os.path.join(PROJECT_DIR, cfg["calibration"]["file"]), rgb_size=size)
    if conv is None and not args.no_thermal:
        print("열화상 보정 파일을 쓸 수 없습니다. --no-thermal 로 열화상 확인 없이 실행할 수 있습니다")
        return

    # ---- 장치 (펌프를 가장 먼저 만들어 꺼진 상태로 둠) ----
    from input.rgb_camera import RGBCamera
    from input.thermal_camera import ThermalCamera
    pump = WaterPump(actuators_config.PUMPS["pump1"], active_high=actuators_config.PUMP_ACTIVE_HIGH,
                     name="pump1", pwm_frequency=PWM_FREQUENCY,
                     spray_table=loadSprayTable(AIM_FILE) or SPRAY_TABLE, max_on_sec=PUMP_MAX_SEC)
    servo = Servo(actuators_config.SERVO_PIN, min_pulse=actuators_config.SERVO_MIN_PULSE,
                  max_pulse=actuators_config.SERVO_MAX_PULSE, aim=aim, detach_sec=DETACH_SEC)
    cam = RGBCamera(os.path.join(PROJECT_DIR, cfg["vision"]["imx500_model_path"]), size[0], size[1],
                    int(cfg["rgb"]["fps"]), threshold=float(cfg["vision"]["fire_min_conf"]),
                    bbox_normalization=cfg["vision"].get("bbox_normalization"),
                    bbox_order=cfg["vision"].get("bbox_order"))
    thermal = None if args.no_thermal else ThermalCamera(
        cfg["thermal"]["refresh_hz"], flip_horizontal=bool(cfg["thermal"].get("flip_horizontal", False)))
    tmap = ThermalMap(conv.toRgb) if conv else None
    outline = thermalOutline(conv) if conv else []

    pump_mode = "켜기/끄기만, 항상 100% (릴레이)" if PWM_FREQUENCY is None else f"PWM {PWM_FREQUENCY}Hz, 거리별 세기"
    thermal_mode = "끔" if args.no_thermal else f"켬 (조준점 반지름 {c.FIRE_PROBE_PX:.0f}px 안 > {c.T_FIRE:.0f}℃)"
    print(f"펌프 {pump_mode} | 열화상 확인 {thermal_mode} | 불 신뢰도 기준 {cam.threshold}")
    print("카메라 위치를 계산할 수 없어 불 높이 보정 없음" if aim.camera is None else
          f"카메라 렌즈 위치(바닥 보정으로 계산) ({aim.camera[0]:.1f}, {aim.camera[1]:.1f}) cm, "
          f"높이 {aim.camera[2]:.1f} cm · 불 높이 보정 {FIRE_HEIGHT_CM:g} cm")
    print(f"불 {FIRE_CONFIRM_SEC}초 확인 → 안내 후 {COUNTDOWN_SEC}초 → 분사 → 불이 {c.FIRE_GONE_SEC}초 안 보이면 OFF "
          f"(한 번 최대 {PUMP_MAX_SEC:.0f}초, {SPRAY_MAX_COUNT}회까지)")
    print(f"확인용 사진: {SNAPSHOT}  /  끝내려면 Ctrl+C\n")

    last_snap, last_line = 0.0, None
    end = time.monotonic() + args.seconds
    try:
        fighter = FireFighter(servo, pump, c.FIRE_GONE_SEC)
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
                except ValueError:                 # MLX90640은 가끔 읽기 오류 → 이번 회차는 불 확인 안 함
                    temps = None
            now = time.monotonic()

            if thermal and temps is None:
                point, msg = None, "열화상 읽기 실패"
            else:
                point, msg = findFire(data, tmap, temps, c, size)
            r = fighter.step(point, now)
            if point is not None:
                msg += (f" → 서보 {r['angle']:+.0f}° (바닥 {r['floor'][0]:.0f}, {r['floor'][1]:.0f} cm)" if r
                        else " → 조준할 수 없음 (서보 범위 밖이거나 보정 확인)")

            line = f"[{fighter.state}] {msg}"
            if line != last_line:
                print(line)
                last_line = line
            if now - last_snap >= SNAPSHOT_SEC:
                saveSnapshot(data["frame"], data.get("detections") or [], outline)
                last_snap = now
            time.sleep(INTERVAL_SEC)
    except KeyboardInterrupt:
        print()
    finally:
        pump.close()                               # 펌프부터 끄고 반납 (close가 off를 먼저 부름)
        servo.close()
        cam.close()
        if thermal:
            thermal.close()
        print("끝 (펌프 OFF, 서보 반납, 카메라 종료)")


if __name__ == "__main__":
    main()
