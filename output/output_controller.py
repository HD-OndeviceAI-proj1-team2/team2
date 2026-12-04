"""
하드웨어 지휘 파일
판단 코드에서 cmd 딕셔너리를 받아 buzzer, fan, led, servo, water_pump를 제어한다.

  handle_command(cmd) : 판단 코드가 값이 바뀔 때 부름. 값만 저장하고 바로 끝남
  update()            : 메인 루프가 0.5초마다 부름. 저장된 값과 시간을 보고 장치를 한 단계씩 움직임
  all_off()           : 종료할 때 모든 장치 끄기

대피 대응 순서
  대피 진입 → LED·부저·환풍기 ON
  불 좌표 있음 → 서보 조준 → COUNTDOWN_SEC 후 펌프 ON
  분사 중 불이 움직이면 다시 조준
  불 꺼짐(fire_cleared) → 펌프 OFF (LED·부저는 대피 유지)
  정상(리셋) → 모두 OFF

'# ← 실제 함수로' 표시된 줄은 각 장치 파일의 실제 함수 이름으로 바꿔야 한다.
"""

import time

from . import buzzer, fan, led, servo, water_pump

COUNTDOWN_SEC = 5
PUMP_MAX_SEC = 60            # 안전장치: 이 시간이 넘으면 불이 있어도 펌프 정지
RGB_WIDTH = 640              # 불 좌표 x 범위 (RGB 카메라 가로 해상도)
PAN_RANGE = (-60.0, 60.0)    # 화면 왼쪽 끝 / 오른쪽 끝일 때 서보 각도


class HardwareController:
    def __init__(self):
        self.cmd = {"level": 0}
        self.state = "대기"          # 대기 → 경보중 → 카운트다운 → 분사중 → 분사종료
        self.t0 = 0.0
        self.last_count = None
        self.last_angle = None

    # ------------------------------------------------------------------
    def handle_command(self, cmd: dict):
        """판단 코드가 부름. 값만 저장하고 바로 끝남."""
        self.cmd = cmd

    def update(self):
        """메인 루프가 0.5초마다 부름."""
        c, now = self.cmd, time.monotonic()

        # ---- 대피가 아니면 전부 끔 ----
        if c.get("level") != 3:
            if self.state != "대기":
                self.all_off()
                self._go("대기", "대피 해제 → 모든 장치 OFF")
            return

        # ---- 대피 진입 ----
        if self.state == "대기":
            led.on()                                 # ← 실제 함수로 (빨간색 깜빡임)
            buzzer.on()                              # ← 실제 함수로
            fan.on()                                 # ← 실제 함수로
            self._go("경보중", f"대피 진입 (원인 {c.get('cause')}, 사람 {c.get('workers_present')})")

        fire = bool(c.get("fire_present")) and bool(c.get("fire_points"))

        # ---- 불 좌표 조준 → 카운트다운 시작 ----
        if self.state in ("경보중", "분사종료") and fire:
            self.aim(c["fire_points"][0])
            self.t0, self.last_count = now, None
            self._go("카운트다운", f"불 {c['fire_points'][0]} 조준, {COUNTDOWN_SEC}초 후 분사")

        # ---- 카운트다운 ----
        elif self.state == "카운트다운":
            if not fire:
                self._go("경보중", "카운트다운 중 불 사라짐 → 분사 취소")
                return
            self.aim(c["fire_points"][0])
            left = COUNTDOWN_SEC - int(now - self.t0)
            if left > 0 and left != self.last_count:
                print(f"    [카운트다운] {left}")
                self.last_count = left
            if now - self.t0 >= COUNTDOWN_SEC:
                water_pump.on()                      # ← 실제 함수로
                self.t0 = now
                self._go("분사중", "워터펌프 ON")

        # ---- 분사 중 ----
        elif self.state == "분사중":
            if c.get("fire_cleared") or not fire:
                water_pump.off()                     # ← 실제 함수로
                self._go("분사종료", "불 꺼짐 → 워터펌프 OFF (대피 유지)")
            elif now - self.t0 >= PUMP_MAX_SEC:
                water_pump.off()                     # ← 실제 함수로
                self._go("분사종료", f"안전장치: {PUMP_MAX_SEC}초 초과 → 펌프 강제 OFF")
            else:
                self.aim(c["fire_points"][0])        # 불이 움직이면 다시 조준

    # ------------------------------------------------------------------
    def aim(self, point):
        """불 좌표 x → 서보 각도."""
        x = max(0.0, min(float(RGB_WIDTH), float(point[0])))
        angle = round(PAN_RANGE[0] + (PAN_RANGE[1] - PAN_RANGE[0]) * x / RGB_WIDTH, 1)
        if angle != self.last_angle:                 # 같은 각도면 다시 안 보냄 (서보 떨림 방지)
            servo.set_angle(angle)                   # ← 실제 함수로
            self.last_angle = angle

    def all_off(self):
        water_pump.off()                             # ← 실제 함수로
        led.off()                                    # ← 실제 함수로
        buzzer.off()                                 # ← 실제 함수로
        fan.off()                                    # ← 실제 함수로

    def _go(self, state, msg):
        self.state = state
        print(f"    [하드웨어] {state}: {msg}")
