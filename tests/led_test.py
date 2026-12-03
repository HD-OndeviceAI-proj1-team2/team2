# 실제 LED(빨강·초록)를 눈으로 확인하는 스크립트
# 실행: python3 tests/led_test.py
# 중간에 멈추려면 Ctrl+C를 누르세요.

import os
import sys
from time import sleep

# tests 폴더 안에서 실행해도 상위 폴더(프로젝트 폴더)의 actuators를 가져올 수 있게 함
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from actuators import Led, actuators_config

light = Led(
    actuators_config.RED_PIN, actuators_config.GREEN_PIN
)

try:
    for color in ["green", "red", "green"]:
        print(f"LED {color} 켜기")
        light.on(color)
        print("  ", light.status())
        sleep(3)

except KeyboardInterrupt:
    print("\n중단했습니다.")

finally:
    light.close()
    print("LED를 끄고 반납했습니다.")
