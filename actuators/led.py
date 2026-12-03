# 빨강, 노랑, 초록 LED 3개 (켜기 / 깜빡이기)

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
#   led.blink(on_time=1, off_time=1, n=None, background=True)
#                         켜짐/꺼짐 반복 (n=None이면 계속, background=True면 바로 다음 줄로 넘어감, 시간 단위는 초)
#   led.close()           핀 반납
#
# 이 파일에서 안 쓰지만 있는 것
#   led.toggle()          켜짐/꺼짐 뒤집기
#   led.is_lit            켜져 있으면 True
#
# 참고: 색마다 gpiozero LED를 하나씩 따로 만들어 씁니다. (self.red, self.yellow, self.green)
# ============================================================

from gpiozero import LED

from actuators.base import Device

# 사용할 수 있는 색상 목록. 이 세 가지 외의 값은 받지 않습니다.
COLORS = ["red", "yellow", "green"]

# 깜빡임 기본 간격(초): (켜진 시간, 꺼진 시간)
DEFAULT_BLINK = (0.5, 0.5)


class Led(Device):
    """빨강·노랑·초록 LED. 한 번에 하나의 색만 켜지거나 깜빡입니다."""

    def __init__(self, red_pin, green_pin, yellow_pin, pin_factory=None):
        # 부모 클래스(Device)의 준비 작업을 먼저 실행 (self.closed = False)
        super().__init__()

        # gpiozero의 LED를 색마다 하나씩 안에 넣어 두고 사용합니다.
        # pin_factory는 테스트할 때만 쓰고, 평소에는 None(생략)입니다.
        self.red = LED(red_pin, pin_factory=pin_factory)
        self.yellow = LED(yellow_pin, pin_factory=pin_factory)
        self.green = LED(green_pin, pin_factory=pin_factory)

        # 색 이름으로 LED를 찾기 위한 표 (위 세 개를 가리킬 뿐, 새로 만든 LED가 아님)
        self.leds = {"red": self.red, "yellow": self.yellow, "green": self.green}

        # 지금 켜져 있거나 깜빡이는 색. 처음에는 아무것도 없으니 None
        self.color = None
        # 깜빡이는 중이면 (켜진 시간, 꺼진 시간), 아니면 None
        self.blinking = None

    def check_color(self, color):
        """허용하지 않은 색이면 오류를 냅니다."""
        if color not in COLORS:
            raise ValueError("허용되지 않은 색상입니다: " + str(color))

    def all_off(self):
        """모든 LED를 끕니다. (깜빡이던 LED도 멈춥니다)"""
        self.red.off()
        self.yellow.off()
        self.green.off()

    def on(self, color):
        """지정한 색의 LED만 계속 켜고 나머지는 끕니다. 예: light.on("red")"""
        self.check_open()
        self.check_color(color)

        # 같은 색이 이미 계속 켜져 있으면 아무것도 하지 않음
        # (깜빡이는 중이면 '계속 켜짐'으로 바꿔야 하므로 그냥 넘어가지 않음)
        if color == self.color and self.blinking is None:
            return

        # 먼저 전부 끄고, 원하는 색 하나만 켜기
        self.all_off()
        self.leds[color].on()

        self.color = color
        self.blinking = None

    def blink(self, color, on_time=None, off_time=None):
        """지정한 색의 LED만 깜빡이고 나머지는 끕니다. off()나 on()을 부를 때까지 계속됩니다.

        예: light.blink("red")                          기본 간격(0.5초 / 0.5초)
            light.blink("yellow", on_time=0.2, off_time=0.8)
        """
        self.check_open()
        self.check_color(color)

        default_on, default_off = DEFAULT_BLINK
        if on_time is None:
            on_time = default_on
        if off_time is None:
            off_time = default_off

        # 같은 색, 같은 간격으로 이미 깜빡이고 있으면 아무것도 하지 않음
        # (다시 시작하면 깜빡임 주기가 중간에 끊기기 때문)
        if color == self.color and self.blinking == (on_time, off_time):
            return

        # 먼저 전부 끄고, 원하는 색 하나만 깜빡이기
        self.all_off()
        # n=None: 횟수 제한 없이 계속 반복
        # background=True: 반복은 gpiozero가 뒤에서 처리하고, 이 함수는 바로 끝남
        self.leds[color].blink(on_time=on_time, off_time=off_time, n=None, background=True)

        self.color = color
        self.blinking = (on_time, off_time)

    def off(self):
        """모든 LED를 끕니다."""
        self.check_open()
        self.all_off()
        self.color = None
        self.blinking = None

    def status(self):
        """현재 색과 깜빡임 여부를 알려 줍니다.
        예: {"device": "led", "color": "red", "blinking": True}
        """
        return {"device": "led", "color": self.color, "blinking": self.blinking is not None}

    def release(self):
        """gpiozero 핀을 반납합니다. (close()가 대신 불러 줍니다)"""
        self.red.close()
        self.yellow.close()
        self.green.close()
