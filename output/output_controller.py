"""
하드웨어 지휘 파일
판단 코드에서 cmd 딕셔너리를 받아 buzzer, fan, led, servo, water_pump를 제어한다.

  handle_command(cmd) : 판단 코드가 값이 바뀔 때 부름. 값만 저장하고 바로 끝남
  update()            : 메인 루프가 0.5초마다 부름. 저장된 값과 시간을 보고 장치를 한 단계씩 움직임
  all_off()           : 모든 장치 끄기 (펌프 OFF, 서보 중앙)
  close()             : 프로그램을 끝낼 때 모든 장치를 끄고 핀 반납

cmd 딕셔너리에서 쓰는 값
  level : 0 정상, 1 주의(CHECK), 2 경보(WARN), 3 대피(DANGER)
  workers_present  : 구역에 작업자가 있으면 True. None(모름)도 '있음'으로 봄 (작업자 인터록)
  fire_present     : 불이 보이는지
  fire_points      : 불 좌표 목록 [[x, y], ...] (일반 카메라 픽셀, 불 박스의 아래 가운데)
                     지금 조준 중인 불에 가장 가까운 것을 조준 (처음에는 첫 번째)
  fire_cleared     : 불이 사라졌는지

서보 동작
  평상시·불이 없을 때 : 중앙(HOME_ANGLE)에서 멈춤. SERVO_DETACH_SEC 뒤 신호를 끊어 떨리지 않음
  불이 보일 때        : FIRE_CONFIRM_SEC 동안 계속 보이면 그때부터 불 쪽으로 조준 (번쩍이는 오감지 무시)
                        조준 지점 = 불 박스 아래 가운데를 FIRE_HEIGHT_CM만큼 떠 있는 점으로 보고 바로 아래 바닥 점
  카운트다운·분사 중  : 신호를 끊지 않고 붙잡음 (힘이 풀린 서보는 물 압력·호스에 밀려 엉뚱한 곳에 뿌림)
  불이 꺼지면         : 다시 중앙으로

대피 대응 순서
  대피 진입 → 빨간 LED 깜빡임·부저 빠르게·환풍기 ON
  불이 FIRE_CONFIRM_SEC 이상 보임 → 서보 조준 → 분사 안내 방송("…5, 4, 3, 2, 1")이 끝나는 순간
    (+ SPRAY_AFTER_NOTICE_SEC) 펌프 ON (거리에 맞는 세기)
    스피커가 없거나 방송을 못 틀었으면 조준(또는 방송 시도) 뒤 COUNTDOWN_SEC에 펌프 ON
  분사 중 불이 움직이면 다시 조준하고 세기도 거리에 맞게 바꿈
  불 꺼짐 → 펌프 OFF, 서보 중앙 (LED·부저·환풍기는 대피 유지)
  분사 전에 취소됨(불 꺼짐·조준 불가) → 나오던 분사 안내도 끊음. 불이 다시 보이면 안내부터 다시
  이번 대피에서 실제로 분사한 적이 있으면 → 다음 분사는 안내 없이 RESPRAY_WAIT_SEC 뒤
  센서 데이터가 잠깐 무효(불 '모름', main.py가 fire_present=None으로 보냄)
    → FIRE_UNKNOWN_GRACE_SEC 동안은 카운트다운·분사를 그대로 유지 (열화상이 한 번 끊겼다고 취소하지 않음)
      단, 펌프를 새로 켜지는 않음. 유예가 지나도 모르면 '불 없음'과 똑같이 처리
  최대 분사 시간(PUMP_MAX_SEC) → 펌프가 저절로 꺼짐. 불이 남아 있으면 다시 확인·카운트다운 후 분사
  분사 SPRAY_MAX_COUNT회 → 더 분사하지 않고 서보 중앙 (리셋 전까지)
  정상(리셋) → 모두 OFF, 서보 중앙

안전장치 (AGENTS.md 4-4, REQ-035·038)
  - 작업자 인터록: 작업자가 있으면(또는 모르면) 조준·분사를 시작하지 않고, 분사 중이면 바로 멈춤
  - 한 번 분사는 PUMP_MAX_SEC 이내 (WaterPump가 시간이 되면 저절로 끔), 대피 한 번에 SPRAY_MAX_COUNT회까지
  - 서보 범위 밖이거나 조준 계산을 할 수 없으면(조준 보정 파일 없음 등) 분사하지 않음
  - 끌 때는 다른 장치에서 오류가 나도 펌프부터 반드시 끔

정상(리셋) → 모두 OFF, 서보 중앙, 초록 LED ON
"""

import os
import threading
import time

from calibration.servo_aim import loadAimCalculator, loadSprayTable
from output import Buzzer, Fan, Led, Servo, WaterPump, actuators_config

# 첫 분사 시각 = 분사 안내 방송(03_WaterPump_Warning.mp3)이 '끝난' 순간 + SPRAY_AFTER_NOTICE_SEC
#   방송 안의 "5, 4, 3, 2, 1" 카운트다운과 맞추려고 방송 길이를 숫자로 적지 않고, 재생이 실제로 끝난 순간을 기준으로 함
#   (방송 파일을 바꿔도 다시 맞출 필요 없음)
SPRAY_AFTER_NOTICE_SEC = 0.0 # 방송이 끝난 뒤 분사까지 더 기다릴 시간 (초, 0 이상). 블루투스 지연으로 소리가 늦게 끝나면 늘림
NOTICE_TIMEOUT_SEC = 30.0    # 안전장치: 분사 안내가 이 시간(초)이 지나도 안 끝나면(재생 프로그램 멈춤) 그냥 분사
COUNTDOWN_SEC = 12           # 방송을 못 할 때(스피커 없음·재생 실패)만 씀: 조준(또는 방송 시도) 뒤 분사까지 (방송 길이 약 12초)
RESPRAY_WAIT_SEC = 0         # 같은 대피 중 실제로 분사한 뒤의 재분사: 조준 뒤 분사까지 (안내 방송 없음)
FIRE_CONFIRM_SEC = 0.5       # 불이 이 시간(초) 이상 계속 보여야 조준 시작 (짧게 번쩍인 오감지 무시)
FIRE_UNKNOWN_GRACE_SEC = 2.0 # 카운트다운·분사 중 센서가 잠깐 무효(불 '모름')여도 이 시간(초)까지는 그대로 유지
                             # (열화상 I2C 오류 한 번 → 약 1초 무효 후 복구. 이보다 길면 '불 없음'처럼 취소·정지)
PUMP_MAX_SEC = 8.0           # 안전장치: 한 번 분사의 최대 시간 (초). 지나면 불이 있어도 펌프가 저절로 꺼짐
SPRAY_MAX_COUNT = 3          # 안전장치: 대피 한 번(리셋 전까지)에 분사할 수 있는 최대 횟수 (가정값, 결정 필요)
HOME_ANGLE = 0               # 평상시 서보 각도 (도)

# ---- 조준 보정값: 웹 보정 도구(python -m calibration.servo_aim_web)가 만든 파일에서 읽음 ----
#   카메라 픽셀 -> 바닥 cm 행렬, 펌프 위치, 서보 중앙 방향·반전·배율·트림 (tests/servo_test.py도 같은 파일 사용)
PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AIM_FILE = os.path.join(PROJECT_DIR, actuators_config.AIM_CALIBRATION_FILE)
FIRE_HEIGHT_CM = 0.0         # 불 박스 아래 끝(불꽃 아래쪽)이 바닥에서 떠 있는 높이 (cm). 촛불이면 바닥~심지 높이를 자로 잰 값
                             # 0이면 높이 보정 없음. 카메라가 낮고 비스듬할수록 떠 있는 불을 멀리 있는 것으로 잘못 계산함
# ---- 펌프 보정값 (직접 잰 값으로 바꾸세요. tests/water_pump_test.py와 같은 값이어야 함) ----
SERVO_DETACH_SEC = 0.7      # 서보가 멈추고 이 시간(초)이 지나면 신호를 끊어 떨림 방지
PUMP_PWM_HZ = None           # 펌프 PWM 주파수 (Hz). None = 켜기/끄기만 (릴레이 모듈: 항상 100%, PWM을 주면 접점 손상)
                             # ULN2003·MOSFET 모듈로 세기를 조절할 때만 500
SPRAY_TABLE = [[10.0, 0.5], [20.0, 0.7], [30.0, 1.0]]   # [펌프에서 거리(cm), 세기(0~1)] 실측 전 예시값
                                                        # 보정 파일에 실측 분사표가 있으면 그걸 씀 (웹 도구 시험 분사)


class HardwareController:
    def __init__(self, pin_factory=None, speaker=None):
        # pin_factory는 노트북에서 가짜 핀으로 시험할 때만 넘김. 평소에는 None
        cfg = actuators_config

        # 조준 계산기: 조준 보정 파일이 없으면(또는 읽을 수 없으면) 조준할 수 없으므로 분사도 하지 않음
        aim = loadAimCalculator(AIM_FILE)
        if aim is None:
            print(f"    [하드웨어] 조준 보정({AIM_FILE})을 쓸 수 없어 조준·분사를 하지 않습니다. (LED·부저·환풍기는 동작)")
        elif aim.camera is None:
            print("    [하드웨어] 바닥 보정으로 카메라 위치를 계산할 수 없어 불 높이 보정을 하지 않습니다. "
                  "(calibration/servo_aim.py CAMERA_HFOV_DEG·바닥 보정 확인)")
        else:
            cx, cy, ch = aim.camera
            print(f"    [하드웨어] 조준: 카메라 렌즈 위치(바닥 보정으로 계산) ({cx:.1f}, {cy:.1f}) cm, 높이 {ch:.1f} cm"
                  f" · 불 높이 보정 {FIRE_HEIGHT_CM:g} cm")
        spray_table = loadSprayTable(AIM_FILE)
        if spray_table is None:
            spray_table = SPRAY_TABLE
            print("    [하드웨어] 실측 분사표가 없어 예시값을 씁니다. (웹 보정 도구에서 시험 분사로 채우세요)")

        self.led = Led(red_pin=cfg.RED_PIN, green_pin=cfg.GREEN_PIN, yellow_pin=cfg.YELLOW_PIN,
                       pin_factory=pin_factory)
        self.buzzer = Buzzer(cfg.BUZZER_PIN, speeds=cfg.BUZZER_SPEEDS, pin_factory=pin_factory)
        self.fan = Fan(cfg.FAN_PIN, pin_factory=pin_factory)
        self.servo = Servo(
            cfg.SERVO_PIN, min_pulse=cfg.SERVO_MIN_PULSE, max_pulse=cfg.SERVO_MAX_PULSE,
            pin_factory=pin_factory, aim=aim, detach_sec=SERVO_DETACH_SEC,
        )
        self.pump = WaterPump(
            cfg.PUMPS["pump1"], active_high=cfg.PUMP_ACTIVE_HIGH, pin_factory=pin_factory, name="pump1",
            pwm_frequency=PUMP_PWM_HZ, spray_table=spray_table, max_on_sec=PUMP_MAX_SEC,
        )

        self.cmd = {"level": 0}
        self.prev_level = 0          # 이전 위험 단계
        self.state = "대기"           # 대기 → 경보중 → 카운트다운 → 분사중 → (경보중 / 분사한도)
        self.t0 = 0.0                # 카운트다운 시작 시각
        self.last_count = None       # 마지막으로 출력한 카운트다운 숫자
        self.fire_since = None       # 불이 계속 보이기 시작한 시각 (조준 시작 확인용)
        self.target = None           # 지금 조준 중인 불 좌표 (불이 여러 개일 때 같은 불을 계속 따라가려고)
        self.spray_count = 0         # 이번 대피에서 분사한 횟수
        self.last_note = None        # 마지막으로 출력한 안내 (같은 안내를 0.5초마다 반복 출력하지 않으려고)

        self._home()                 # 서보는 중앙에서 시작
        self.led.on("green")         # 정상 단계로 시작 → 초록 LED ON

        self._home()                 # 서보는 중앙에서 시작
        self.led.on("green")         # 정상 단계로 시작 → 초록 LED ON
        
        self.speaker = speaker       # None이면 방송 없이 지금처럼 동작
        self.wait_sec = COUNTDOWN_SEC    # 이번 카운트다운에서 기다릴 시간 (방송이 없을 때)
        self.with_notice = False         # 이번 카운트다운이 분사 안내 방송을 기다리는지 (재분사면 False)
        self.aim_result = None           # 카운트다운 중 마지막 조준 결과 (분사 타이머가 펌프 세기에 씀)
        self.aim_point = None
        self.spray_at = None             # 분사 예정 시각 (time.monotonic). 아직 모르면 None
        self._timer = None               # 분사 예정 시각에 정확히 펌프를 켜는 타이머
        self._lock = threading.RLock()   # update()와 타이머·방송 끝 알림(다른 스레드)이 동시에 상태를 바꾸지 않게
        if self.speaker is not None:
            self.speaker.add_finish_listener(self._onNoticeEnd)
        self.unknown_since = None        # 카운트다운·분사 중 불이 '모름'(센서 무효)이 된 시각 (유예 계산용)

        self.roi_worker = None           # 마지막으로 반영한 'ROI에 작업자 있음' 값 (바뀔 때만 방송 교체)

    # ------------------------------------------------------------------
    def handle_command(self, cmd: dict):
        """판단 코드가 부름. 값만 저장하고 바로 끝남."""
        with self._lock:
            self.cmd = cmd

    def update(self):
        """메인 루프가 0.5초마다 부름."""
        with self._lock:
            self._update()

    def _update(self):
        c, now = self.cmd, time.monotonic()

        level = c.get("level", 0)

        # ---- 위험 단계 변경 시 하드웨어 제어 ----
        if level != self.prev_level:

            # 이전 단계의 하드웨어 모두 끄기
            self.all_off()
            self.state = "대기"

            # 정상
            if level == 0:
                self.led.on("green")
                self._go("대기", "NORMAL → 모든 장치 OFF, 초록 LED ON")
                self._say_stop()

            # 주의
            elif level == 1:
                self.led.blink("yellow")
                if c.get("worker_in_roi"):
                    self.buzzer.beep("urgent")
                else:
                    self.buzzer.off()
                self._go("대기", "CHECK → 노란 LED 깜빡임")
                self.roi_worker = bool(c.get("worker_in_roi"))
                self._announce("warn_roi" if self.roi_worker else "check")

            # 경보
            elif level == 2:
                self.led.on("yellow")
                self.buzzer.beep("urgent" if c.get("worker_in_roi") else "fast")
                self._go("대기", "WARN → 노란 LED ON")
                self.roi_worker = bool(c.get("worker_in_roi"))
                self._announce("warn_roi" if self.roi_worker else "warn")

            # 이전 단계 갱신
            self.prev_level = level

        # ---- 주의·경고 중 ROI 작업자 변화 → 다음 반복 방송 교체 (매 0.5초 확인) ----
        if level in (1, 2):
            self._update_roi_worker(level, bool(c.get("worker_in_roi")))

        # ---- 대피 단계에서만 아래 로직 실행 ----
        if level != 3:
            return

        # ---- 대피 진입 ----
        if self.state == "대기":
            self.led.blink("red")
            self.buzzer.beep("fast")
            self.fan.on()
            self.spray_count = 0
            self.fire_since = None
            self._go("경보중", f"대피 진입 (원인 {c.get('cause')}, 사람 {c.get('workers_present')})")
            self._announce("danger")

        fire = bool(c.get("fire_present")) and bool(c.get("fire_points")) and not c.get("fire_cleared")
        point = self._pick(c["fire_points"]) if fire else None

        # ---- 센서 잠깐 무효(불 '모름') → 카운트다운·분사는 유예 시간 동안 그대로 ----
        # main.py는 카메라·열화상 데이터가 무효이면 fire_present=None으로 보냄. 판단 엔진의 '불 꺼짐'(fire_cleared)과 달리
        # 불이 꺼졌다는 뜻이 아니므로, 열화상이 한 번 끊겼다고 카운트다운을 취소하거나 분사를 멈추지 않음 (ADR-0005)
        # 유예 중에는 펌프를 새로 켜지 않음 (카운트다운이 끝나도 불이 다시 보일 때 분사)
        unknown = c.get("fire_present") is None and not c.get("fire_cleared")
        if fire or not unknown:
            self.unknown_since = None
        elif self.state in ("카운트다운", "분사중"):
            if self.unknown_since is None:
                self.unknown_since = now
            if now - self.unknown_since < FIRE_UNKNOWN_GRACE_SEC:
                self._note(f"센서 데이터 무효 → {FIRE_UNKNOWN_GRACE_SEC:g}초까지 {self.state} 유지")
                return

        # ---- 불 없음 → 펌프 OFF, 서보 중앙 ----
        if not fire:
            self.fire_since = None
            self.target = None
            if self.state == "분사중":
                self.pump.off()
                self._after_spray("불 꺼짐 → 워터펌프 OFF, 서보 중앙 (대피 유지)")
            elif self.state == "카운트다운":
                self._cancel_spray_notice()
                self._go("경보중", "카운트다운 중 불 사라짐(또는 센서 무효 지속) → 분사 취소, 서보 중앙")
            self._home()
            return

        # ---- 분사 횟수를 다 쓰면 더 분사하지 않음 ----
        if self.state == "분사한도":
            return

        # 추가: 분사 중단 후 경보중으로 돌아온 경우에도 횟수 확인
        if self.state == "경보중" and self.spray_count >= SPRAY_MAX_COUNT:
            self.fire_since = None
            self._home()
            self._go("분사한도", "최대 분사 횟수 도달 → 추가 분사 금지")
            return

        # ---- 불이 FIRE_CONFIRM_SEC 이상 계속 보이면 조준 → 카운트다운 시작 ----
        if self.state == "경보중":
            if self.fire_since is None:
                self.fire_since = now
            if now - self.fire_since < FIRE_CONFIRM_SEC:
                return
            result = self._aim(point)
            if result is None:
                return
            self.servo.hold(True)        # 분사가 끝날 때까지 서보를 붙잡음 (힘이 풀리면 물 압력·호스에 노즐이 밀림)
            self.t0, self.last_count = now, None
            self.aim_result, self.aim_point = result, point
            self._cancel_timer()
            if self.spray_count > 0:                       # 이번 대피에서 실제로 분사한 적 있음 → 안내 없이
                self.with_notice, self.wait_sec = False, RESPRAY_WAIT_SEC
                msg = f"{self._where(point, result)} 조준, 안내 생략 → {RESPRAY_WAIT_SEC}초 후 분사"
            elif self.speaker is not None:                 # 첫 분사(분사 전에 취소된 경우 포함) → 안내 방송 요청
                self.with_notice, self.wait_sec = True, COUNTDOWN_SEC
                self.speaker.request_once("spray")
                msg = f"{self._where(point, result)} 조준, 분사 안내 방송이 끝나는 순간 분사"
            else:                                          # 스피커 없음 → 조준 뒤 COUNTDOWN_SEC
                self.with_notice, self.wait_sec = False, COUNTDOWN_SEC
                msg = f"{self._where(point, result)} 조준, 스피커 없음 → {COUNTDOWN_SEC}초 후 분사"
            self._go("카운트다운", msg)
            self._countdown(now)

        # ---- 카운트다운 (불이 움직이면 계속 조준) ----
        elif self.state == "카운트다운":
            result = self._aim(point)
            if result is None:
                self.servo.hold(False)
                self._cancel_spray_notice()
                self._go("경보중", "조준할 수 없음 → 카운트다운 취소")
                return

            self.aim_result, self.aim_point = result, point
            self._countdown(now)

        # ---- 분사 중 ----
        elif self.state == "분사중":
            if not self.pump.is_on:
                # WaterPump가 PUMP_MAX_SEC가 지나 저절로 끔. off()를 불러야 다음 분사 때 다시 켤 수 있음
                self.pump.off()
                self._after_spray(f"안전장치: {PUMP_MAX_SEC}초 초과 → 펌프 강제 OFF")
                return
            result = self._aim(point)
            if result is None:
                self.pump.off()
                self._after_spray("조준할 수 없음 → 워터펌프 OFF")
                return
            self.pump.on(self.pump.power_for(result["distance"]))   # 불이 움직이면 거리에 맞게 세기만 바꿈

    # ------------------------------------------------------------------
    def all_off(self):
        """모든 장치를 끄고 서보는 중앙으로. 한 장치에서 오류가 나도 나머지는 계속 끔 (펌프가 가장 먼저)."""
        with self._lock:
            self._all_off()

    def _all_off(self):
        for name, action in (
            ("분사 타이머", self._cancel_timer),
            ("워터펌프", self.pump.off),
            ("서보", self._home),
            ("LED", self.led.off),
            ("부저", self.buzzer.off),
            ("환풍기", self.fan.off),
        ):
            try:
                action()
            except Exception as e:
                print(f"    [하드웨어] {name} 끄기 실패: {e}")
        self.fire_since = None
        self.target = None
        self.unknown_since = None

    def close(self):
        """프로그램을 끝낼 때 부름. 모든 장치를 끄고 핀을 반납합니다. (펌프가 가장 먼저)"""
        with self._lock:
            self._cancel_timer()     # 닫은 뒤에 타이머가 펌프를 켜지 않게
            self.state = "종료"
        for name, device in (("워터펌프", self.pump), ("서보", self.servo), ("LED", self.led),
                             ("부저", self.buzzer), ("환풍기", self.fan)) + (
                             (("스피커", self.speaker),) if self.speaker else ()):
            try:
                device.close()
            except Exception as e:
                print(f"    [하드웨어] {name} 반납 실패: {e}")

    # ------------------------------------------------------------------
    def _aim(self, point):
        """불 좌표(픽셀)로 서보를 돌림. 분사해도 되는 조준이면 계산 결과, 아니면 None"""
        if self.servo.aim is None:
            self._note("조준 보정 파일이 없어 조준할 수 없습니다. (python -m calibration.servo_aim_web)")
            return None
        result = self.servo.aim_at(point[0], point[1], height=FIRE_HEIGHT_CM)
        if result is None:
            self._note(f"불 {point}를 바닥 좌표로 바꿀 수 없습니다.")
            return None
        if result["out_of_range"]:
            # 서보는 끝 각도까지 돌아 있지만, 엉뚱한 곳에 뿌리게 되므로 분사하지 않음
            self._note(f"불 {point}가 서보 범위 밖 (필요 {result['command']:+.0f}°) → 분사 안 함")
            return None
        self.target = point
        return result

    def _pick(self, points):
        """조준할 불 하나 고르기. 여러 개면 지금 조준 중인 불에 가장 가까운 것 (처음이면 첫 번째)
        카메라가 주는 순서는 프레임마다 바뀔 수 있어서, 늘 첫 번째를 쓰면 서보가 두 불 사이를 왔다 갔다 함.
        조준 중인 불이 꺼져 목록에서 빠지면 남은 불 중 가까운 것으로 자연스럽게 넘어감"""
        if self.target is None or len(points) == 1:
            return points[0]
        tx, ty = self.target
        return min(points, key=lambda p: (p[0] - tx) ** 2 + (p[1] - ty) ** 2)

    def _home(self):
        """서보를 중앙으로 (붙잡기도 풂). 이미 중앙이면 다시 보내지 않음 (매번 보내면 신호가 안 끊겨 떨림)"""
        self.servo.hold(False)
        if self.servo.angle != HOME_ANGLE:
            self.servo.move(HOME_ANGLE)

    @staticmethod
    def _where(point, r):
        """로그용: 불 픽셀 → 조준한 바닥 점·거리·서보 각도 (빗나가면 이 값을 실제 촛불 위치와 비교)"""
        return (f"불 ({point[0]:.0f}, {point[1]:.0f}) px → 바닥 ({r['floor'][0]:.1f}, {r['floor'][1]:.1f}) cm, "
                f"거리 {r['distance']:.0f} cm, 서보 {r['angle']:+.1f}°")

    def _after_spray(self, msg):
        """분사가 끝난 뒤: 횟수가 남았으면 경보중(불이 남아 있으면 다시 확인·카운트다운), 다 썼으면 분사한도"""
        self.servo.hold(False)
        self.fire_since = None
        if self.spray_count >= SPRAY_MAX_COUNT:
            self._home()
            self._go("분사한도", f"{msg}, 분사 {SPRAY_MAX_COUNT}회를 다 써서 더 분사하지 않음 (서보 중앙)")
        else:
            self._go("경보중", msg)

    def _go(self, state, msg):
        self.state = state
        self.last_note = None
        print(f"    [하드웨어] {state}: {msg}")

    def _note(self, msg):
        """상태는 그대로인 안내. 내용이 바뀔 때만 출력"""
        if msg != self.last_note:
            print(f"    [하드웨어] {self.state}: {msg}")
            self.last_note = msg

    # 도움 함수 (스피커가 없으면 예전처럼 조준한 시각 기준)
    def _announce(self, name):
        if self.speaker: self.speaker.announce(name)
    def _say_stop(self):
        if self.speaker: self.speaker.stop()
    def _cancel_spray_notice(self):
        """분사 전에 카운트다운을 취소할 때: 분사 타이머를 멈추고, 나오고 있거나 기다리던 분사 안내를 끊고
        대피 방송으로 돌아감. ("곧 분사"라고 방송하는데 물이 안 나가는 일이 없게. 불이 다시 보이면 안내부터 다시 함)"""
        self._cancel_timer()
        if self.speaker is not None and self.with_notice:
            self.speaker.announce("danger")

    # ---- 분사 시각 맞추기 ----
    # 예전에는 update()(0.5초 주기)가 "시작 시각 + COUNTDOWN_SEC"를 지났는지 확인할 때 펌프를 켰음.
    #   1) 방송 시작 시각은 재생 프로그램을 띄운 시각이라, 실제 소리(블루투스 지연 포함)보다 빠름
    #   2) COUNTDOWN_SEC는 사람이 적은 숫자라 방송 속 "…2, 1" 끝과 맞지 않음 (값에 따라 빠르거나 늦음)
    #   3) 확인을 0.5초마다 하므로 예정 시각보다 0~0.5초(판단이 오래 걸린 회차는 더) 늦게 켜짐. 늦는 정도가 매번 다름
    # → 방송이 '끝난' 순간을 스피커가 바로 알려 주고(_onNoticeEnd), 예정 시각에 타이머가 바로 펌프를 켬
    def _spray_deadline(self, now):
        """분사 예정 시각(time.monotonic). 방송이 아직 나오는 중이라 모르면 None"""
        if not self.with_notice:
            return self.t0 + self.wait_sec               # 재분사·스피커 없음: 조준한 시각 기준
        started = self.speaker.started_at("spray")
        if started is None:
            return None                                  # 앞 방송(대피)이 끝나길 기다리는 중
        finished = self.speaker.finished_at("spray")
        if finished is not None:
            return finished + max(0.0, SPRAY_AFTER_NOTICE_SEC)
        if self.speaker.is_playing("spray"):
            if now - started >= NOTICE_TIMEOUT_SEC:      # 재생 프로그램이 멈춘 것으로 보고 분사 (불을 끄는 게 우선)
                return now
            return None
        return started + self.wait_sec                   # 방송 실패(파일·스피커 오류): 방송 길이만큼 기다린 뒤 분사

    def _countdown(self, now):
        """카운트다운 중 매 update()에서: 예정 시각이 지났으면 바로 분사, 아직이면 그 시각에 타이머를 맞춤"""
        deadline = self._spray_deadline(now)
        if deadline is None:
            started = self.speaker.started_at("spray") if self.speaker else None
            self._note("분사 안내 방송 대기 중 (대피 방송이 끝나면 시작)" if started is None
                       else "분사 안내 방송 중 → 방송이 끝나는 순간 분사")
            return
        left = int(deadline - now + 0.999)               # 남은 초 (올림)
        if left > 0 and left != self.last_count:
            print(f"    [카운트다운] {left}")
            self.last_count = left
        self._schedule_spray(deadline, now)

    def _schedule_spray(self, deadline, now):
        """잠금을 잡은 상태에서 부름. 예정 시각이 지났으면 바로 분사, 아니면 그 시각에 타이머"""
        if deadline <= now:
            self._start_spray()
            return
        if self._timer is not None and self.spray_at == deadline:
            return                                       # 같은 시각으로 이미 맞춰 둠
        self._cancel_timer()
        self.spray_at = deadline
        self._timer = threading.Timer(deadline - now, self._onSprayTimer, args=(deadline,))
        self._timer.daemon = True
        self._timer.start()

    def _cancel_timer(self):
        if self._timer is not None:
            self._timer.cancel()
        self._timer, self.spray_at = None, None

    def _onNoticeEnd(self, name, finished):
        """스피커 스레드가 부름: 방송이 끝까지 재생된 순간. 분사 안내였으면 바로(또는 SPRAY_AFTER_NOTICE_SEC 뒤) 분사"""
        if name != "spray":
            return
        with self._lock:
            if self.state != "카운트다운" or not self.with_notice:
                return
            self._schedule_spray(finished + max(0.0, SPRAY_AFTER_NOTICE_SEC), time.monotonic())

    def _onSprayTimer(self, deadline):
        """타이머 스레드가 부름: 분사 예정 시각"""
        with self._lock:
            if self.spray_at != deadline:                # 그 사이 취소되거나 다른 시각으로 바뀜
                return
            self._timer, self.spray_at = None, None
            self._start_spray()

    def _start_spray(self):
        """잠금을 잡은 상태에서 부름. 지금 분사해도 되는지 마지막으로 확인하고 펌프 ON
        (타이머는 update() 사이에 불리므로, 그 사이 들어온 명령으로 리셋·불 꺼짐·센서 무효를 다시 확인)"""
        c = self.cmd
        if self.state != "카운트다운" or c.get("level", 0) != 3:
            return
        if not (c.get("fire_present") and c.get("fire_points")) or c.get("fire_cleared"):
            return      # 불 없음·센서 무효 → 다음 update()가 취소하거나, 불이 다시 보이면 그때 분사
        if self.unknown_since is not None or self.aim_result is None:
            return
        result, point = self.aim_result, self.aim_point
        if self.pump.on(self.pump.power_for(result["distance"])):
            self.spray_count += 1
            self._go("분사중", f"워터펌프 ON {self.pump.power * 100:.0f}% "
                              f"({self._where(point, result)}, {self.spray_count}/{SPRAY_MAX_COUNT}회)")
    
    def _update_roi_worker(self, level, inside):
        """ROI 안 작업자 여부가 바뀌었을 때만: 다음 반복 방송을 ROI 안내 ↔ 기본 방송으로 교체"""
        if inside == self.roi_worker:
            return                                   # 그대로면 아무것도 안 함 (0.5초마다 다시 부르지 않음)
        self.roi_worker = inside
        base = "check" if level == 1 else "warn"
        name = "warn_roi" if inside else base
        if self.speaker:
            self.speaker.set_repeat(name)
        self._note(f"ROI 작업자 {'있음' if inside else '없음'} → 다음 반복 방송: {name}")
            