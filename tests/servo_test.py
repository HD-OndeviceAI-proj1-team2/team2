# 실제 서보모터를 눈으로 확인하는 스크립트
# 실행: python3 tests/servo_test.py   (프로젝트 폴더에서)
# 동작
#   1부 (각도): 가운데(0) -> -45 -> -90 -> 가운데(0) -> 45 -> 90 -> 가운데(0) 순서로 0.8초씩 움직입니다.
#   2부 (조준): 프로젝트 폴더에 homography.npy가 있으면, 카메라 화면의 몇 점(픽셀)을 차례로 조준합니다.
#              노즐이 그 점의 실제 바닥 위치를 가리키는지 눈으로 확인하세요. (펌프는 켜지 않음)
#   3부 (떨림 방지): 움직임을 멈추고 DETACH_SEC가 지나면 신호가 끊기는지(attached False) 확인합니다.
# 중간에 멈추려면 Ctrl+C를 누르세요.
# 서보 전원은 외부 어댑터 5V, GND는 라즈베리파이와 공통, 신호선만 GPIO에 연결합니다. (핀은 actuators_config.py의 SERVO_PIN)

import os
import sys
from time import sleep

# tests 폴더 안에서 실행해도 상위 폴더(프로젝트 폴더)의 output을 가져올 수 있게 함
PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_DIR)

from output import actuators_config
from output.servo import AimCalculator, Servo

# 각 각도에서 머무는 시간(초)
STEP_SECONDS = 0.8

# ---- 조준 보정값 (직접 잰 값으로 바꾸세요. 확정되면 actuators_config.py로 옮겨 함께 씁니다) ----
HOMOGRAPHY_FILE = os.path.join(PROJECT_DIR, "homography.npy")  # 카메라 픽셀 -> 바닥 cm (보정 때 만든 파일)
PUMP_X = -20.0            # 펌프(서보 회전축)의 바닥 좌표 x (cm)
PUMP_Y = 20.0             # 펌프(서보 회전축)의 바닥 좌표 y (cm)
CENTER_HEADING = 0.0      # 서보가 0도일 때 노즐이 가리키는 방향 (도)
REVERSE = False           # 서보가 반대로 돌면 True
TRIM = 0.0                # 항상 같은 쪽으로 빗나가면 조정 (도)
GAIN = 1.0                # 양옆으로 갈수록 덜/더 돌면 조정
DETACH_SEC = 0.7          # 움직인 뒤 이 시간(초) 동안 명령이 없으면 신호를 끊어 떨림 방지

# 조준해 볼 카메라 화면의 점 (픽셀, 640x480 기준): 가운데, 왼쪽, 오른쪽, 아래 가운데
AIM_POINTS = [(320, 240), (160, 240), (480, 240), (320, 400)]

# 호모그래피 파일이 있을 때만 조준 계산기를 만듦 (없으면 1부, 3부만 확인)
aim = None
if os.path.exists(HOMOGRAPHY_FILE):
    aim = AimCalculator(
        HOMOGRAPHY_FILE, PUMP_X, PUMP_Y,
        center_heading=CENTER_HEADING, reverse=REVERSE, trim=TRIM, gain=GAIN,
    )

servo = Servo(
    actuators_config.SERVO_PIN,
    min_pulse=actuators_config.SERVO_MIN_PULSE,
    max_pulse=actuators_config.SERVO_MAX_PULSE,
    aim=aim,
    detach_sec=DETACH_SEC,
)

try:
    print("[1부] 각도 확인")
    for step, angle in enumerate([0, -45, -90, 0, 45, 90, 0], start=1):
        print("{}) 서보 {:+d}°".format(step, angle))
        servo.move(angle)
        print("  ", servo.status())
        sleep(STEP_SECONDS)

    print("[2부] 조준 확인")
    if aim is None:
        print("   homography.npy가 없어서 건너뜁니다: " + HOMOGRAPHY_FILE)
    else:
        for step, (px, py) in enumerate(AIM_POINTS, start=1):
            result = servo.aim_at(px, py)
            if result is None:
                print("{}) 픽셀 ({}, {}): 바닥 좌표로 바꿀 수 없는 점입니다.".format(step, px, py))
                continue
            fx, fy = result["floor"]
            note = "  ⚠ 서보 범위 밖 (끝까지만 돌림)" if result["out_of_range"] else ""
            print("{}) 픽셀 ({}, {}) -> 바닥 ({:.1f}, {:.1f}) cm, 거리 {:.1f} cm -> 서보 {:+.1f}°{}".format(
                step, px, py, fx, fy, result["distance"], result["angle"], note))
            sleep(STEP_SECONDS * 2)

    print("[3부] 떨림 방지 확인: {}초 기다린 뒤 신호가 끊겼는지 봅니다.".format(DETACH_SEC))
    servo.move(0)
    print("   움직인 직후:", servo.status())
    sleep(DETACH_SEC + 0.3)
    print("   기다린 뒤:  ", servo.status(), "(attached가 False면 정상)")

except KeyboardInterrupt:
    print("\n중단했습니다.")

finally:
    # close()가 신호를 끊고(detach) 핀을 반납합니다. 떨림과 발열을 막기 위해 항상 실행됨
    servo.close()
    print("서보 신호를 끊고 반납했습니다.")
