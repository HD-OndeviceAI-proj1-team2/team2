# 이 파일이 있으면 sensor 폴더를 하나의 묶음(패키지)으로 쓸 수 있습니다.
# 아래처럼 적어 두면 다른 파일에서 짧게 가져올 수 있어요.
#   from sensor import PCF8591
#
# 참고: sensor 폴더는 센서 라즈베리파이(B)에서 쓰는 코드입니다.
#       값을 읽기만 하고, 위험 여부는 판단하지 않습니다. (판단은 A 파이가 합니다.)
#
# 폴더 안의 파일
#   pcf8591.py        I2C로 PCF8591에서 값(0~255) 읽기
#   switch.py         스위치(버튼)가 눌리면 등록한 동작을 실행 (인터럽트 방식)
#   sensor_config.py  I2C 버스 번호, 입력 채널(IN0), 스위치 핀
#
# 읽은 값을 MQTT로 보내는 코드는 communication 폴더에 있습니다. (communication/gas_sender.py)
# 센서 값을 화면에 출력해서 확인하는 스크립트는 tests 폴더에 있습니다. (tests/gas_test.py)

from sensor.pcf8591 import PCF8591, value_to_voltage
from sensor.switch import Switch
