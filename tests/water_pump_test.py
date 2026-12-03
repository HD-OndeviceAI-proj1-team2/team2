# 실제 워터펌프 2개를 확인하는 스크립트
# 실행: python3 tests/water_pump_test.py
# 중간에 멈추려면 Ctrl+C를 누르세요.
# 펌프는 물 없이 오래 돌리면 고장 날 수 있으므로 짧게(2초)만 켭니다.

import os
import sys
from time import sleep

# tests 폴더 안에서 실행해도 상위 폴더(프로젝트 폴더)의 actuators를 가져올 수 있게 함
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from actuators import WaterPump, actuators_config

pump1 = WaterPump(
    actuators_config.PUMPS["pump1"],
    active_high=actuators_config.PUMP_ACTIVE_HIGH,
    name="pump1",
)
pump2 = WaterPump(
    actuators_config.PUMPS["pump2"],
    active_high=actuators_config.PUMP_ACTIVE_HIGH,
    name="pump2",
)

try:
    print("1) 워터펌프 1 켜기 (2초)")
    pump1.on()
    print("  ", pump1.status(), pump2.status())
    sleep(2)

    print("2) 워터펌프 1 끄기")
    pump1.off()
    print("  ", pump1.status(), pump2.status())
    sleep(2)

    print("3) 워터펌프 2 켜기 (2초)")
    pump2.on()
    print("  ", pump1.status(), pump2.status())
    sleep(2)

    print("4) 워터펌프 2 끄기")
    pump2.off()
    print("  ", pump1.status(), pump2.status())
    sleep(2)

    # 두 펌프를 함께 켜서 어댑터가 버티는지 확인합니다.
    print("5) 워터펌프 1, 2 함께 켜기 (2초)")
    pump1.on()
    pump2.on()
    print("  ", pump1.status(), pump2.status())
    sleep(2)

    print("6) 워터펌프 1, 2 함께 끄기")
    pump1.off()
    pump2.off()
    print("  ", pump1.status(), pump2.status())
    sleep(2)

except KeyboardInterrupt:
    print("\n중단했습니다.")

finally:
    pump1.close()
    pump2.close()
    print("워터펌프를 끄고 반납했습니다.")
