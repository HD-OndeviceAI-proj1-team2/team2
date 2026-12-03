# 워터펌프 (릴레이 모듈로 켜고 끄기)

# ============================================================
# [참고] gpiozero OutputDevice 사용법 정리
# 공식 문서: https://gpiozero.readthedocs.io/en/stable/api_output.html
# ============================================================
#
# 만드는 방법
#   OutputDevice(18, active_high=True, initial_value=False, pin_factory=None)
#   - 첫 번째 값: 릴레이 신호 핀 번호 (필수)
#   - active_high: True면 핀이 HIGH일 때 릴레이가 켜짐 (기본값 True)
#                  False면 핀이 LOW일 때 켜짐 (LOW 트리거 릴레이 모듈용)
#   - initial_value: False면 꺼진 상태로 시작 (기본값 False)
#
# 이 파일에서 쓰는 것
#   pump.on()      켜기
#   pump.off()     끄기
#   pump.close()   핀 반납
#
# 이 파일에서 안 쓰지만 있는 것
#   pump.toggle()      켜짐/꺼짐 뒤집기
#   pump.is_active     지금 켜져 있으면 True, 아니면 False
#   pump.value         켜져 있으면 1, 아니면 0 (값을 넣어서 바꿀 수도 있음)
# ============================================================

from gpiozero import OutputDevice

from actuators.base import Device


class WaterPump(Device):
    """워터펌프. on()으로 켜면 off()를 부를 때까지 계속 돌아갑니다."""

    def __init__(self, pin, active_high=True, pin_factory=None, name="water_pump"):
        super().__init__()

        # 펌프를 여러 개 쓸 때 어느 펌프인지 구분하는 이름 (status()에 들어감)
        self.name = name

        # gpiozero의 OutputDevice를 안에 넣어 두고 사용합니다.
        # active_high=False로 만들면, 켜라는 명령에 핀이 LOW가 됩니다.
        self.pump = OutputDevice(
            pin, active_high=active_high, initial_value=False, pin_factory=pin_factory
        )

        # 지금 돌아가는 중인지 기억. 처음에는 꺼져 있으니까 False
        self.is_on = False

    def on(self):
        """펌프를 켭니다. 이미 켜져 있으면 아무것도 하지 않습니다."""
        self.check_open()

        # 이미 켜져 있으면 다시 켤 필요가 없음
        if self.is_on:
            return

        self.pump.on()
        self.is_on = True

    def off(self):
        """펌프를 바로 끕니다."""
        self.check_open()
        self.pump.off()
        self.is_on = False

    def status(self):
        """이름과 켜져 있는지를 알려 줍니다. 예: {"device": "water_pump", "name": "pump1", "on": True}"""
        return {"device": "water_pump", "name": self.name, "on": self.is_on}

    def release(self):
        """gpiozero 핀을 반납합니다. (close()가 대신 불러 줍니다)"""
        self.pump.close()
