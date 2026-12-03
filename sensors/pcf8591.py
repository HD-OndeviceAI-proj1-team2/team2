# PCF8591 A/D 변환 모듈 (아날로그 전압을 0~255 숫자로 바꿔 주는 부품)

# ============================================================
# [참고] PCF8591 + smbus 사용법 정리
# ============================================================
#
# PCF8591이란
#   - 라즈베리파이에는 아날로그 입력이 없어서, 센서의 전압을 읽으려면 이 부품이 필요함
#   - I2C 방식으로 연결: 어느 I2C 버스에 꽂느냐에 따라 핀이 다름 (버스 번호는 sensor_config.py의 I2C_BUS)
#       버스 1 (기본):  SDA = GPIO2 (3번 핀), SCL = GPIO3 (5번 핀)
#       버스 3 (추가):  SDA = GPIO4 (7번 핀), SCL = GPIO5 (29번 핀)   ← config.txt에 dtoverlay=i2c3,pins_4_5 필요
#   - 아날로그 입력 4개 (IN0 ~ IN3), 값은 0 ~ 255 (8비트)
#   - 기본 I2C 주소는 0x48 (i2cdetect -y 버스번호 에서 48로 보임. 예: i2cdetect -y 3)
#   - 값 255는 '전원 전압(Vcc)'과 같은 전압을 뜻함. 3.3V로 쓰면 255 = 3.3V
#
# smbus 사용법
#   bus = smbus.SMBus(1)               I2C 1번 버스 열기 (3번 버스를 쓰면 smbus.SMBus(3))
#   bus.write_byte(0x48, 0x40 | 채널)   어느 채널을 읽을지 알려 주기 (채널 0 ~ 3)
#                                       0x40은 PCF8591 예제들이 공통으로 쓰는 '제어 바이트' 기본값
#   bus.read_byte(0x48)                값 읽기 (0 ~ 255)
#   bus.close()                        버스 닫기
#
# 읽을 때 주의
#   - read_byte()로 처음 읽은 값은 '직전에 변환한 값'이라서 버리고,
#     두 번째로 읽은 값을 사용해야 정확함
#
# 설치 (센서 라즈베리파이에서)
#   sudo apt install python3-smbus i2c-tools
# ============================================================

# 채널은 0, 1, 2, 3만 있음
CHANNELS = (0, 1, 2, 3)

# 제어 바이트의 기본값. 여기에 채널 번호(0~3)를 더해서 보냄
# (채널 번호만 보내면 변환 결과가 안 오고 128(0x80)만 계속 읽히는 경우가 있었음)
CONTROL_BASE = 0x40


def value_to_voltage(value, vref=3.3):
    """0~255 값을 전압으로 바꿉니다. 예: value_to_voltage(255, 3.3) -> 3.3"""
    return value / 255 * vref


class PCF8591:
    """PCF8591 모듈. read(채널)로 0~255 값을 읽습니다."""

    def __init__(self, address=0x48, bus_number=1, bus=None):
        # bus: 테스트용 가짜 버스를 넣는 자리 (평소에는 비워 둠)
        if bus is None:
            # smbus: I2C 통신으로 부품과 데이터를 주소받을 떄 쓰는 파이썬 모듈 (라즈베리파이 같은 리눅스 보드에서 사용)
            # smbus는 라즈베리파이에만 있어서, 실제로 필요할 때만 가져옴
            # (이렇게 하면 smbus가 없는 컴퓨터에서도 테스트를 돌릴 수 있음)
            import smbus

            # I2C 버스 열기(라즈베리파이는 보통 1번)
            bus = smbus.SMBus(bus_number)

        self.bus = bus
        self.address = address
        self.closed = False

    def read(self, channel):
        """채널(0~3)의 값을 0~255로 읽습니다. 예: sensor.read(0)"""
        if self.closed:
            raise RuntimeError("이미 닫은(close) 모듈입니다. 새로 만들어서 쓰세요.")

        # 채널은 0~3만 허용
        if channel not in CHANNELS:
            raise ValueError("허용되지 않은 채널입니다: " + str(channel))

        # 어느 채널을 읽을지 알려 주기
        # .bus.write_byte(주소, 값) : 1바이트 보내기
        self.bus.write_byte(self.address, CONTROL_BASE | channel)

        # 첫 번째 값은 직전 변환 결과라서 버림
        # .bus.read_byte(주소) : 1바이트 읽기
        self.bus.read_byte(self.address)

        # 두 번째 값이 지금 채널의 값
        return self.bus.read_byte(self.address)

    def close(self):
        """I2C 버스를 닫습니다. 두 번 불러도 안전합니다."""
        if self.closed:
            return
        self.closed = True
        self.bus.close()


"""
사용 방법

from sensor.pcf8591 import PCF8591, value_to_voltage

adc = PCF8591(bus_number=3)   # 연결한 I2C 버스 번호 (기본값은 1)
v = adc.read(0)               # 0~255
print(v, value_to_voltage(v)) # 값과 전압
adc.close()

"""