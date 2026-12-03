# 실제 LED(빨강·노랑·초록)를 눈으로 확인하는 스크립트 (색마다 켜기/끄기 → 색마다 깜빡이기)
# 실행: python3 tests/led_test.py
# 중간에 멈추려면 Ctrl+C를 누르세요.

import os
import sys
from time import sleep

# tests 폴더 안에서 실행해도 상위 폴더(프로젝트 폴더)의 actuators를 가져올 수 있게 함
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from actuators import Led, actuators_config

light = Led(
    actuators_config.RED_PIN,
    actuators_config.GREEN_PIN,
    actuators_config.YELLOW_PIN,
)

try:
    # 1. 초록 켜짐 → 꺼짐
    print("1. 초록 켜기")
    light.on("green")
    print("  ", light.status())
    sleep(2)
    light.off()
    print("   초록 끄기", light.status())
    sleep(1)

    # 2. 노랑 켜짐 → 꺼짐
    print("2. 노랑 켜기")
    light.on("yellow")
    print("  ", light.status())
    sleep(2)
    light.off()
    print("   노랑 끄기", light.status())
    sleep(1)

    # 3. 빨강 켜짐 → 꺼짐
    print("3. 빨강 켜기")
    light.on("red")
    print("  ", light.status())
    sleep(2)
    light.off()
    print("   빨강 끄기", light.status())
    sleep(1)

    # 4. 초록 깜빡이기 (4초)
    print("4. 초록 깜빡이기 (4초)")
    light.blink("green")
    print("  ", light.status())
    sleep(4)
    light.off()

    # 5. 노랑 깜빡이기 (4초)
    print("5. 노랑 깜빡이기 (4초)")
    light.blink("yellow")
    print("  ", light.status())
    sleep(4)
    light.off()

    # 6. 빨강 깜빡이기 (4초)
    print("6. 빨강 깜빡이기 (4초)")
    light.blink("red")
    print("  ", light.status())
    sleep(4)
    light.off()

except KeyboardInterrupt:
    print("\n중단했습니다.")

finally:
    light.close()
    print("LED를 끄고 반납했습니다.")
