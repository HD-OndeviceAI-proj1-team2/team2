# 가스 센서(MQ-2) 연결 설정: 어느 I2C 버스의 어느 입력(IN) 채널에 연결했는지
# 연결을 바꿨을 때는 이 파일만 고치면 됩니다.

# PCF8591이 연결된 I2C 버스 번호
#   1: 기본 I2C (GPIO2 = SDA, GPIO3 = SCL)
#   3: 추가한 I2C3 (GPIO4 = SDA, GPIO5 = SCL)  ← config.txt에 dtoverlay=i2c3,pins_4_5 가 있어야 함
# 선을 어느 핀에 꽂았는지에 맞춰 바꾸세요. (확인: i2cdetect -y 버스번호 에서 48이 보이는 번호)
I2C_BUS = 3

# 가스 센서(MQ-2)를 연결한 PCF8591의 입력 채널 (IN0이면 0, IN1이면 1)
GAS_CHANNEL = 0

# 스위치(버튼) 핀 (BCM 번호). 한쪽은 이 핀, 다른 쪽은 GND에 연결
SWITCH_PIN = 16


# ============================================================
# [참고] 핀 설정하는 방법 (I2C3 = GPIO4, GPIO5 에 PCF8591을 연결할 때)
# ============================================================
#
# 1. 선 연결 (파이 전원을 끄고 작업)
#      PCF8591 SDA  ->  GPIO4  (물리 7번 핀)
#      PCF8591 SCL  ->  GPIO5  (물리 29번 핀)
#      PCF8591 VCC  ->  3.3V   (물리 1번 핀)   ※ 반드시 3.3V (5V 금지)
#      PCF8591 GND  ->  GND    (물리 6번 핀 등)
#      MQ-2 AO      ->  분압 저항을 거쳐 PCF8591 IN0   (GAS_CHANNEL = 0 일 때)
#    SDA와 SCL이 서로 바뀌지 않게 주의
#
# 2. I2C3 켜기 (처음 한 번만)
#      sudo vi /boot/firmware/config.txt        (예전 OS는 /boot/config.txt)
#      맨 아래에 한 줄 추가:   dtoverlay=i2c3,pins_4_5
#      저장하고 재부팅:         sudo reboot
#
# 3. 켜졌는지 확인
#      ls /dev/i2c*              /dev/i2c-3 이 보여야 함
#      pinctrl get 4-5           GPIO4, 5 가 a5 (대체 기능 5번 = I2C3) 로 나와야 함
#      i2cdetect -y 3            48 이 보여야 함 (PCF8591 주소). 필요하면: sudo apt install i2c-tools
#
# 4. 이 파일 설정
#      I2C_BUS = 3               위 i2cdetect 의 버스 번호와 같게
#      GAS_CHANNEL = 0           MQ-2 를 꽂은 입력(IN0 이면 0)
#
# 연결이 되는지 확인하는 스크립트: python3 tests/gas_test.py (프로젝트 폴더에서)