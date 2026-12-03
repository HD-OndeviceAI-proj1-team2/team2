# 능동(Active) 부저

# ============================================================
# [참고] gpiozero Buzzer 사용법 정리
# 공식 문서: https://gpiozero.readthedocs.io/en/stable/api_output.html
# ============================================================
#
# 만드는 방법
#   Buzzer(23, active_high=True, initial_value=False, pin_factory=None)
#   - 첫 번째 값: 부저 핀 번호 (필수)
#   - active_high: True면 핀이 HIGH일 때 울림 (기본값 True)
#   - initial_value: False면 꺼진 상태로 시작 (기본값 False)
#
# 이 파일에서 쓰는 것
#   buzzer.beep(on_time=1, off_time=1, n=None, background=True)
#                         켜짐/꺼짐 반복
#                         - on_time: 울리는 시간(초), off_time: 쉬는 시간(초)
#                         - n: 반복 횟수 (None이면 끌 때까지 계속)
#                         - background=True: 뒤에서 반복하고 바로 다음 줄로 넘어감
#   buzzer.off()          부저 끄기 (반복 중이면 멈춤)
#   buzzer.close()        핀 반납
#
# 이 파일에서 안 쓰지만 있는 것
#   buzzer.on()           계속 울리기
#   buzzer.toggle()       켜짐/꺼짐 뒤집기
#   buzzer.is_active      지금 울리는 중이면 True, 아니면 False
#   buzzer.value          울리는 중이면 1, 아니면 0 (값을 넣어서 바꿀 수도 있음)
#
# 참고: LED의 blink()와 사용법이 똑같음
# ============================================================

from gpiozero import (
    Buzzer as GpioBuzzer,
)  # 내 클래스 이름과 겹치지 않게 GpioBuzzer로 부름

from actuators.base import Device

# 기본 속도표: {속도 이름: (울리는 시간, 쉬는 시간)}  단위는 초
# 실제 값은 actuators_config.py에서 정해서 넘겨줍니다.
DEFAULT_SPEEDS = {
    "slow": (0.2, 0.8),
    "fast": (0.1, 0.2),
}


class Buzzer(Device):
    """능동 부저. beep()으로 시작하면 off()를 부를 때까지 계속 울립니다."""

    def __init__(self, pin, speeds=None, pin_factory=None):
        super().__init__()

        # 속도표를 따로 받지 않았으면 기본 속도표를 사용
        if speeds is None:
            speeds = DEFAULT_SPEEDS
        self.speeds = speeds

        # gpiozero의 Buzzer를 안에 넣어 두고 사용합니다.
        self.buzzer = GpioBuzzer(pin, pin_factory=pin_factory)

        # 지금 울리고 있는 속도. 처음에는 안 울리니까 None
        self.speed = None

    def beep(self, speed):
        """지정한 속도로 계속 울립니다. 예: buzzer.beep("fast")"""
        self.check_open()

        # 속도표에 없는 속도면 오류
        if speed not in self.speeds:
            raise ValueError("허용되지 않은 속도입니다: " + str(speed))

        # 같은 속도로 이미 울리고 있으면 아무것도 하지 않음
        # (다시 시작하면 '삐' 주기가 중간에 끊기기 때문)
        if speed == self.speed:
            return

        on_time, off_time = self.speeds[speed]

        # n=None: 횟수 제한 없이 계속 반복
        # background=True: 반복은 gpiozero가 뒤에서 처리하고, 이 함수는 바로 끝남
        # 새로 beep()을 부르면 gpiozero가 이전 반복을 알아서 멈춤
        self.buzzer.beep(on_time=on_time, off_time=off_time, n=None, background=True)

        self.speed = speed

    def off(self):
        """부저를 바로 멈춥니다."""
        self.check_open()
        self.buzzer.off()
        self.speed = None

    def status(self):
        """울리는지와 속도를 알려 줍니다. 예: {"device": "buzzer", "speed": "fast"}"""
        return {"device": "buzzer", "speed": self.speed}

    def release(self):
        """gpiozero 핀을 반납합니다. (close()가 대신 불러 줍니다)"""
        self.buzzer.close()
