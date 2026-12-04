"""
불 났을 때만 테스트 - 더미 데이터 버전 (카메라 입력 없음)

판단 규칙
  1. 불 객체 온도 > T_FIRE  → 진짜 불 → 대피 (리셋 전까지 유지)
     (온도가 낮으면 오감지로 무시)
  2. 대피 중 불이 보이면 → 불 좌표 전달 (위치가 바뀌면 다시 전달)
  3. 불이 FIRE_GONE_SEC 이상 안 보이면 → '불 없어짐' 전달 (대피는 유지)
  4. 리셋 버튼 → 정상

하드웨어로는 값이 바뀔 때만 딕셔너리로 보낸다.

폴더 구조
  프로젝트/
    test_fire_only.py          ← 이 파일 (여기서 실행)
    actuators/
      __init__.py              (빈 파일)
      hardware_controller.py
      buzzer.py  fan.py  led.py  servo.py  water_pump.py

실행
  python3 test_fire_only.py          # 0.5초 주기로 계속 실행
  python3 test_fire_only.py --fast   # 기다리지 않고 10번만 실행
실행 중 r + Enter = 리셋 버튼, q + Enter = 종료
"""

import json
import sys
import threading
import time

from output.output_controller import HardwareController

from input.sensor_config import SWITCH_PIN
from input.switch import Switch

# ======================================================================
# 설정
# ======================================================================
TICK_SEC = 0.5
T_FIRE = 60.0            # 불 위치 온도가 이보다 높아야 진짜 불
FIRE_GONE_SEC = 1.0      # 이 시간 이상 불이 안 보이면 '불 없어짐'
RUN_SEC = None           # 이 시간(초)이 지나면 자동 종료. None이면 q / Ctrl+C로 종료

# ======================================================================
# 더미 데이터 (카메라 대신)
# ======================================================================
DUMMY = {
    "fires": [
        {"point": (312.0, 247.0), "temp": 158.0},   # 불 좌표 (RGB, 바닥 중앙), 그 위치 온도 (℃)
    ],
    "workers": 2,                                    # 사람 수
}

FAST = "--fast" in sys.argv
_start = time.monotonic()
_vt = 0.0


def now():
    return _vt if FAST else time.monotonic() - _start


def log(msg):
    print(f"[{now():6.1f}s] {msg}")


# ======================================================================
# 판단
# ======================================================================
class FireJudge:
    def __init__(self):
        self.reset()

    def reset(self):
        self.danger = False
        self.fire_seen = False
        self.last_points = []
        self.missing_since = None
        self.cleared = False

    def step(self, fires, workers, t):
        """
        fires: [{"point": (x, y), "temp": 온도}, ...]
        return (하드웨어로 보낼 딕셔너리, 로그용 이벤트 목록)
        """
        events = []

        # 1. 진짜 불만 남기기
        real = []
        for f in fires:
            if f["temp"] > T_FIRE:
                real.append(f["point"])
            else:
                events.append(f"오감지 무시: 불 {f['point']} {f['temp']:.1f}℃ ≤ {T_FIRE}℃")

        # 대피 격상
        if real and not self.danger:
            self.danger = True
            events.append("불 감지 → 대피 단계 격상")

        if not self.danger:
            return {"level": 0, "cause": None, "workers_present": None,
                    "fire_present": None, "fire_points": None,
                    "fire_cleared": None}, events

        # 2, 3. 대피 중 불 추적
        if real:
            self.fire_seen, self.last_points = True, real
            self.missing_since, self.cleared = None, False
            points = real
        elif self.fire_seen and not self.cleared:
            if self.missing_since is None:
                self.missing_since = t
            if t - self.missing_since < FIRE_GONE_SEC:
                points = self.last_points                     # 잠깐 놓친 건 유지
            else:
                self.cleared, points = True, []
                events.append(f"불 객체 사라짐 (마지막 위치 {self.last_points})")
        else:
            points = []

        return {"level": 3,
                "cause": "temp",
                "workers_present": workers > 0,
                "fire_present": bool(points),
                "fire_points": [list(p) for p in points] or None,
                "fire_cleared": self.cleared}, events


# ======================================================================
# 하드웨어로 보내기 (바뀔 때만)
# ======================================================================
hw = HardwareController()
_last_sent = None


def send_if_changed(cmd):
    global _last_sent
    if cmd != _last_sent:
        log(f"  → 하드웨어 전송: {json.dumps(cmd, ensure_ascii=False)}")   # 로그 출력용
        hw.handle_command(cmd)          # 하드웨어 지휘 파일로 딕셔너리 그대로 전달
        _last_sent = cmd


# ======================================================================
reset_ev, quit_ev = threading.Event(), threading.Event()


def keyboard():
    for line in sys.stdin:
        k = line.strip().lower()
        if k == "r":
            reset_ev.set()
        elif k == "q":
            quit_ev.set()
            return


def main():
    global _vt
    judge = FireJudge()
    reset_switch = Switch(SWITCH_PIN, on_press=reset_ev.set)   # 눌리면 리셋 신호
    if not FAST:
        threading.Thread(target=keyboard, daemon=True).start()
    log(f"시작 (더미 데이터{', 가상 시간' if FAST else ''})")

    next_tick = time.monotonic()
    ticks = 0
    try:
        while not quit_ev.is_set():
            t = now()
            if RUN_SEC is not None and t >= RUN_SEC:
                break
            if reset_ev.is_set():
                reset_ev.clear()
                judge.reset()
                hw.all_off()           # 추가
                log("  ⏻ 리셋 버튼 → 정상")

            fires, workers = DUMMY["fires"], DUMMY["workers"]
            cmd, events = judge.step(fires, workers, t)

            log(f"단계 {cmd['level']} | 불 {len(fires)} 사람 {workers} | "
                f"불 전달 {cmd['fire_present']} 사라짐 {cmd['fire_cleared']}")
            for e in events:
                log(f"  ★ {e}")
            send_if_changed(cmd)
            hw.update()                     # 하드웨어 한 단계 진행 (카운트다운, 분사 등)

            ticks += 1
            if FAST:
                if ticks >= 10:
                    break
                _vt += TICK_SEC
            else:
                next_tick += TICK_SEC
                time.sleep(max(0.0, next_tick - time.monotonic()))
    except KeyboardInterrupt:
        print()
    finally:
        reset_switch.close()        # 콜백을 먼저 떼어 낸다
        hw.all_off()                        # 종료할 때 펌프 등 모든 장치 끄기
    log("종료 (모든 장치 OFF)")


if __name__ == "__main__":
    main()
