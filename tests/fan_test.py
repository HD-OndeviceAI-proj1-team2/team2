# 실제 환풍기를 확인하는 스크립트
# 실행: python3 tests/fan_test.py
# 중간에 멈추려면 Ctrl+C를 누르세요.

import os
import sys
from time import sleep

# tests 폴더 안에서 실행해도 상위 폴더(프로젝트 폴더)의 actuators를 가져올 수 있게 함
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from actuators import Fan, actuators_config

fan = Fan(actuators_config.FAN_PIN)

try:
    # 바람이 거꾸로 불면 코드가 아니라 모터 선 두 가닥을 서로 바꾸세요.
    print("1) 환풍기 켜기 (3초)")
    fan.on()
    print("  ", fan.status())
    sleep(3)

    print("2) 환풍기 끄기")
    fan.off()
    print("  ", fan.status())
    sleep(2)

except KeyboardInterrupt:
    print("\n중단했습니다.")

finally:
    fan.close()
    print("환풍기를 끄고 반납했습니다.")
