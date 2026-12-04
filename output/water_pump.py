# 워터펌프 (ULN2003 드라이버로 켜고 끄기, 원하면 PWM으로 세기 조절)

# ============================================================
# [참고] gpiozero OutputDevice / PWMOutputDevice 사용법 정리
# 공식 문서: https://gpiozero.readthedocs.io/en/stable/api_output.html
# ============================================================
#
# 만드는 방법
#   OutputDevice(18, active_high=True, initial_value=False, pin_factory=None)          켜기/끄기만
#   PWMOutputDevice(18, active_high=True, initial_value=0, frequency=500, pin_factory=None)  세기 조절
#   - 첫 번째 값: 드라이버 입력(IN1)에 연결한 핀 번호 (필수)
#   - active_high: True면 핀이 HIGH일 때 켜짐 (기본값 True)
#                  False면 핀이 LOW일 때 켜짐 (LOW 트리거 모듈용)
#   - initial_value: 꺼진 상태로 시작
#   - frequency: PWM 주파수 (Hz). PWM은 아주 빠르게 켰다 껐다 해서 평균 세기를 조절하는 방식
#
# 이 파일에서 쓰는 것
#   pump.value = 0.7   세기 정하기 (0 = 꺼짐, 1 = 최대). OutputDevice는 0 또는 1만 됨
#   pump.close()       핀 반납
# ============================================================
#
# 세기 조절을 쓰는 이유 (분사 조준)
#   노즐은 위아래로 움직이지 않으므로, 물이 떨어지는 거리는 펌프 세기로 맞춥니다.
#   분사표 spray_table = [[거리(cm), 세기(0~1)], ...] 를 직접 재서 채우면,
#   power_for(거리)가 표 사이 값을 비례로 계산해 줍니다. (표 밖의 거리는 끝 값을 씀)
#
# 안전장치 (REQ-038)
#   - max_on_sec: on()을 부른 뒤 이 시간(초)이 지나면 off()를 안 불러도 자동으로 끕니다.
#                 자동으로 꺼진 뒤에는 off()를 한 번 부르기 전까지 on()을 해도 켜지지 않습니다.
#                 (메인 루프가 매번 on()을 불러도 제한 시간이 무시되지 않게 하려는 것)
#   - 처음 만들 때와 close() 할 때는 항상 꺼진 상태입니다.
#
# 사용 예
#   pump = WaterPump(18, pwm_frequency=500, spray_table=[[10, 0.5], [20, 0.7], [30, 1.0]])
#   pump.on(pump.power_for(25))     # 25cm 거리에 맞는 세기로 켜기
#   pump.off()
#
# 연결: 라즈베리파이 GPIO -> ULN2003 IN1, 펌프는 드라이버 출력(OUT1)과 외부 어댑터 5V 사이에 연결.
#       어댑터 GND와 라즈베리파이 GND는 공통으로 연결합니다. 펌프 전원을 라즈베리파이 5V 핀에서 받지 마세요.
#       ULN2003의 COM 핀을 펌프 전원(+5V)에 연결해야 모터를 끌 때 생기는 역전압을 내부 다이오드가 막아 줍니다.
# 주의: 펌프는 반드시 물에 잠긴 상태로 돌리세요. 물 없이 돌리면 금방 고장 납니다.
#       PWM 주파수에 따라 펌프에서 소리가 나거나 낮은 세기에서 안 돌 수 있습니다. (직접 들어 보고 조정)
# ============================================================

import threading

import numpy as np
from gpiozero import OutputDevice, PWMOutputDevice

from output.base import Device

# 한 번 켰을 때 최대로 돌 수 있는 시간 (초). 실제 값은 actuators_config.py에서 정해서 넘겨줍니다.
DEFAULT_MAX_ON_SEC = 8.0

# 켜는 순간 이 시간(초) 동안 최대 세기로 돌림 (낮은 세기에서는 모터가 처음에 안 도는 것 방지)
DEFAULT_KICK_SEC = 0.2


class WaterPump(Device):
    """워터펌프. on()으로 켜면 off()를 부르거나 max_on_sec가 지날 때까지 돌아갑니다.

    pwm_frequency를 주면 세기(0~1)를 조절할 수 있고, 안 주면 지금처럼 켜기/끄기만 합니다(항상 100%).
    """

    def __init__(self, pin, active_high=True, pin_factory=None, name="water_pump",
                 pwm_frequency=None, spray_table=None,
                 max_on_sec=DEFAULT_MAX_ON_SEC, kick_sec=DEFAULT_KICK_SEC):
        super().__init__()

        # 펌프를 여러 개 쓸 때 어느 펌프인지 구분하는 이름 (status()에 들어감)
        self.name = name

        # 세기 조절을 쓰는지. pwm_frequency가 없으면 켜기/끄기만
        self.use_pwm = pwm_frequency is not None

        # gpiozero 장치를 안에 넣어 두고 사용합니다. 둘 다 .value 로 세기(0~1)를 정합니다.
        # active_high=False로 만들면, 켜라는 명령에 핀이 LOW가 됩니다.
        if self.use_pwm:
            self.pump = PWMOutputDevice(
                pin, active_high=active_high, initial_value=0,
                frequency=pwm_frequency, pin_factory=pin_factory,
            )
        else:
            self.pump = OutputDevice(
                pin, active_high=active_high, initial_value=False, pin_factory=pin_factory
            )

        # 분사표: 거리(cm) 순으로 정렬해 둠. 없으면 power_for()는 항상 1.0
        self.spray_table = self._check_table(spray_table) if spray_table else None

        self.max_on_sec = max_on_sec
        self.kick_sec = kick_sec if self.use_pwm else 0.0

        # 지금 돌아가는 중인지, 지금 세기. 처음에는 꺼져 있으니까 False, 0
        self.is_on = False
        self.power = 0.0

        # 켜는 순간 최대 세기로 도는 중인지 (kick 중에는 세기를 바꿔도 kick이 끝난 뒤 적용)
        self.kicking = False

        # 제한 시간이 지나 자동으로 꺼졌는지. True면 off()를 부를 때까지 다시 켜지지 않음
        self.limit_reached = False

        # 타이머(자동 끄기, kick 끝내기)는 다른 스레드에서 실행되므로 lock으로 겹치지 않게 함
        self.lock = threading.Lock()
        self.timers = []
        self.run_count = 0       # 몇 번째로 켠 것인지. 이전에 켰을 때의 타이머가 늦게 실행돼도 무시하려고 씀

    def on(self, power=1.0):
        """펌프를 켭니다. power는 세기(0~1). 예: pump.on(), pump.on(0.7)

        이미 켜져 있으면 세기만 바꿉니다. (제한 시간은 처음 켠 때부터 계속 셈)
        켜기/끄기만 하는 펌프(pwm_frequency 없음)는 power와 상관없이 항상 100%입니다.
        켜졌으면 True, 제한 시간이 지나 자동으로 꺼진 뒤라 켜지 않았으면 False를 돌려줍니다.
        """
        self.check_open()

        # 숫자가 아니거나 0~1 밖이면 오류 (True/False도 숫자로 보지 않음)
        if isinstance(power, bool) or not isinstance(power, (int, float)):
            raise ValueError("세기는 숫자여야 합니다: " + str(power))
        if power < 0 or power > 1:
            raise ValueError("세기는 0~1 사이여야 합니다: " + str(power))
        if not self.use_pwm:
            power = 1.0

        with self.lock:
            if self.limit_reached:
                return False

            if self.is_on:
                # 이미 켜져 있으면 세기만 바꿈 (kick 중이면 kick이 끝날 때 새 세기로 바뀜)
                self.power = power
                if not self.kicking:
                    self.pump.value = power
                return True

            # 새로 켜기
            self.run_count += 1
            self.is_on = True
            self.power = power
            if self.kick_sec > 0 and power < 1.0:
                self.pump.value = 1.0                # 처음 잠깐 최대 세기로 모터를 돌려 줌
                self.kicking = True
                self._start_timer(self.kick_sec, self._end_kick)
            else:
                self.pump.value = power
            if self.max_on_sec is not None:
                self._start_timer(self.max_on_sec, self._stop_by_limit)
            return True

    def off(self):
        """펌프를 바로 끕니다. 제한 시간으로 자동으로 꺼진 상태도 풀어 줍니다(다시 on() 가능)."""
        self.check_open()
        with self.lock:
            self._cancel_timers()
            self.pump.value = 0
            self.is_on = False
            self.power = 0.0
            self.kicking = False
            self.limit_reached = False

    def power_for(self, distance):
        """분사표에서 거리(cm)에 맞는 세기(0~1)를 계산합니다. 분사표가 없으면 1.0"""
        if self.spray_table is None:
            return 1.0
        distances = [row[0] for row in self.spray_table]
        powers = [row[1] for row in self.spray_table]
        return float(np.interp(distance, distances, powers))

    def status(self):
        """이름, 켜져 있는지, 세기를 알려 줍니다.
        예: {"device": "water_pump", "name": "pump1", "on": True, "power": 0.7, "limit_reached": False}"""
        return {
            "device": "water_pump",
            "name": self.name,
            "on": self.is_on,
            "power": self.power,
            "limit_reached": self.limit_reached,
        }

    def release(self):
        """gpiozero 핀을 반납합니다. (close()가 대신 불러 줍니다)"""
        with self.lock:
            self._cancel_timers()
        self.pump.close()

    # ── 내부용 ─────────────────────────────
    @staticmethod
    def _check_table(table):
        """분사표를 확인하고 거리순으로 정렬합니다. 예: [[10, 0.5], [20, 0.7]]"""
        rows = []
        for row in table:
            distance, power = float(row[0]), float(row[1])
            if distance <= 0 or power < 0 or power > 1:
                raise ValueError("분사표 값은 거리 > 0, 세기 0~1 이어야 합니다: " + str(row))
            rows.append((distance, power))
        return sorted(rows)

    def _start_timer(self, seconds, func):
        """lock을 잡은 상태에서 부릅니다. seconds 뒤에 func(지금 켠 번호)를 실행합니다."""
        timer = threading.Timer(seconds, func, args=(self.run_count,))
        timer.daemon = True                  # 프로그램이 끝날 때 이 타이머를 기다리지 않음
        timer.start()
        self.timers.append(timer)

    def _cancel_timers(self):
        """lock을 잡은 상태에서 부릅니다."""
        for timer in self.timers:
            timer.cancel()
        self.timers = []

    def _end_kick(self, count):
        """타이머 스레드에서 불립니다. kick이 끝나면 원래 세기로 바꿉니다."""
        with self.lock:
            if count == self.run_count and self.is_on and not self.closed:
                self.kicking = False
                self.pump.value = self.power

    def _stop_by_limit(self, count):
        """타이머 스레드에서 불립니다. 제한 시간이 지나면 펌프를 끕니다."""
        with self.lock:
            if count == self.run_count and self.is_on and not self.closed:
                self._cancel_timers()
                self.pump.value = 0
                self.is_on = False
                self.power = 0.0
                self.kicking = False
                self.limit_reached = True
                print("[펌프] {}: 최대 분사 시간 {}초가 지나 자동으로 껐습니다.".format(self.name, self.max_on_sec))
