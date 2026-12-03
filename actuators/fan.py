# 환풍기 (DC 모터를 L293D 모터 드라이버로 켜고 끄기)
#
# 연결: GPIO 핀 -> L293D의 IN1, IN2는 GND, EN1은 5V에 연결해 둡니다.
#   IN1이 HIGH면 모터가 한 방향으로 돌고, LOW면 멈춥니다.
#   속도는 조절하지 않고 일정하게 돕니다.
#   바람이 거꾸로 불면 코드가 아니라 모터 선 두 가닥을 서로 바꾸세요.

# ============================================================
# [참고] gpiozero OutputDevice 사용법 정리
# 공식 문서: https://gpiozero.readthedocs.io/en/stable/api_output.html
# ============================================================
#
# 만드는 방법
#   OutputDevice(24, active_high=True, initial_value=False, pin_factory=None)
#   - 첫 번째 값: L293D IN1에 연결한 핀 번호 (필수)
#   - active_high: True면 핀이 HIGH일 때 켜짐 (기본값 True)
#   - initial_value: False면 꺼진 상태로 시작 (기본값 False)
#
# 이 파일에서 쓰는 것
#   fan.on()      켜기
#   fan.off()     끄기
#   fan.close()   핀 반납
# ============================================================

from gpiozero import OutputDevice

from actuators.base import Device


class Fan(Device):
    """환풍기. on()으로 켜면 off()를 부를 때까지 일정한 속도로 돌아갑니다."""

    def __init__(self, pin, pin_factory=None):
        super().__init__()

        # gpiozero의 OutputDevice를 안에 넣어 두고 사용합니다.
        self.fan = OutputDevice(pin, initial_value=False, pin_factory=pin_factory)

        # 지금 돌아가는 중인지 기억. 처음에는 꺼져 있으니까 False
        self.is_on = False

    def on(self):
        """환풍기를 켭니다. 이미 켜져 있으면 아무것도 하지 않습니다."""
        self.check_open()

        # 이미 켜져 있으면 다시 켤 필요가 없음
        if self.is_on:
            return

        self.fan.on()
        self.is_on = True

    def off(self):
        """환풍기를 바로 끕니다."""
        self.check_open()
        self.fan.off()
        self.is_on = False

    def status(self):
        """켜져 있는지 알려 줍니다. 예: {"device": "fan", "on": True}"""
        return {"device": "fan", "on": self.is_on}

    def release(self):
        """gpiozero 핀을 반납합니다. (close()가 대신 불러 줍니다)"""
        self.fan.close()
