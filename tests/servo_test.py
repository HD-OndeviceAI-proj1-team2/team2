# 실제 서보모터를 눈으로 확인하는 스크립트
# 실행: python3 tests/servo_test.py
# 동작: 가운데(0) -> -45 -> -90 -> 가운데(0) -> 45 -> 90 -> 가운데(0) 순서로 0.8초씩 움직입니다.
# 중간에 멈추려면 Ctrl+C를 누르세요.
# 서보 전원은 외부 어댑터 5V, GND는 라즈베리파이와 공통, 신호선만 GPIO에 연결합니다. (핀은 actuators_config.py의 SERVO_PIN)

import os
import sys
from time import sleep

# tests 폴더 안에서 실행해도 상위 폴더(프로젝트 폴더)의 actuators를 가져올 수 있게 함
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from actuators import actuators_config
from actuators.servo import Servo

# 각 각도에서 머무는 시간(초)
STEP_SECONDS = 0.8

servo = Servo(
    actuators_config.SERVO_PIN,
    min_pulse=actuators_config.SERVO_MIN_PULSE,
    max_pulse=actuators_config.SERVO_MAX_PULSE,
)

try:
    print("1) 서보 0° (가운데)")
    servo.move(0)
    print("  ", servo.status())
    sleep(STEP_SECONDS)

    print("2) 서보 -45°")
    servo.move(-45)
    print("  ", servo.status())
    sleep(STEP_SECONDS)

    print("3) 서보 -90°")
    servo.move(-90)
    print("  ", servo.status())
    sleep(STEP_SECONDS)

    print("4) 서보 0° (가운데)")
    servo.move(0)
    print("  ", servo.status())
    sleep(STEP_SECONDS)

    print("5) 서보 +45°")
    servo.move(45)
    print("  ", servo.status())
    sleep(STEP_SECONDS)

    print("6) 서보 +90°")
    servo.move(90)
    print("  ", servo.status())
    sleep(STEP_SECONDS)

    print("7) 서보 0° (가운데)")
    servo.move(0)
    print("  ", servo.status())
    sleep(STEP_SECONDS)

except KeyboardInterrupt:
    print("\n중단했습니다.")

finally:
    # close()가 신호를 끊고(detach) 핀을 반납합니다. 떨림과 발열을 막기 위해 항상 실행됨
    servo.close()
    print("서보 신호를 끊고 반납했습니다.")
