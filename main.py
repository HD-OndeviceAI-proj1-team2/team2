"""
라즈베리파이 메인 루프

  [열화상 스레드] ── 최근 픽셀 온도 배열 저장 ──┐
  [AI 카메라 스레드] ─ 최근 작업자 수·불 저장 ──┼─▶ 판단 루프 (TICK_SEC마다) ─▶ 하드웨어 / 관제실
  [가스 센서] ─────── 루프에서 직접 읽기 ───────┤   input/pcf8591.py
  [리셋 버튼] ─────── 인터럽트로 '눌림' 표시 ───┘   input/switch.py

판단(software) → HardwareCommand → 딕셔너리로 바꿔서 → 하드웨어(output) HardwareController로 전달

TODO 표시된 곳에 실제 센서 코드를 넣는다.
"""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

from calibration.thermal_to_rgb import ThermalToRgb      # 열화상 픽셀 → RGB 픽셀 (thermal_to_rgb.npy)
from input.pcf8591 import PCF8591                  # 가스 센서 (0~255)
from input.sensor_config import GAS_CHANNEL, I2C_BUS, SWITCH_PIN
from input.switch import Switch                    # 리셋 버튼
from output.output_controller import HardwareController
from software import (Battery, Config, ControlRoomBoard, FireObject, FrameInput,
                      HardwareCommand, HardwareLink, SafetyEngine)
from input.rgb_camera import RGBCamera

# DB: ~/safety_db/database.py의 save_event (기록용. 없으면 저장 없이 실행)
sys.path.insert(0, str(Path.home() / "safety_db"))
try:
    from database import save_event
except ImportError as e:
    save_event = None
    print(f"[DB] database.py를 불러오지 못해 기록 없이 실행합니다 ({e})")

STAGE_NAMES = {0: "NORMAL", 1: "CHECK", 2: "WARNING", 3: "DANGER"}

TICK_SEC = 0.5          # 0.5초 주기로 데이터를 읽고 판단

# 좌표 보정 설정
ROOT_DIR = Path(__file__).resolve().parent

THERMAL_CALIB_PATH = (
    ROOT_DIR / "calibration" / "thermal_to_rgb.json"
)

RGB_SIZE = (640, 480)


# ======================================================================
# 센서 데이터 보관
# ======================================================================
class SensorHub:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.temps = [[25.0] * 32 for _ in range(24)]
        self.fires: list = []
        self.workers = 0
        self.batteries: list = []

    def set_thermal(self, temps) -> None:
        with self._lock:
            self.temps = temps

    def set_vision(self, workers: int, fires: list, batteries: list) -> None:
        with self._lock:
            self.workers, self.fires, self.batteries = workers, fires, batteries

    def snapshot(self) -> FrameInput:
        with self._lock:
            return FrameInput(self.temps, list(self.fires), self.workers, list(self.batteries))


def thermal_thread(hub: SensorHub) -> None:
    while True:
        # TODO: temps = 열화상 전체 픽셀 [행][열] (℃)
        # hub.set_thermal(temps)
        time.sleep(TICK_SEC)


def vision_thread(hub: SensorHub) -> None:
    while True:
        # TODO: AI 카메라 결과
        #   workers = worker 클래스 개수
        #   fires = [FireObject(바닥중앙, conf) for fire 클래스]
        #   batteries = [Battery(id, (모서리4개)) ...]
        # hub.set_vision(workers, fires, batteries)
        time.sleep(TICK_SEC)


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
    # 열화상 → RGB 좌표 보정 파일 불러오기
    conv = ThermalToRgb.load(
        str(THERMAL_CALIB_PATH),
        rgb_size=RGB_SIZE
    )

    if conv is None:
        raise RuntimeError(
            "열화상 좌표 보정 파일을 불러올 수 없습니다."
        )

    print("[보정] 열화상 → RGB 좌표 변환 준비 완료")


    engine = SafetyEngine(Config(), conv.toRgb)
    hub = SensorHub()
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
    threading.Thread(target=thermal_thread, args=(hub,), daemon=True).start()
    threading.Thread(target=vision_thread, args=(hub,), daemon=True).start()

    prev_level = 0                          # 시작은 정상(0)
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

            frame = hub.snapshot()
            t0 = time.perf_counter()
            decision = engine.step(frame, gas, now, reset_pressed=reset)
            link.apply(decision.hardware)   # 판단 결과가 바뀌었으면 하드웨어로 전달
            response_ms = (time.perf_counter() - t0) * 1000   # 판단 + 하드웨어 전달 시간

            hw.update()                     # 하드웨어 한 단계 진행 (카운트다운, 분사 등)

            if int(decision.level) != prev_level:               # 전체 단계가 바뀌면 DB에 기록
                save_level_change(prev_level, decision, frame, reset, response_ms)
                prev_level = int(decision.level)

            board.publish(decision, gas)    # 관제실 로그 출력

            next_tick += TICK_SEC
            time.sleep(max(0.0, next_tick - time.monotonic()))
    except KeyboardInterrupt:
        print()
    finally:
        hw.close()                          # 펌프부터 모든 장치 끄고 핀 반납
        reset_switch.close()
        adc.close()
        print("종료 (모든 장치 OFF)")


if __name__ == "__main__":
    main()
