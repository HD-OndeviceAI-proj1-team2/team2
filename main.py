"""
라즈베리파이 메인 루프

  [열화상 스레드] ── 최근 픽셀 온도 배열 저장 ──┐
  [AI 카메라 스레드] ─ 최근 작업자 수·불 저장 ──┼─▶ 판단 루프 (TICK_SEC마다) ─▶ 하드웨어 / 관제실
  [가스 센서] ─────── 루프에서 직접 읽기 ───────┤   input/pcf8591.py
  [리셋 버튼] ─────── 인터럽트로 '눌림' 표시 ───┘   input/switch.py

판단(software) → HardwareCommand → 딕셔너리로 바꿔서 → 하드웨어(output) HardwareController로 전달

입력 데이터 (software/models.py FrameInput)
  temps     : 열화상 전체 픽셀 온도 [행][열] ℃          ← input/thermal_camera.py (좌우 반전 설정 적용)
  fires     : [FireObject(바닥 가운데 좌표, 신뢰도)]     ← input/rgb_camera.py (IMX500)
  workers   : 작업자 수                                  ← input/rgb_camera.py
  batteries : [Battery(id, 모서리 4개)] 카메라 픽셀      ← calibration/thermal_to_rgb.json (보정 웹 3번 탭)

센서·카메라 고장 (REQ-010): 프로그램을 멈추지 않고 그 데이터만 빼고 판단을 계속한다.
  - AI 카메라 결과가 decision.fault_sec보다 오래되면 불·작업자를 '없음'으로 본다 (예전 불 좌표로 분사하지 않게)
  - 고장이 생기거나 풀리면 화면에 출력한다
"""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import yaml

from calibration.thermal_to_rgb import ThermalToRgb      # 열화상 픽셀 → RGB 픽셀, 배터리 영역 (thermal_to_rgb.json)
from input.pcf8591 import PCF8591                  # 가스 센서 (0~255)
from input.rgb_camera import RGBCamera             # IMX500 AI 카메라 (작업자·불)
from input.sensor_config import GAS_CHANNEL, I2C_BUS, SWITCH_PIN
from input.switch import Switch                    # 리셋 버튼
from input.thermal_camera import ThermalCamera     # MLX90640 열화상
from output.output_controller import HardwareController
from software import (Battery, Config, ControlRoomBoard, FrameInput,
                      HardwareCommand, HardwareLink, SafetyEngine)

# DB: ~/safety_db/database.py의 save_event (기록용. 없으면 저장 없이 실행)
sys.path.insert(0, str(Path.home() / "safety_db"))
try:
    from database import save_event
except ImportError as e:
    save_event = None
    print(f"[DB] database.py를 불러오지 못해 기록 없이 실행합니다 ({e})")

STAGE_NAMES = {0: "NORMAL", 1: "CHECK", 2: "WARNING", 3: "DANGER"}

ROOT_DIR = Path(__file__).resolve().parent
CONFIG_PATH = ROOT_DIR / "config.yaml"

RETRY_SEC = 1.0         # 센서 연결·읽기에 실패하면 이만큼 쉬고 다시 시도 (판단 기준값 아님)


def load_config() -> dict:
    with open(CONFIG_PATH, encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_batteries(conv: ThermalToRgb) -> list:
    """보정 파일의 배터리 영역(카메라 픽셀 점 4개) → Battery 목록. 위치가 고정이라 시작할 때 한 번만 읽음"""
    batteries = []
    for z in conv.battery_zones:
        if len(z.corners) != 4:
            print(f"[보정] 배터리 {z.id} 영역의 점이 {len(z.corners)}개라 건너뜁니다 (4개 필요)")
            continue
        batteries.append(Battery(z.id, tuple((float(x), float(y)) for x, y in z.corners)))
    return batteries


# ======================================================================
# 센서 데이터 보관
# ======================================================================
class SensorHub:
    """열화상·AI 카메라 스레드가 쓰고, 판단 루프가 snapshot()으로 읽는다."""

    def __init__(self, batteries: list) -> None:
        self._lock = threading.Lock()
        # TODO(확인 필요): 첫 열화상 프레임 전 자리값. FrameInput.temps가 None을 받을 수 없어서 남겨 둠
        #   (AGENTS.md 4-1 '값이 없으면 None'과 다름 → 판단 코드가 None을 받도록 바꿀지 팀에서 결정)
        self.temps = [[25.0] * 32 for _ in range(24)]
        self.fires: list = []
        self.workers = 0
        self.batteries: list = list(batteries)
        self.updated = {"thermal": None, "vision": None}   # 마지막으로 데이터가 들어온 시각 (monotonic)
        self.errors = {"thermal": None, "vision": None}    # 마지막 오류 문구 (없으면 None)

    def set_thermal(self, temps) -> None:
        with self._lock:
            self.temps = temps
            self.updated["thermal"], self.errors["thermal"] = time.monotonic(), None

    def set_vision(self, workers: int, fires: list) -> None:
        with self._lock:
            self.workers, self.fires = workers, fires
            self.updated["vision"], self.errors["vision"] = time.monotonic(), None

    def set_error(self, name: str, message: str) -> None:
        with self._lock:
            self.errors[name] = message

    def snapshot(self, now: float, max_age: float) -> FrameInput:
        """판단에 넘길 한 프레임. AI 카메라 결과가 max_age초보다 오래됐으면 불·작업자 없음으로 봄"""
        with self._lock:
            t = self.updated["vision"]
            fresh = t is not None and now - t <= max_age
            return FrameInput(self.temps,
                              list(self.fires) if fresh else [],
                              self.workers if fresh else 0,
                              list(self.batteries))

    def faults(self, now: float, max_age: float) -> dict:
        """{"thermal": 고장 이유 또는 None, "vision": ...}. 데이터가 max_age초 넘게 안 들어오면 고장"""
        with self._lock:
            result = {}
            for name, t in self.updated.items():
                if t is not None and now - t <= max_age:
                    result[name] = None
                else:
                    result[name] = self.errors[name] or ("데이터 없음" if t is None else
                                                         f"{now - t:.0f}초째 데이터 없음")
            return result


def thermal_thread(hub: SensorHub, camera: ThermalCamera) -> None:
    """열화상 전체 픽셀 [행][열] (℃)을 계속 읽어 hub에 넣음. 연결이 안 되면 RETRY_SEC마다 다시 시도"""
    while True:
        try:
            camera.open()
            hub.set_thermal(camera.read())       # 새 프레임이 나올 때까지 기다림 (refresh_hz)
        except ValueError as e:                  # MLX90640은 가끔 ValueError → 바로 다시 읽으면 됨
            hub.set_error("thermal", f"열화상 읽기 오류: {e}")
        except Exception as e:                   # 라이브러리 없음·배선·I2C 오류 → 닫고 다시 연결
            hub.set_error("thermal", f"열화상 오류: {e}")
            camera.close()
            time.sleep(RETRY_SEC)


def vision_thread(hub: SensorHub, camera: RGBCamera) -> None:
    """AI 카메라의 작업자 수·불 목록을 계속 읽어 hub에 넣음"""
    while True:
        try:
            camera.open()
            data = camera.get_vision_data()      # (작업자 수, [FireObject...]) 또는 None(아직 추론 결과 없음)
            if data is not None:
                workers, fires = data
                hub.set_vision(workers, fires)
        except Exception as e:
            hub.set_error("vision", f"AI 카메라 오류: {e}")
            try:
                camera.close()
            except Exception:
                pass
            time.sleep(RETRY_SEC)


# ======================================================================
# DB 기록: 전체 단계가 바뀔 때마다 한 줄
# ======================================================================
def save_level_change(prev_level, decision, frame, reset, response_time_ms) -> None:
    """저장에 실패해도 판단·하드웨어는 계속 돈다."""
    if save_event is None:
        return

    # 왜 바뀌었는지
    if reset and decision.level == 0:
        reasons = ["RESET"]
    else:
        reasons = [c.upper() for c in decision.causes]          # "TEMP", "GAS"
        if decision.hardware.fire_present:
            reasons.append("FIRE")
        reasons = reasons or ["STAGE_CHANGED"]

    # 가장 뜨거운 ROI 온도 (ROI가 없으면 None)
    roi_temp = max((r.max_temp for r in decision.rois), default=None)

    try:
        event_id = save_event(
            timestamp=time.time(),
            prev_stage=STAGE_NAMES[int(prev_level)],
            new_stage=STAGE_NAMES[int(decision.level)],
            reasons=reasons,
            fire_roi_temp=None if roi_temp is None else round(roi_temp, 1),
            worker_count=frame.workers,
            response_time_ms=round(response_time_ms, 2),
        )
        print(f"[DB] 저장 ID={event_id}: {STAGE_NAMES[int(prev_level)]} → "
              f"{STAGE_NAMES[int(decision.level)]} {reasons}")
    except Exception as e:
        print(f"[DB] 저장 실패: {e}")


# ======================================================================
# 판단 결과 → 하드웨어 딕셔너리
# ======================================================================
def to_hw_dict(cmd: HardwareCommand) -> dict:
    """output_controller.py가 읽는 키에 맞춘 딕셔너리."""
    return {
        "level": int(cmd.level),                                   # 0 정상, 1 CHECK, 2 경보, 3 대피
        "cause": ",".join(cmd.causes) or None,                     # "temp" / "gas" / "temp,gas"
        "workers_present": cmd.workers_present,                    # True / False / None(모름)
        "fire_present": cmd.fire_present,
        "fire_points": [list(p) for p in cmd.fire_points] if cmd.fire_points else None,
        "fire_cleared": cmd.fire_cleared,
    }


# ======================================================================
def main() -> None:
    cfg = load_config()
    tick_sec = float(cfg["loop_interval_sec"])          # 판단 주기 (config.yaml)
    fault_sec = float(cfg["decision"]["fault_sec"])     # 이 시간 넘게 데이터가 없으면 고장
    rgb_size = (int(cfg["rgb"]["width"]), int(cfg["rgb"]["height"]))

    # 열화상 → RGB 좌표 보정 파일 불러오기 (행렬 + 배터리 영역)
    conv = ThermalToRgb.load(
        str(ROOT_DIR / cfg["calibration"]["file"]),
        rgb_size=rgb_size
    )

    if conv is None:
        raise RuntimeError(
            "열화상 좌표 보정 파일을 불러올 수 없습니다."
        )

    print("[보정] 열화상 → RGB 좌표 변환 준비 완료")

    batteries = load_batteries(conv)
    if len(batteries) != int(cfg["calibration"]["battery_count"]):
        print(f"[보정] 배터리 영역이 {len(batteries)}개입니다 (config.yaml battery_count "
              f"{cfg['calibration']['battery_count']}개). 보정 웹 3번 탭에서 확인하세요")

    thermal_cam = ThermalCamera(cfg["thermal"]["refresh_hz"],
                                flip_horizontal=bool(cfg["thermal"].get("flip_horizontal", False)))
    rgb_cam = RGBCamera(
        model_path=str(ROOT_DIR / cfg["vision"]["imx500_model_path"]),
        width=rgb_size[0], height=rgb_size[1], fps=int(cfg["rgb"]["fps"]),
        threshold=min(float(cfg["vision"]["worker_min_conf"]), float(cfg["vision"]["fire_min_conf"])),
    )

    engine = SafetyEngine(Config(), conv.toRgb)
    hub = SensorHub(batteries)
    board = ControlRoomBoard()          # 웹 서버가 board.status(), board.events_since(seq)를 읽음
    hw = HardwareController()           # 프로그램 시작할 때 한 번만 생성
    adc = PCF8591(bus_number=I2C_BUS)    # 가스 센서 (input/sensor_config.py의 I2C 버스)
    reset_switch = Switch(SWITCH_PIN)    # 리셋 버튼 (GPIO16)

    def send_to_hardware(cmd: HardwareCommand) -> None:
        data = to_hw_dict(cmd)
        print(f"[HW] → {data}")
        hw.handle_command(data)

    link = HardwareLink(send_to_hardware)   # 값이 바뀔 때만 send_to_hardware 호출

    # 열화상, AI 카메라의 데이터를 각각 독립적으로 수집
    threading.Thread(target=thermal_thread, args=(hub, thermal_cam), daemon=True).start()
    threading.Thread(target=vision_thread, args=(hub, rgb_cam), daemon=True).start()

    prev_level = 0                          # 시작은 정상(0)
    prev_faults: dict = {}
    next_tick = time.monotonic()
    try:
        while True:
            now = time.monotonic()
            try:
                gas = adc.read(GAS_CHANNEL)  # 0~255
            except OSError:                  # I2C 통신 실패 → 이번 회차만 가스 값 없음
                gas = None
            reset = reset_switch.was_pressed()
            if reset:
                print("[리셋 버튼] 눌림 → 대피·CHECK 해제")

            # 센서 고장: 단계는 바꾸지 않고 상태가 바뀔 때만 알림 (REQ-010, ADR-0005)
            faults = hub.faults(now, fault_sec)
            for name, why in faults.items():
                if why != prev_faults.get(name, "시작"):
                    print(f"[고장] {name}: {why}" if why else f"[복구] {name} 데이터 정상")
            prev_faults = faults

            frame = hub.snapshot(now, fault_sec)
            t0 = time.perf_counter()
            decision = engine.step(frame, gas, now, reset_pressed=reset)
            link.apply(decision.hardware)   # 판단 결과가 바뀌었으면 하드웨어로 전달
            response_ms = (time.perf_counter() - t0) * 1000   # 판단 + 하드웨어 전달 시간

            hw.update()                     # 하드웨어 한 단계 진행 (카운트다운, 분사 등)

            if int(decision.level) != prev_level:               # 전체 단계가 바뀌면 DB에 기록
                save_level_change(prev_level, decision, frame, reset, response_ms)
                prev_level = int(decision.level)

            board.publish(decision, gas)    # 관제실 로그 출력

            next_tick += tick_sec
            time.sleep(max(0.0, next_tick - time.monotonic()))
    except KeyboardInterrupt:
        print()
    finally:
        hw.close()                          # 펌프부터 모든 장치 끄고 핀 반납
        reset_switch.close()
        adc.close()
        for cam in (thermal_cam, rgb_cam):  # 카메라 정리 (실패해도 종료는 계속)
            try:
                cam.close()
            except Exception as e:
                print(f"[종료] {cam.name} 카메라 닫기 실패: {e}")
        print("종료 (모든 장치 OFF)")


if __name__ == "__main__":
    main()
