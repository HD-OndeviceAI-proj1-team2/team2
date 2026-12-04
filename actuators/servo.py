# 서보모터 (각도를 정하면 그 각도로 움직임)

# ============================================================
# [참고] gpiozero AngularServo 사용법 정리
# 공식 문서: https://gpiozero.readthedocs.io/en/stable/api_output.html#angularservo
# ============================================================
#
# 만드는 방법
#   AngularServo(25, initial_angle=0, min_angle=-90, max_angle=90,
#                min_pulse_width=0.5/1000, max_pulse_width=2.5/1000, pin_factory=None)
#   - 첫 번째 값: 서보 신호선 핀 번호 (필수)
#   - initial_angle: 처음 각도 (None이면 신호를 보내지 않고 시작)
#   - min_angle, max_angle: 움직일 수 있는 각도 범위
#   - min_pulse_width, max_pulse_width: 최소/최대 각도에 해당하는 펄스 폭 (초). 서보마다 다름
#
# 이 파일에서 쓰는 것
#   servo.angle = 45     각도 정하기
#   servo.detach()       신호 끊기 (떨림과 발열이 없어지고, 모터는 힘을 풂)
#   servo.close()        핀 반납
#
# 이 파일에서 안 쓰지만 있는 것
#   servo.mid()          가운데(0도)로 이동
#   servo.min()          최소 각도로 이동
#   servo.max()          최대 각도로 이동
#   servo.is_active      신호를 보내는 중이면 True
#
# 연결: 신호선(주황/노랑) -> GPIO 핀, 전원선(빨강) -> 외부 어댑터 5V, GND선(갈색/검정) -> 어댑터 GND
#       어댑터 GND와 라즈베리파이 GND를 서로 연결해야 합니다. (전원선은 라즈베리파이 5V 핀에 연결하지 마세요)
# 참고: gpiozero 기본 PWM은 소프트웨어 방식이라 서보가 미세하게 떨릴 수 있습니다.
# ============================================================

from gpiozero import AngularServo

from actuators.base import Device

# 움직일 수 있는 각도 범위 (도)
MIN_ANGLE = -90
MAX_ANGLE = 90

# 펄스 폭 기본값 (초). 실제 값은 actuators_config.py에서 정해서 넘겨줍니다.
DEFAULT_MIN_PULSE = 0.5 / 1000
DEFAULT_MAX_PULSE = 2.5 / 1000


class Servo(Device):
    """서보모터. move()로 각도를 정하면 off()를 부를 때까지 그 각도를 유지합니다."""

    def __init__(self, pin, min_pulse=DEFAULT_MIN_PULSE, max_pulse=DEFAULT_MAX_PULSE, pin_factory=None):
        # 부모 클래스(Device)의 준비 작업을 먼저 실행 (self.closed = False)
        super().__init__()

        # gpiozero의 AngularServo를 안에 넣어 두고 사용합니다.
        # 처음에는 가운데(0도)로 시작합니다.
        self.servo = AngularServo(
            pin,
            initial_angle=0,
            min_angle=MIN_ANGLE,
            max_angle=MAX_ANGLE,
            min_pulse_width=min_pulse,
            max_pulse_width=max_pulse,
            pin_factory=pin_factory,
        )

        # 지금 각도. 신호를 끊은 상태면 None
        self.angle = 0

    def move(self, angle):
        """지정한 각도로 움직입니다. 예: servo.move(45)

        움직이는 데 걸리는 시간은 기다려 주지 않습니다. (필요하면 부른 쪽에서 sleep을 하세요)
        """
        self.check_open()

        # 숫자가 아니면 오류 (True/False도 숫자로 보지 않음)
        if isinstance(angle, bool) or not isinstance(angle, (int, float)):
            raise ValueError("각도는 숫자여야 합니다: " + str(angle))

        # 움직일 수 있는 범위를 벗어나면 오류
        if angle < MIN_ANGLE or angle > MAX_ANGLE:
            raise ValueError("각도는 {}~{}도 사이여야 합니다: {}".format(MIN_ANGLE, MAX_ANGLE, angle))

        self.servo.angle = angle
        self.angle = angle

    def off(self):
        """신호를 끊습니다. 떨림과 발열이 없어지지만, 모터가 힘을 풀어 손으로 돌릴 수 있게 됩니다."""
        self.check_open()
        self.servo.detach()
        self.angle = None

    def status(self):
        """현재 각도를 알려 줍니다. 예: {"device": "servo", "angle": 45}  (신호를 끊었으면 None)"""
        return {"device": "servo", "angle": self.angle}

    def release(self):
        """gpiozero 핀을 반납합니다. (close()가 대신 불러 줍니다)"""
        self.servo.close()
