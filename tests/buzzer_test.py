# 실제 부저 소리를 귀로 확인하는 스크립트
# 실행: python3 tests/buzzer_test.py
# 중간에 멈추려면 Ctrl+C를 누르세요.

import os
import sys
from time import sleep

# tests 폴더 안에서 실행해도 상위 폴더(프로젝트 폴더)의 actuators를 가져올 수 있게 함
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from actuators import Buzzer, actuators_config

buzzer = Buzzer(actuators_config.BUZZER_PIN, speeds=actuators_config.BUZZER_SPEEDS)

try:
    print("부저 느리게 (5초)")
    buzzer.beep("slow")
    print("  ", buzzer.status())
    sleep(5)

    print("부저 빠르게 (5초)")
    buzzer.beep("fast")
    print("  ", buzzer.status())
    sleep(5)

    print("부저 끄기")
    buzzer.off()
    print("  ", buzzer.status())
    sleep(2)

except KeyboardInterrupt:
    print("\n중단했습니다.")

finally:
    buzzer.close()
    print("부저를 끄고 반납했습니다.")
