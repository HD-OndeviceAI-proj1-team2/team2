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

import os
import signal
import sys
import threading
import time
import math
from pathlib import Path
from dataclasses import replace
from output.speaker import Speaker

import yaml
import cv2

from calibration.thermal_to_rgb import ThermalToRgb      # 열화상 픽셀 → RGB 픽셀, 배터리 영역 (thermal_to_rgb.json)
from input.pcf8591 import PCF8591                  # 가스 센서 (0~255)
from input.rgb_camera import RGBCamera             # IMX500 AI 카메라 (작업자·불)
from input.sensor_config import GAS_CHANNEL, I2C_BUS, SWITCH_PIN
from input.switch import Switch                    # 리셋 버튼
from input.thermal_camera import ThermalCamera     # MLX90640 열화상
from output.output_controller import HardwareController
from software.dashboard_server import DashboardFeed, startDashboard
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
THERMAL_RETRY_WAIT_SEC = 0.05  # 열화상 읽기 오류 한 번 뒤 다시 읽기까지 쉬는 시간 (판단 기준값 아님)
THERMAL_REOPEN_AFTER = 5 # 열화상 읽기 오류가 이 횟수만큼 '연속'으로 나야 연결을 끊고 다시 연다 (판단 기준값 아님)
                         # MLX90640은 I2C가 느리거나 CPU가 바쁘면 "Too many retries"가 가끔 나는데, 바로 다시 읽으면 된다.
                         # 한 번 날 때마다 다시 열면(EEPROM 읽기·보정값 계산) 2~3초씩 미수신이 된다.
stop_ev = threading.Event()


def load_config() -> dict:
    with open(CONFIG_PATH, encoding="utf-8") as f:
        return yaml.safe_load(f)


def _onStopSignal(signum, frame) -> None:
    """kill(SIGTERM)·터미널 끊김(SIGHUP, SSH 창 닫힘)도 Ctrl+C처럼 처리.
    그냥 두면 파이썬이 finally 없이 바로 죽어서, 분사 중이었다면 펌프가 켜진 채 남을 수 있음 (REQ-038)"""
    if signum == getattr(signal, "SIGHUP", None):
        sys.stdout = sys.stderr = open(os.devnull, "w")   # 끊긴 터미널에 출력하다 오류로 종료 처리가 멈추지 않게
    raise KeyboardInterrupt


def _saveTerminal():
    """시작할 때 터미널 설정을 저장하고, 되돌리는 함수를 돌려줌.
    재생 프로그램 등이 터미널 설정을 바꾼 채 죽어도 종료 후 키 입력이 먹통이 되지 않게 함.
    터미널이 아니거나 리눅스가 아니면(노트북 시험) 아무것도 하지 않음"""
    try:
        import termios                      # 리눅스 전용
        fd = sys.stdin.fileno()
        if not os.isatty(fd):
            return lambda: None
        saved = termios.tcgetattr(fd)
    except Exception:
        return lambda: None

    def restore() -> None:
        try:
            old = signal.signal(signal.SIGTTOU, signal.SIG_IGN)   # 백그라운드 실행 중이어도 멈추지 않게
            try:
                termios.tcsetattr(fd, termios.TCSADRAIN, saved)
            finally:
                signal.signal(signal.SIGTTOU, old)
        except Exception:
            pass
    return restore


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

        self.temps = [[25.0] * 32 for _ in range(24)]
        self.fires = []
        self.workers = 0
        self.worker_boxes = []
        self.batteries = list(batteries)

        self.updated = {
            "thermal": None,
            "vision": None
        }

        self.errors = {
            "thermal": None,
            "vision": None
        }

    def set_thermal(self, temps) -> None:

        if len(temps) != 24 or any(
            len(row) != 32 for row in temps
        ):
            raise ValueError("잘못된 열화상 배열 크기")

        if not all(
            math.isfinite(float(t))
            for row in temps
            for t in row
        ):
            raise ValueError("비정상 열화상 온도 데이터")

        with self._lock:
            self.temps = [list(row) for row in temps]
            self.updated["thermal"] = time.monotonic()
            self.errors["thermal"] = None

    def set_vision(
        self,
        workers: int,
        fires: list,
        detections=()
    ) -> None:

        with self._lock:
            self.workers = workers
            self.fires = list(fires)

            # 작업자 객체의 Bounding Box만 저장
            self.worker_boxes = [
                tuple(d["bbox"])
                for d in detections
                if d["class"] == "worker"
            ]

            self.updated["vision"] = time.monotonic()
            self.errors["vision"] = None

    def set_error(self, name: str, message: str) -> None:

        with self._lock:
            self.errors[name] = message

    def invalidate(self, name: str, message: str) -> None:

        with self._lock:
            self.updated[name] = None
            self.errors[name] = message

    def snapshot(self, max_age: float):

        with self._lock:

            now = time.monotonic()
            faults = {}

            for name, t in self.updated.items():

                if t is not None and now - t <= max_age:
                    faults[name] = None

                else:
                    faults[name] = (
                        self.errors[name]
                        or (
                            "데이터 없음"
                            if t is None
                            else f"{now - t:.0f}초째 데이터 없음"
                        )
                    )

            vision_valid = faults["vision"] is None
            thermal_valid = faults["thermal"] is None

            frame = FrameInput(
                temps=self.temps,
                fires=list(self.fires) if vision_valid else [],
                workers=self.workers if vision_valid else 0,
                batteries=list(self.batteries),
                worker_boxes=(
                    list(self.worker_boxes)
                    if vision_valid else []
                )
            )

            return (
                frame,
                vision_valid,
                thermal_valid,
                faults
            )


def thermal_thread(hub: SensorHub, camera: ThermalCamera) -> None:
    """열화상 전체 픽셀 [행][열] (℃)을 계속 읽어 hub에 넣음.

    읽기 오류 한 번은 연결을 유지한 채 바로 다시 읽는다 (마지막 정상 값은 fault_sec까지 유효).
    THERMAL_REOPEN_AFTER번 연속 실패하거나 연결 자체가 안 되면 끊고 RETRY_SEC 뒤 다시 연다."""
    fails = 0
    try:
        while not stop_ev.is_set():
            try:
                camera.open()
            except Exception as e:
                print(f"[THERMAL] 연결 실패: {type(e).__name__}: {e}")
                hub.invalidate("thermal", f"열화상 연결 오류: {e}")
                stop_ev.wait(RETRY_SEC)
                continue
            try:
                hub.set_thermal(camera.read())
                fails = 0
            except Exception as e:
                fails += 1
                print(f"[THERMAL] 읽기 오류 {fails}회 연속: {type(e).__name__}: {e}")
                hub.set_error("thermal", f"열화상 읽기 오류: {e}")
                if fails < THERMAL_REOPEN_AFTER:
                    stop_ev.wait(THERMAL_RETRY_WAIT_SEC)
                    continue
                hub.invalidate("thermal", f"열화상 오류 {fails}회 연속: {e}")
                fails = 0
                try:
                    camera.close()
                except Exception:
                    pass
                stop_ev.wait(RETRY_SEC)
    finally:
        try:
            camera.close()
        except Exception as e:
            print(f"[THERMAL] 종료 오류: {e}")

        print("[THERMAL] 스레드 종료")


def vision_thread(
    hub: SensorHub,
    camera: RGBCamera,
    feed: DashboardFeed
) -> None:
    last_sent = 0.0
    try:
        while not stop_ev.is_set():
            try:
                camera.open()
                # AI 카메라 영상 및 탐지 결과 읽기
                data = camera.read()
                # 판단 코드에 탐지 결과 전달
                if data["valid"]:
                    hub.set_vision(
                        data["workers"],
                        data["fires"],
                        data["detections"]
                    )
                # 웹으로 영상 전달
                try:
                    img = data["frame"]
                    if feed.stream_scale != 1.0:
                        img = cv2.resize(img, None,
                                         fx=feed.stream_scale,
                                         fy=feed.stream_scale,
                                         interpolation=cv2.INTER_AREA)
                    success, jpeg = cv2.imencode(
                        ".jpg", img,
                        [cv2.IMWRITE_JPEG_QUALITY, feed.jpeg_quality]
                    )
                    if success:
                        feed.publishCamera(
                            jpeg.tobytes(),
                            data.get("detections"),
                            data["timestamp"]
                        )
                except Exception as e:
                    print(f"[WEB] 영상 전송 오류: {e}")
                if not data["valid"]:
                    stop_ev.wait(THERMAL_RETRY_WAIT_SEC)
            except Exception as e:
                print(f"[RGB 오류 원인] {type(e).__name__}: {e}")

                hub.invalidate(
                    "vision",
                    f"AI 카메라 오류: {e}"
                )
                try:
                    camera.close()
                except Exception:
                    pass
                
                stop_ev.wait(RETRY_SEC)
    finally:
        try:
            camera.close()
        except Exception as e:
            print(f"[VISION] 종료 오류: {e}")

        print("[VISION] 스레드 종료")


# ======================================================================
# DB 기록: 전체 단계가 바뀔 때마다 한 줄
# ======================================================================
def save_level_change(
    prev_level,
    decision,
    frame,
    reset,
    response_time_ms,
    vision_valid=True,
    thermal_valid=True
) -> None:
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

    # 위험 원인 배터리 ID 추출
    cause_batteries = (
        None if not thermal_valid else sorted(
            bid for bid, lv in decision.batteries.items()
            if decision.level > 0
            and lv == decision.level
            and decision.temp_level == decision.level
        )
    )

    try:
        event_id = save_event(
            timestamp=time.time(),
            prev_stage=STAGE_NAMES[int(prev_level)],
            new_stage=STAGE_NAMES[int(decision.level)],
            reasons=reasons,
            cause_batteries=cause_batteries,
            fire_roi_temp=None if roi_temp is None else round(roi_temp, 1),
            worker_count=frame.workers if vision_valid else None,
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
        # 작업자 ROI 진입 여부
        "worker_in_roi": cmd.worker_in_roi,
    }


# ======================================================================
def main() -> None:
    stop_ev.clear()
    restore_terminal = _saveTerminal()
    for sig in (signal.SIGTERM, getattr(signal, "SIGHUP", None)):   # SIGHUP은 리눅스에만 있음
        if sig is not None:
            signal.signal(sig, _onStopSignal)

    # ------------------------------------------------------------------
    # 1. YAML 설정 불러오기
    # ------------------------------------------------------------------
    cfg = load_config()
    tick_sec = float(cfg["loop_interval_sec"])          # 판단 주기 (config.yaml)
    fault_sec = float(cfg["decision"]["fault_sec"])     # 이 시간 넘게 데이터가 없으면 고장
    gas_warmup_sec = float(cfg["gas"]["warmup_sec"])
    rgb_size = (int(cfg["rgb"]["width"]), int(cfg["rgb"]["height"]))

    # ------------------------------------------------------------------
    # 2. 열화상 → RGB 좌표 보정
    # ------------------------------------------------------------------
    calib_path = (
        ROOT_DIR / cfg["calibration"]["file"]
    )

    if not calib_path.is_file():
        raise RuntimeError(
            f"좌표 보정 파일 없음: {calib_path}"
        )
     
    conv = ThermalToRgb.load(
        str(ROOT_DIR / cfg["calibration"]["file"]),
        rgb_size=rgb_size
    )

    if conv is None:
        raise RuntimeError(
            "열화상 좌표 보정 파일을 불러올 수 없습니다."
        )

    print("[보정] 열화상 → RGB 좌표 변환 준비 완료")

    # ------------------------------------------------------------------
    # 3. 배터리 영역 불러오기
    # ------------------------------------------------------------------
    batteries = load_batteries(conv)

    expected_count = int(
        cfg["calibration"]["battery_count"]
    )

    if len(batteries) != expected_count:
        print(
            f"[보정] 배터리 영역 {len(batteries)}개 / "
            f"설정값 {expected_count}개"
        )


    # ------------------------------------------------------------------
    # 4. 열화상 카메라 객체 생성
    # ------------------------------------------------------------------   
    thermal_cam = ThermalCamera(cfg["thermal"]["refresh_hz"],
                                flip_horizontal=bool(cfg["thermal"].get("flip_horizontal", False)))
    
    
    # ------------------------------------------------------------------
    # 5. AI 카메라 객체 생성
    # ------------------------------------------------------------------
    rgb_cam = RGBCamera(
        model_path=str(ROOT_DIR / cfg["vision"]["imx500_model_path"]),
        width=rgb_size[0], height=rgb_size[1], fps=int(cfg["rgb"]["fps"]),
        threshold=min(float(cfg["vision"]["worker_min_conf"]), float(cfg["vision"]["fire_min_conf"])),
        bbox_normalization=cfg["vision"].get("bbox_normalization"),   # null = 모델 정보·자동 판단
        bbox_order=cfg["vision"].get("bbox_order"),
    )

    # ------------------------------------------------------------------
    # 6. 판단 객체 생성
    # ------------------------------------------------------------------
    engine = SafetyEngine(Config(), conv.toRgb)
    hub = SensorHub(batteries)
    board = ControlRoomBoard()          # 웹 서버가 board.status(), board.events_since(seq)를 읽음
    
    
    # 초기화 실패 시 안전한 종료를 위한 초기값
    hw = None
    adc = None
    reset_switch = None
    web = None

    threads = []

    prev_level = 0
    prev_faults = {}

    # 예열 완료 여부
    gas_warmed_up = False


    try:
        # --------------------------------------------------------------
        # 7. 하드웨어 초기화
        # --------------------------------------------------------------
        sp = cfg["speaker"]
        speaker = Speaker(
            files={"check": sp["check_file"], "warn": sp["warning_file"], "danger": sp["danger_file"],
                   "spray": sp["WaterPump_notice_file"], "fault": sp["fix_notice_file"],
                   "warn_roi": sp["roi_worker_file"]},
            player=sp.get("player"), repeat_sec=sp.get("repeat_sec"), sink_keyword=sp.get("sink_keyword"))
        hw = HardwareController(speaker=speaker)

        adc = PCF8591(
            bus_number=I2C_BUS
        )

        # 가스 센서 예열 시작 시각
        gas_started_at = time.monotonic()

        print(
            f"[GAS] 예열 시작 ({gas_warmup_sec:.0f}초)"
        )

        reset_switch = Switch(
            SWITCH_PIN
        )

        # --------------------------------------------------------------
        # 8. 하드웨어 명령 전달 함수
        # --------------------------------------------------------------
        def send_to_hardware(
            cmd: HardwareCommand
        ) -> None:
            data = to_hw_dict(cmd)

            print(f"[HW] → {data}")

            hw.handle_command(data)

        # 명령이 변경된 경우에만 전달
        link = HardwareLink(
            send_to_hardware
        )

        # --------------------------------------------------------------
        # 9. 센서 스레드 실행
        # --------------------------------------------------------------
        # 관제 데이터 공유 객체 생성
        feed = DashboardFeed(board, cfg)

        # 열화상 스레드
        thermal_worker = threading.Thread(
            target=thermal_thread,
            args=(hub, thermal_cam),
            daemon=True
        )

        # AI 카메라 스레드
        vision_worker = threading.Thread(
            target=vision_thread,
            args=(hub, rgb_cam, feed),
            daemon=True
        )

        thermal_worker.start()
        threads.append(thermal_worker)

        vision_worker.start()
        threads.append(vision_worker)

        # 웹 서버 실행
        web = startDashboard(
            feed,
            cfg["web"]["host"],
            cfg["web"]["port"]
        )

        next_tick = time.monotonic()

        print("[MAIN] 판단 루프 시작")

        # ==============================================================
        # 메인 판단 루프
        # ==============================================================
        while not stop_ev.is_set():
            now = time.monotonic()

            # ----------------------------------------------------------
            # 10. 가스 센서 읽기
            # ----------------------------------------------------------
            gas_error = None
            try:
                gas = adc.read(GAS_CHANNEL)
            except OSError as e:
                gas = None
                gas_error = f"가스 센서 오류: {e}"

            # ----------------------------------------------------------
            # 11. 가스 센서 예열 확인
            # ----------------------------------------------------------
            gas_elapsed = now - gas_started_at

            gas_remaining = max(
                0.0,
                gas_warmup_sec - gas_elapsed
            )

            if not gas_warmed_up:
                if gas_elapsed >= gas_warmup_sec:
                    gas_warmed_up = True
                    print("[GAS] 예열 완료")

            # 예열 중에는 판단 엔진에 가스 값 전달하지 않음
            gas_for_decision = (
                gas if gas_warmed_up
                else None
            )

            # ----------------------------------------------------------
            # 12. 리셋 버튼 확인
            # ----------------------------------------------------------
            reset = reset_switch.was_pressed()

            if reset:
                print(
                    "[리셋 버튼] 눌림 → 대피·CHECK 해제 요청"
                )

            # ----------------------------------------------------------
            # 13. 센서 데이터 가져오기
            # ----------------------------------------------------------
            (
                frame,
                vision_valid,
                thermal_valid,
                faults
            ) = hub.snapshot(fault_sec)

            faults["gas"] = gas_error

            # ----------------------------------------------------------
            # 14. 센서 고장 및 복구 로그
            # ----------------------------------------------------------
            for name, why in faults.items():
                if why != prev_faults.get(name, "시작"):
                    if why:
                        print(f"[고장] {name}: {why}")
                    else:
                        print(f"[복구] {name} 데이터 정상")

            prev_faults = faults

            # ----------------------------------------------------------
            # 15. 위험 단계 판단
            # ----------------------------------------------------------
            t0 = time.perf_counter()
            decision = engine.step(
                frame,
                gas_for_decision,
                now,
                reset_pressed=reset
            )

            # ----------------------------------------------------------
            # 16. 하드웨어 명령 생성
            # ----------------------------------------------------------
            hw_command = decision.hardware

            # 카메라 데이터가 유효하지 않으면 자동 분사 차단 (불 '모름')
            # 경보 단계 자체는 유지
            # fire_cleared도 '모름'으로: AI 카메라가 끊기면 엔진은 불이 1초 안 보인 것을 '불 꺼짐'으로 판단하는데,
            # 실제로 꺼진 게 아니므로 하드웨어는 유예(FIRE_UNKNOWN_GRACE_SEC) 동안 카운트다운·분사를 유지함
            if not vision_valid or not thermal_valid:
                hw_command = replace(
                    hw_command,
                    workers_present=None,
                    fire_present=None,
                    fire_points=None,
                    fire_cleared=None,
                    worker_in_roi=None
                )

            # 명령이 변경된 경우에만 하드웨어로 전달
            link.apply(hw_command)

            # ----------------------------------------------------------
            # 17. 하드웨어 동작
            # ----------------------------------------------------------
            hw.update()

            response_ms = (
                time.perf_counter() - t0
            ) * 1000

            # ----------------------------------------------------------
            # 18. 실시간 로그
            # ----------------------------------------------------------
            if not gas_warmed_up:
                gas_status = (
                    f"예열 중({gas_remaining:.0f}초)"
                )
            elif gas is None:
                gas_status = "ERROR"
            else:
                gas_status = str(gas)

            log_message = (
                f"[MAIN] "
                f"단계={STAGE_NAMES[int(decision.level)]} | "
                f"작업자={frame.workers if vision_valid else 'UNKNOWN'} | "
                f"불={len(frame.fires) if vision_valid else 'UNKNOWN'} | "
                f"가스={gas_status} | "
                f"ROI={len(decision.rois)} | "
                f"WORKER_IN_ROI={hw_command.worker_in_roi} | "
                f"RGB={'OK' if vision_valid else 'ERROR'} | "
                f"THERMAL={'OK' if thermal_valid else 'ERROR'} | "
                f"HW={hw.state}"
            )

            # 터미널 출력
            print(log_message)

            # ----------------------------------------------------------
            # 19. DB 저장 (전체 단계 변경 시에만)
            # ----------------------------------------------------------
            if int(decision.level) != prev_level:
                save_level_change(
                    prev_level,
                    decision,
                    frame,
                    reset,
                    response_ms,
                    vision_valid=vision_valid,
                    thermal_valid=thermal_valid
                )
                prev_level = int(decision.level)

            # ----------------------------------------------------------
            # 20. 관제실 데이터 갱신
            # ----------------------------------------------------------
            board.publish(
                decision,
                gas_for_decision
            )

            if web is not None:
                feed.capture(frame, faults, hw, conv, engine.cfg, decision, now,
                             gas_warmed_up=gas_warmed_up, gas_remaining=gas_remaining)

            # ----------------------------------------------------------
            # 21. 다음 판단 주기까지 대기
            # ----------------------------------------------------------
            next_tick += tick_sec

            stop_ev.wait(
                max(
                    0.0,
                    next_tick - time.monotonic()
                )
            )
    except KeyboardInterrupt:
        print("\n[MAIN] 종료 요청")
    finally:
        # 모든 센서 스레드 종료 요청
        stop_ev.set()
        # 하드웨어 종료
        for name, device in (
            ("HW", hw),
            ("SWITCH", reset_switch),
            ("ADC", adc)
        ):
            if device is not None:
                try:
                    device.close()
                except Exception as e:
                    print(f"[{name}] 종료 오류: {e}")

        # 카메라 스레드 종료 대기
        for worker in threads:
            worker.join(timeout=2.0)
            if worker.is_alive():
                print(
                    f"[종료] {worker.name} 종료 대기 시간 초과"
                )

        if web is not None:
            web.shutdown()
            web.server_close()

        restore_terminal()
        print("[MAIN] 종료 처리 완료")

if __name__ == "__main__":
    main()
