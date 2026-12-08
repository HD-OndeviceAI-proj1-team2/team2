# 실제 워터펌프 1개를 확인하는 스크립트
# 실행: python3 tests/water_pump_test.py   (프로젝트 폴더에서)
# 동작 (물이 나오는 시간은 모두 합쳐 약 6초)
#   1) 최대 세기로 1초 켰다가 끕니다.
#   2) PWM을 쓰면: 70% -> 50% 세기로 1초씩 돌립니다. (켜는 순간 KICK_SEC 동안은 최대 세기)
#   3) 분사표로 거리별 세기를 계산해 출력만 합니다. (펌프는 안 켬)
#   4) 안전장치: 켜 두고 off()를 안 불러도 MAX_ON_SEC 뒤에 저절로 꺼지는지 확인합니다.
# 중간에 멈추려면 Ctrl+C를 누르세요.
#
# !!! 주의: 펌프는 반드시 물에 잠긴 상태로 실행하세요. 물 없이 돌리면 금방 고장 납니다. !!!
#           물이 전기 부품(라즈베리파이, 드라이버, 어댑터)에 튀지 않게 노즐 방향을 확인하세요.
# 연결: 라즈베리파이 GPIO(actuators_config.py의 PUMPS["pump1"]) -> ULN2003 드라이버의 IN1,
#       펌프는 드라이버 출력에, 전원은 외부 어댑터 5V. 어댑터 GND와 라즈베리파이 GND는 공통으로 연결합니다.

import os
import sys
from time import sleep

# tests 폴더 안에서 실행해도 상위 폴더(프로젝트 폴더)의 output을 가져올 수 있게 함
PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_DIR)

from calibration.servo_aim import loadSprayTable
from output import WaterPump, actuators_config

# 펌프를 켜 두는 시간(초)
PUMP_ON_SECONDS = 1.0

# ---- 펌프 설정 (직접 확인한 값으로 바꾸세요. 확정되면 actuators_config.py로 옮겨 함께 씁니다) ----
PWM_FREQUENCY = None      # PWM 주파수(Hz). None = 켜기/끄기만 (릴레이 모듈). ULN2003·MOSFET이면 500 (output_controller.py의 PUMP_PWM_HZ와 같게)
SPRAY_TABLE = [[10.0, 0.5], [20.0, 0.7], [30.0, 1.0]]   # [펌프에서 거리(cm), 세기(0~1)] 실측 전 예시값
MAX_ON_SEC = 3.0          # 안전장치 확인용으로 짧게 둔 최대 분사 시간(초)

# 웹 보정 도구(python -m calibration.servo_aim_web)에서 시험 분사로 만든 실측 분사표가 있으면 그걸 씀
spray_table = loadSprayTable(os.path.join(PROJECT_DIR, actuators_config.AIM_CALIBRATION_FILE)) or SPRAY_TABLE

pump = WaterPump(
    actuators_config.PUMPS["pump1"],
    active_high=actuators_config.PUMP_ACTIVE_HIGH,
    name="pump1",
    pwm_frequency=PWM_FREQUENCY,
    spray_table=spray_table,
    max_on_sec=MAX_ON_SEC,
)

try:
    print("1) 워터펌프 최대 세기로 켜기 ({}초)".format(PUMP_ON_SECONDS))
    pump.on()
    print("  ", pump.status())
    sleep(PUMP_ON_SECONDS)
    pump.off()
    print("   끔:", pump.status())

    if pump.use_pwm:
        for power in (0.7, 0.5):
            print("2) 세기 {:.0f}%로 {}초 (소리와 물줄기 길이가 줄어드는지 확인)".format(power * 100, PUMP_ON_SECONDS))
            pump.on(power)
            print("  ", pump.status())
            sleep(PUMP_ON_SECONDS)
        pump.off()
        print("   끔:", pump.status())
    else:
        print("2) PWM_FREQUENCY가 None이라 세기 조절 확인은 건너뜁니다.")

    print("3) 분사표로 계산한 거리별 세기 (펌프는 안 켬)")
    for distance in (5, 10, 15, 25, 40):
        print("   {:>3} cm -> {:.0f}%".format(distance, pump.power_for(distance) * 100))

    print("4) 안전장치: 켜 두고 {}초 넘게 기다립니다. off()를 안 불러도 저절로 꺼져야 합니다.".format(MAX_ON_SEC))
    pump.on()
    sleep(MAX_ON_SEC + 0.5)
    print("   기다린 뒤:", pump.status(), "(on False, limit_reached True면 정상)")
    print("   다시 on() ->", pump.on(), "(False면 정상: off()를 부르기 전까지 다시 켜지지 않음)")
    pump.off()
    print("   off() 후:", pump.status())

except KeyboardInterrupt:
    print("\n중단했습니다.")

finally:
    # 오류가 나도 펌프는 반드시 끄고 핀을 반납합니다.
    pump.close()
    print("워터펌프를 끄고 반납했습니다.")
