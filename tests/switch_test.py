# 실제 스위치(버튼)를 눈으로 확인하는 스크립트
# 실행: python3 tests/switch_test.py
# 10초 동안 버튼을 눌러 보세요. 누를 때마다 화면에 출력됩니다. (멈추려면 Ctrl+C)

import os
import sys
from time import sleep

# tests 폴더 안에서 실행해도 상위 폴더(프로젝트 폴더)의 sensor를 가져올 수 있게 함
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sensor import Switch, sensor_config

count = 0


def on_press():
    # 눌린 순간 gpiozero가 별도 스레드에서 부릅니다.
    global count
    count += 1
    print(f"  [인터럽트] 버튼 눌림 {count}번째")


switch = Switch(sensor_config.SWITCH_PIN, on_press=on_press)

try:
    print("1) 10초 동안 버튼을 눌러 보세요. 누를 때마다 '[인터럽트]'가 나와야 합니다.")
    for _ in range(20):
        sleep(0.5)
        # 메인 루프에서 '눌린 적이 있는지'도 확인할 수 있습니다.
        if switch.was_pressed():
            print("  [확인] 마지막 확인 이후 눌린 적이 있습니다.")

    print("2) 끝. 총 " + str(count) + "번 눌렀습니다.")
    print("  ", switch.status())

except KeyboardInterrupt:
    print("\n중단했습니다.")

finally:
    switch.close()
    print("스위치를 반납했습니다.")
