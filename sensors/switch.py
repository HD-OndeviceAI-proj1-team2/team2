# 스위치(버튼) 하나를 읽는 클래스. 눌리면 등록해 둔 동작을 실행합니다. (인터럽트 방식)
# 버튼을 누르면 '무슨 일을 할지'는 이 파일이 모릅니다. 밖에서 동작(함수)을 넘겨주면 눌릴 때 그 함수를 부릅니다.
#
# 연결 방법
#   스위치 한쪽 -> GPIO 핀, 다른 쪽 -> GND   (내부 풀업 저항을 쓰므로 외부 저항은 필요 없음)
#   눌렀을 때 핀이 LOW가 되고, gpiozero가 알아서 '눌림'으로 바꿔 줍니다.
#
# 사용 방법 (둘 중 편한 쪽, 또는 둘 다)
#   1) 눌리면 함수를 실행
#        def reset():
#            print("눌렸습니다")
#        switch = Switch(16, on_press=reset)
#
#   2) 메인 루프에서 '눌린 적이 있는지' 확인
#        switch = Switch(16)
#        if switch.was_pressed():     마지막으로 확인한 뒤 눌렸으면 True (확인하면 초기화)
#            ...
#
#   switch.is_pressed()              지금 눌려 있으면 True
#   switch.close()                   핀 반납
#
# 주의
#   - on_press로 넘긴 함수는 메인 루프와 다른 스레드에서 실행됩니다. 오래 걸리는 일은 넣지 마세요.
#   - 눌릴 때 신호가 여러 번 튀는(채터링) 것은 bounce_time으로 걸러 줍니다.
#   - 공식 문서: https://gpiozero.readthedocs.io/en/stable/api_input.html#button

import threading

from gpiozero import Button

from actuators.base import Device


class Switch(Device):
    """스위치 하나. 눌리면 on_press 함수를 실행하고, 눌린 적이 있는지도 기억해 둡니다."""

    def __init__(self, pin, on_press=None, bounce_time=0.05, pin_factory=None):
        # 부모 클래스(Device)의 준비 작업을 먼저 실행 (self.closed = False)
        super().__init__()

        # 눌렸을 때 실행할 함수. 없으면 None (was_pressed()로만 확인해도 됨)
        self.on_press = on_press

        # 눌린 적이 있다는 표시. 콜백은 다른 스레드에서 실행되므로 threading.Event를 씀
        self.pressed_event = threading.Event()

        # pull_up=True: 내부 풀업 저항 사용 (스위치 한쪽은 GND에 연결)
        # bounce_time: 이 시간(초) 안에 또 바뀐 신호는 무시 (채터링 방지)
        self.button = Button(pin, pull_up=True, bounce_time=bounce_time, pin_factory=pin_factory)

        # 눌리는 순간(인터럽트) gpiozero가 이 함수를 부릅니다.
        self.button.when_pressed = self.handle_press

    def handle_press(self):
        """버튼이 눌린 순간 불립니다. 표시를 남기고, 등록된 동작을 실행합니다."""
        self.pressed_event.set()
        if self.on_press is not None:
            self.on_press()

    def is_pressed(self):
        """지금 눌려 있으면 True."""
        self.check_open()
        return self.button.is_pressed

    def was_pressed(self):
        """마지막으로 확인한 뒤 눌린 적이 있으면 True. 확인하면 표시를 지웁니다."""
        self.check_open()
        if self.pressed_event.is_set():
            self.pressed_event.clear()
            return True
        return False

    def off(self):
        """스위치는 끌 것이 없으므로, 눌린 표시만 지웁니다. (close()가 불러 줍니다)"""
        self.pressed_event.clear()

    def status(self):
        """지금 눌려 있는지 알려 줍니다. 예: {"device": "switch", "pressed": False}"""
        self.check_open()
        return {"device": "switch", "pressed": self.button.is_pressed}

    def release(self):
        """gpiozero 핀을 반납합니다. (close()가 대신 불러 줍니다)"""
        # 반납한 뒤에는 콜백이 불리지 않도록 먼저 떼어 냄
        self.button.when_pressed = None
        self.button.close()
