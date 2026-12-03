# 가스 센서 값과 전압을 눈으로 확인하는 스크립트 (센서 라즈베리파이에서 실행)
# 실행: python3 tests/gas_test.py   (프로젝트 폴더에서)
# 멈추려면 Ctrl+C를 누르세요.
#
# 공기 중일 때, 손소독제나 가스를 가까이 댔을 때 값이 어떻게 변하는지 봅니다.
# 위험인지 아닌지는 판단하지 않고 값만 보여 줍니다.
# I2C 버스 번호와 채널(IN0)은 sensor/sensor_config.py에서 바꿀 수 있습니다.

import os
import sys
from time import sleep

# tests 폴더 안에서 실행해도 상위 폴더(프로젝트 폴더)의 sensor를 가져올 수 있게 함
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sensor import PCF8591, value_to_voltage
from sensor import sensor_config as cfg

# 확인용 값 (화면에 보여 주는 용도라서 이 파일 안에 둠)
READ_INTERVAL = 0.5   # 몇 초마다 읽을지
VREF = 3.3            # PCF8591 전원 전압. 3.3V로 연결했으므로 3.3 (전압 표시용)

try:
    adc = PCF8591(bus_number=cfg.I2C_BUS)
except OSError as e:
    print("I2C 버스 " + str(cfg.I2C_BUS) + "을(를) 열 수 없습니다: " + str(e))
    print("sensor/sensor_config.py의 I2C_BUS가 맞는지 확인하세요. (ls /dev/i2c*)")
    raise SystemExit(1)

print("I2C 버스 " + str(cfg.I2C_BUS) + "의 채널 IN" + str(cfg.GAS_CHANNEL)
      + "을 " + str(READ_INTERVAL) + "초마다 읽습니다. (Ctrl+C로 멈춤)")

try:
    while True:
        try:
            value = adc.read(cfg.GAS_CHANNEL)
        except OSError:
            print("읽기 실패 | SDA/SCL 선과 전원 연결, I2C 버스 번호를 확인하세요.")
        else:
            voltage = value_to_voltage(value, VREF)
            bar = "#" * int(value // 8)  # 값이 클수록 막대가 길어짐
            print("값: {:3d}  전압: {:.2f}V  {}".format(value, voltage, bar))

        sleep(READ_INTERVAL)

except KeyboardInterrupt:
    # Ctrl+C를 누르면 여기로 옴
    print("\n중단했습니다.")

finally:
    # 어떻게 끝나든 항상 실행됨
    adc.close()
    print("I2C 버스를 닫았습니다.")
