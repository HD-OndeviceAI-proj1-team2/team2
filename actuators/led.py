# 빨강, 초록 LED 2개

# ============================================================
# [참고] gpiozero LED 사용법 정리
# 공식 문서: https://gpiozero.readthedocs.io/en/stable/api_output.html
# ============================================================
#
# 만드는 방법
#   LED(17, active_high=True, initial_value=False, pin_factory=None)
#   - 첫 번째 값: LED 핀 번호 (필수)
#   - active_high: True면 핀이 HIGH일 때 켜짐 (기본값 True)
#   - initial_value: False면 꺼진 상태로 시작 (기본값 False)
#
# 이 파일에서 쓰는 것
#   led.on()              켜기
#   led.off()             끄기 (깜빡이는 중이면 멈춤)
#   led.close()           핀 반납
#
# 이 파일에서 안 쓰지만 있는 것
#   led.toggle()          켜짐/꺼짐 뒤집기
#   led.blink(on_time=1, off_time=1, n=None, background=True)
#                         켜짐/꺼짐 반복 (n=None이면 계속, 시간 단위는 초)
#   led.is_lit            켜져 있으면 True
#
# 참고: TrafficLights는 빨강·노랑·초록 세 핀을 모두 요구해서
#       (노랑 없이는 만들 수 없음) LED 두 개를 따로 만들어 씁니다.
# ============================================================

from gpiozero import LED

from actuators.base import Device

# 사용할 수 있는 색상 목록. 이 두 가지 외의 값은 받지 않습니다.
COLORS = ["red", "green"]


class Led(Device):
    """빨강·초록 LED. 한 번에 하나의 색만 켜집니다."""

    def __init__(self, red_pin, green_pin, pin_factory=None):
        # 부모 클래스(Device)의 준비 작업을 먼저 실행 (self.closed = False)
        super().__init__()

        # gpiozero의 LED를 색마다 하나씩 안에 넣어 두고 사용합니다.
        # pin_factory는 테스트할 때만 쓰고, 평소에는 None(생략)입니다.
        self.red = LED(red_pin, pin_factory=pin_factory)
        self.green = LED(green_pin, pin_factory=pin_factory)

        # 지금 켜져 있는 색. 처음에는 아무것도 안 켜져 있으니 None
        self.color = None

    def on(self, color):
        """지정한 색의 LED만 켜고 나머지는 끕니다. 예: light.on("red")"""
        self.check_open()

        # 허용하지 않은 색이면 오류
        if color not in COLORS:
            raise ValueError("허용되지 않은 색상입니다: " + str(color))

        # 같은 색이 이미 켜져 있으면 아무것도 하지 않음
        if color == self.color:
            return

        # 먼저 전부 끄고, 원하는 색 하나만 켜기
        self.red.off()
        self.green.off()
        if color == "red":
            self.red.on()
        elif color == "green":
            self.green.on()

        self.color = color

    def off(self):
        """모든 LED를 끕니다."""
        self.check_open()
        self.red.off()
        self.green.off()
        self.color = None

    def status(self):
        """현재 켜진 색을 알려 줍니다. 예: {"device": "led", "color": "red"}"""
        return {"device": "led", "color": self.color}

    def release(self):
        """gpiozero 핀을 반납합니다. (close()가 대신 불러 줍니다)"""
        self.red.close()
        self.green.close()
