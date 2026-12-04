# 실제 워터펌프 1개를 확인하는 스크립트
# 실행: python3 tests/water_pump_test.py
# 동작: 펌프를 1초 켰다가 끕니다.
# 중간에 멈추려면 Ctrl+C를 누르세요.
#
# !!! 주의: 펌프는 반드시 물에 잠긴 상태로 실행하세요. 물 없이 돌리면 금방 고장 납니다. !!!
# 연결: 라즈베리파이 GPIO(actuators_config.py의 PUMPS["pump1"]) -> ULN2003 드라이버의 IN1,
#       펌프는 드라이버 출력에, 전원은 외부 어댑터 5V. 어댑터 GND와 라즈베리파이 GND는 공통으로 연결합니다.

import os
import sys
from time import sleep

# tests 폴더 안에서 실행해도 상위 폴더(프로젝트 폴더)의 actuators를 가져올 수 있게 함
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from actuators import WaterPump, actuators_config

# 펌프를 켜 두는 시간(초)
PUMP_ON_SECONDS = 1.0

pump = WaterPump(
    actuators_config.PUMPS["pump1"],
    active_high=actuators_config.PUMP_ACTIVE_HIGH,
    name="pump1",
)

try:
    print("1) 워터펌프 켜기 ({}초)".format(PUMP_ON_SECONDS))
    pump.on()
    print("  ", pump.status())
    sleep(PUMP_ON_SECONDS)

    print("2) 워터펌프 끄기")
    pump.off()
    print("  ", pump.status())

except KeyboardInterrupt:
    print("\n중단했습니다.")

finally:
    # 오류가 나도 펌프는 반드시 끄고 핀을 반납합니다.
    pump.close()
    print("워터펌프를 끄고 반납했습니다.")
