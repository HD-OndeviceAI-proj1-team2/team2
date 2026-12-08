# 서보모터 (각도를 정하면 그 각도로 움직임) + 분사 조준 (카메라 픽셀 -> 바닥 좌표 -> 서보 각도)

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
#   servo.angle = 45     각도 정하기 (신호를 끊은 상태여도 다시 신호를 보내며 움직임)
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
#       그래서 detach_sec를 주면, 움직인 뒤 그 시간 동안 새 명령이 없을 때 신호를 끊어 떨림을 없앱니다.
#       (기어 마찰로 위치는 대부분 유지됩니다. 노즐이 무거워 처지면 detach_sec=None으로 두세요)
# ============================================================
#
# [분사 조준] 카메라 영상의 한 점(픽셀)을 향해 노즐을 돌리는 방법
#   1) 픽셀 -> 바닥 좌표(cm): 호모그래피(보정할 때 만든 3x3 행렬)로 변환
#   2) 펌프(서보 회전축)에서 그 점까지의 방향(각도)과 거리(cm)를 계산
#   3) 서보 가운데(0도)가 가리키는 방향을 빼서 서보 각도로 바꿈
#   (불꽃처럼 바닥에서 떠 있는 점은 height로 높이를 주면, 카메라 위치를 이용해 바로 아래 바닥 점으로 바꿔서 조준)
#
#   바닥 좌표계 (보정할 때 찍은 네 점 기준)
#     원점 = 1번 점(좌상), +x = 1번 -> 2번(우상) 방향, +y = 1번 -> 4번(좌하) 방향, 단위 cm
#   각도 기준
#     0도 = +x 방향, 90도 = +y 방향 (화면에서 보면 시계 방향으로 증가)
#   주의: 보정할 때의 카메라 해상도와 지금 해상도(예: 640x480)가 같아야 좌표가 맞습니다.
#
# 사용 예
#   보정값은 웹 도구(python -m calibration.servo_aim_web)로 만들고 아래처럼 불러옵니다.
#   from calibration.servo_aim import loadAimCalculator
#   aim = loadAimCalculator("calibration/servo_aim.json")   # 없으면 None
#   (직접 만들 때: AimCalculator(행렬 또는 .npy 경로, pump_x=-20, pump_y=20, ...))
#   servo = Servo(25, aim=aim, detach_sec=0.7)
#   result = servo.aim_at(312, 247)      # 불 좌표(픽셀, 박스 아래 가운데) 쪽으로 회전
#   result["distance"]                   # 펌프에서 목표까지 거리(cm) -> 펌프 세기 정할 때 사용
# ============================================================

import math
import threading

import numpy as np
from gpiozero import AngularServo

from output.base import Device

# 움직일 수 있는 각도 범위 (도)
MIN_ANGLE = -90
MAX_ANGLE = 90

# 펄스 폭 기본값 (초). 실제 값은 actuators_config.py에서 정해서 넘겨줍니다.
DEFAULT_MIN_PULSE = 0.5 / 1000
DEFAULT_MAX_PULSE = 2.5 / 1000

# 조준할 때 이 각도(도)보다 작은 변화는 움직이지 않음 (불 위치가 조금씩 흔들려서 서보가 떠는 것 방지)
DEFAULT_DEADBAND = 1.0


def wrap180(angle):
    """각도를 -180 ~ 180도 사이로 바꿉니다. 예: 190 -> -170"""
    return (angle + 180.0) % 360.0 - 180.0


class AimCalculator:
    """카메라 픽셀 -> 바닥 좌표(cm) -> 서보 각도 계산만 합니다. (GPIO를 쓰지 않음)

    값은 모두 직접 재거나 보정해서 넣습니다.
      homography      : 픽셀 -> 바닥 cm 3x3 행렬, 또는 그 행렬을 저장한 .npy 파일 경로
      pump_x, pump_y  : 펌프(서보 회전축)의 바닥 좌표 (cm)
      center_heading  : 서보가 0도일 때 노즐이 가리키는 방향 (바닥 좌표계 각도, 도)
      reverse         : 서보가 반대로 돌면 True
      trim            : 항상 같은 쪽으로 빗나가면 조정하는 미세 보정 (도)
      gain            : 가운데는 맞는데 양옆으로 갈수록 덜/더 돌면 조정하는 배율
      servo_min/max   : 서보에 보낼 수 있는 각도 범위 (노즐이 부딪히는 곳이 있으면 좁힘)
      camera          : 카메라 렌즈 위치 (바닥 x, 바닥 y, 바닥에서 높이) cm. 바닥 보정으로 계산
                        (calibration/servo_aim.py cameraPose). None이면 떠 있는 점의 높이 보정을 하지 않음
    """

    def __init__(self, homography, pump_x, pump_y, center_heading=0.0, reverse=False,
                 trim=0.0, gain=1.0, servo_min=MIN_ANGLE, servo_max=MAX_ANGLE, camera=None):
        # 파일 경로를 받으면 불러오고, 행렬을 받으면 그대로 씀
        if isinstance(homography, str):
            homography = np.load(homography)
        self.h = np.asarray(homography, dtype=np.float64)
        if self.h.shape != (3, 3):
            raise ValueError("호모그래피는 3x3 행렬이어야 합니다: " + str(self.h.shape))

        if servo_min < MIN_ANGLE or servo_max > MAX_ANGLE or servo_min >= servo_max:
            raise ValueError("서보 범위는 {}~{}도 안에서 최소 < 최대여야 합니다: {}, {}".format(
                MIN_ANGLE, MAX_ANGLE, servo_min, servo_max))
        if gain <= 0:
            raise ValueError("gain은 0보다 커야 합니다: " + str(gain))

        self.pump_x = float(pump_x)
        self.pump_y = float(pump_y)
        self.center_heading = wrap180(float(center_heading))
        self.reverse = bool(reverse)
        self.trim = float(trim)
        self.gain = float(gain)
        self.servo_min = float(servo_min)
        self.servo_max = float(servo_max)
        self.camera = None if camera is None else tuple(float(v) for v in camera)

    def to_floor(self, px, py, height=0.0):
        """카메라 픽셀 -> 바닥 좌표(cm). 변환할 수 없는 점(카메라 수평선 너머 등)이면 None

        height: 그 점이 바닥에서 떠 있는 높이 (cm). 예: 불 박스 아래 끝 = 촛불 심지 높이
          호모그래피는 바닥 위의 점만 맞게 바꿉니다. 떠 있는 점은 카메라에서 보면 그 뒤(카메라에서 더 먼 쪽)
          바닥 점과 겹쳐 보이므로, 카메라 쪽으로 (1 - 높이/카메라 높이)만큼 당겨 '바로 아래 바닥 점'을 구합니다.
          카메라가 낮고 비스듬할수록 차이가 큽니다. 카메라 위치(camera)를 모르면 높이 보정 없이 계산합니다.
        """
        v = self.h @ np.array([px, py, 1.0])
        if abs(v[2]) < 1e-9:
            return None
        x, y = float(v[0] / v[2]), float(v[1] / v[2])
        if height and self.camera is not None:
            cam_x, cam_y, cam_h = self.camera
            if height >= cam_h:              # 카메라보다 높은 점은 계산할 수 없음
                return None
            k = 1.0 - height / cam_h
            x, y = cam_x + (x - cam_x) * k, cam_y + (y - cam_y) * k
        return x, y

    def solve(self, px, py, height=0.0):
        """카메라 픽셀 한 점을 맞히는 서보 각도를 계산합니다. 변환할 수 없는 점이면 None
        height: 목표가 바닥에서 떠 있는 높이 (cm, to_floor 참고). 바닥에 있는 점이면 0

        돌려주는 값 (딕셔너리)
          floor        : 목표의 바닥 좌표 (x, y) cm
          distance     : 펌프에서 목표까지 거리 (cm)
          bearing      : 펌프에서 본 목표 방향 (바닥 좌표계 각도, 도)
          command      : 계산된 서보 각도 (범위 제한 전)
          angle        : 실제로 보낼 서보 각도 (servo_min~servo_max로 제한)
          out_of_range : 서보가 돌 수 있는 범위 밖이면 True (이때 분사하면 엉뚱한 곳에 뿌림)
        """
        floor = self.to_floor(px, py, height)
        if floor is None:
            return None

        dx = floor[0] - self.pump_x
        dy = floor[1] - self.pump_y
        bearing = math.degrees(math.atan2(dy, dx))              # 펌프에서 본 목표 방향
        relative = wrap180(bearing - self.center_heading)       # 서보 가운데 방향 기준 상대 각도
        sign = -1.0 if self.reverse else 1.0
        command = sign * relative * self.gain + self.trim
        angle = min(max(command, self.servo_min), self.servo_max)

        return {
            "floor": floor,
            "distance": math.hypot(dx, dy),
            "bearing": bearing,
            "command": command,
            "angle": angle,
            "out_of_range": abs(angle - command) > 1e-6,
        }


class Servo(Device):
    """서보모터. move()로 각도를 정하면 off()를 부를 때까지 그 각도를 유지합니다.

    aim(AimCalculator)을 넘겨주면 aim_at(px, py)로 카메라 픽셀 한 점을 향해 돌릴 수 있습니다.
    detach_sec를 넘겨주면, 움직인 뒤 그 시간(초) 동안 새 명령이 없을 때 신호를 끊어 떨림을 없앱니다.
    분사하는 동안에는 hold(True)로 신호를 끊지 않게 하세요. 신호가 끊긴 서보는 힘이 없어서
    물 압력·호스가 노즐을 밀면 엉뚱한 방향으로 돌아갑니다.
    """

    def __init__(self, pin, min_pulse=DEFAULT_MIN_PULSE, max_pulse=DEFAULT_MAX_PULSE, pin_factory=None,
                 aim=None, detach_sec=None, deadband=DEFAULT_DEADBAND):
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

        # 지금 각도 (마지막으로 보낸 각도). off()로 힘을 풀었으면 None
        self.angle = 0

        # 지금 신호를 보내는 중인지. 자동으로 신호를 끊으면 False (각도는 기어 마찰로 유지)
        self.attached = True

        # 조준 계산기 (없으면 aim_at()을 쓸 수 없음)
        self.aim = aim
        self.deadband = deadband

        # 자동으로 신호 끊기: 타이머는 다른 스레드에서 실행되므로 lock으로 move()와 겹치지 않게 함
        self.detach_sec = detach_sec
        self.lock = threading.Lock()
        self.detach_timer = None
        self.move_count = 0      # 몇 번째 명령인지. 이전 명령의 타이머가 늦게 실행돼도 무시하려고 씀
        self.holding = False     # True면 자동으로 신호를 끊지 않음 (hold 참고)
        self._start_detach_timer()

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

        with self.lock:
            self.servo.angle = angle
            self.angle = angle
            self.attached = True
            self.move_count += 1
        self._start_detach_timer()

    def aim_at(self, px, py, height=0.0):
        """카메라 픽셀 (px, py)를 향해 노즐을 돌립니다. 예: servo.aim_at(312, 247, height=2.0)

        불 박스라면 '박스 아래 가운데' 점을 넘기고, 그 점이 바닥에서 떠 있으면(촛불 심지 등) 높이(cm)를 height로.
        계산 결과(AimCalculator.solve 참고)를 돌려줍니다. 변환할 수 없는 점이면 움직이지 않고 None.
        서보 범위 밖이면 끝 각도까지만 돌고 result["out_of_range"]가 True입니다. (부른 쪽에서 분사하지 말 것)
        """
        self.check_open()
        if self.aim is None:
            raise RuntimeError("조준 계산기(aim)가 없습니다. Servo(..., aim=AimCalculator(...))로 만드세요.")

        result = self.aim.solve(px, py, height)
        if result is None:
            return None

        # 작은 변화는 무시 (불 위치가 흔들릴 때마다 서보가 떠는 것 방지). 힘을 푼 상태(None)면 항상 움직임
        if self.angle is None or abs(result["angle"] - self.angle) >= self.deadband:
            self.move(result["angle"])
        return result

    def off(self):
        """신호를 끊습니다. 떨림과 발열이 없어지지만, 모터가 힘을 풀어 손으로 돌릴 수 있게 됩니다."""
        self.check_open()
        self._cancel_detach_timer()
        with self.lock:
            self.servo.detach()
            self.angle = None
            self.attached = False
            self.holding = False

    def hold(self, on=True):
        """분사하는 동안 노즐이 밀리지 않게 서보를 붙잡습니다. 예: servo.hold(True) → 분사 → servo.hold(False)

        on=True : 자동으로 신호를 끊지 않음. 이미 끊겨 있었으면 마지막 각도로 다시 신호를 보내 힘을 줌
        on=False: 붙잡기를 풀고, 원래대로 detach_sec 뒤에 신호를 끊음
        같은 값으로 여러 번 불러도 됩니다. (이미 그 상태면 아무것도 하지 않음)
        """
        self.check_open()
        if on:
            self._cancel_detach_timer()
            with self.lock:
                if self.holding:
                    return
                self.holding = True
                self.move_count += 1                 # 이미 시작된 예전 끊기 타이머가 끊지 못하게
                if self.angle is not None and not self.attached:
                    self.servo.angle = self.angle    # 같은 각도로 다시 신호 → 밀려 있었으면 제자리로
                    self.attached = True
        else:
            with self.lock:
                was_holding, self.holding = self.holding, False
            if was_holding:
                self._start_detach_timer()

    def status(self):
        """현재 각도를 알려 줍니다. 예: {"device": "servo", "angle": 45, "attached": True}
        (off()로 힘을 풀었으면 angle이 None, 자동으로 신호만 끊었으면 attached가 False)"""
        return {"device": "servo", "angle": self.angle, "attached": self.attached}

    def release(self):
        """gpiozero 핀을 반납합니다. (close()가 대신 불러 줍니다)"""
        self._cancel_detach_timer()
        self.servo.close()

    # ── 자동으로 신호 끊기 (내부용) ──────────
    def _start_detach_timer(self):
        """detach_sec 뒤에 신호를 끊도록 타이머를 다시 맞춥니다. (움직일 때마다 처음부터 다시 셈)"""
        if self.detach_sec is None or self.holding:
            return
        self._cancel_detach_timer()
        self.detach_timer = threading.Timer(self.detach_sec, self._auto_detach, args=(self.move_count,))
        self.detach_timer.daemon = True      # 프로그램이 끝날 때 이 타이머를 기다리지 않음
        self.detach_timer.start()

    def _cancel_detach_timer(self):
        if self.detach_timer is not None:
            self.detach_timer.cancel()
            self.detach_timer = None

    def _auto_detach(self, count):
        """타이머 스레드에서 불립니다. 각도(self.angle)는 그대로 두고 신호만 끊습니다."""
        with self.lock:
            # 타이머를 맞춘 뒤 새 명령이 있었으면 끊지 않음 (그 명령의 타이머가 따로 있음)
            if count == self.move_count and not self.closed and self.attached and not self.holding:
                self.servo.detach()
                self.attached = False
