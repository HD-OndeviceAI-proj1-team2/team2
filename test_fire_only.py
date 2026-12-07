"""
불 났을 때만 테스트 - 더미 데이터 + 실제 하드웨어 + DB 저장 (카메라 입력 없음)

판단 규칙
  1. 불 객체 온도 > T_FIRE  → 진짜 불 → 대피 (리셋 전까지 유지)
     (온도가 낮으면 오감지로 무시)
  2. 대피 중 불이 보이면 → 불 좌표 전달 (위치가 바뀌면 다시 전달)
  3. 불이 FIRE_GONE_SEC 이상 안 보이면 → '불 없어짐' 전달 (대피는 유지)
  4. 리셋 버튼 → 정상

하드웨어(output/output_controller.py)로는 값이 바뀔 때만 딕셔너리로 보낸다.
DB(~/safety_db/database.py)에는 단계가 바뀔 때만 한 줄 저장한다.

위치: main.py와 같은 폴더(fire_safety_v2)에 두고 그 폴더에서 실행
  python3 test_fire_only.py

실행 중 키보드 (입력 후 Enter)
  f = 불 있음/없음 바꾸기      w = 작업자 있음/없음 바꾸기
  r = 리셋 버튼               q = 종료
"""

import json
import sys
import threading
import time
from pathlib import Path

from output.output_controller import HardwareController

# ======= 데이터베이스 관련 =======
sys.path.insert(0, str(Path.home() / "safety_db"))
from database import save_event

# ======================================================================
# 설정
# ======================================================================
TICK_SEC = 0.5
T_FIRE = 60.0            # 불 위치 온도가 이보다 높아야 진짜 불
FIRE_GONE_SEC = 1.0      # 이 시간 이상 불이 안 보이면 '불 없어짐'
RUN_SEC = None           # 이 시간(초)이 지나면 자동 종료. None이면 q / Ctrl+C로 종료
from input.sensor_config import SWITCH_PIN as RESET_BUTTON_PIN   # 리셋 버튼 GPIO16. None으로 바꾸면 키보드 r만 사용

STAGE_NAMES = {0: "NORMAL", 1: "CHECK", 2: "WARNING", 3: "DANGER"}

# ======================================================================
# 더미 데이터 (카메라 대신)
# ======================================================================
DUMMY = {
    "fires": [
        {"point": (312.0, 247.0), "temp": 158.0},   # 불 좌표 (RGB, 바닥 중앙), 그 위치 온도 (℃)
    ],
    "workers": 0,   # 사람 수. 1 이상이면 하드웨어 작업자 인터록 때문에 분사하지 않음
}

_start = time.monotonic()


def now():
    return time.monotonic() - _start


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
hw = HardwareController()        # 프로그램 시작할 때 한 번만 생성
_last_sent = None


def send_if_changed(cmd):
    global _last_sent
    if cmd != _last_sent:
        log(f"  → 하드웨어 전송: {json.dumps(cmd, ensure_ascii=False)}")
        hw.handle_command(cmd)   # 하드웨어 코드로 딕셔너리 그대로 전달
        _last_sent = cmd


# ======================================================================
# DB 저장 (단계가 바뀔 때만)
# ======================================================================
def record_stage_change(prev_level, new_level, fires, workers, response_time_ms=None):
    """단계가 바뀌었을 때 DB에 한 줄 저장. 저장에 실패해도 판단·하드웨어는 계속 돈다."""
    if new_level == 3:
        reasons = ["FIRE"]
    elif new_level == 0:
        reasons = ["RESET"]
    else:
        reasons = ["STAGE_CHANGED"]

    # 실제 불로 판단된 객체 중 가장 높은 온도
    fire_temp = max((f["temp"] for f in fires if f["temp"] > T_FIRE), default=None)

    try:
        event_id = save_event(
            timestamp=time.time(),
            prev_stage=STAGE_NAMES[prev_level],
            new_stage=STAGE_NAMES[new_level],
            reasons=reasons,
            fire_roi_temp=fire_temp,
            worker_count=workers,
            response_time_ms=None if response_time_ms is None else round(response_time_ms, 2),
            # 추가할 데이터들 있음
        )
        log(f"  [DB] 저장 성공! ID={event_id}")
    except Exception as e:
        log(f"  [DB] 저장 실패: {e}")


# ======================================================================
# 입력: 키보드 + 리셋 버튼
# ======================================================================
reset_ev, quit_ev = threading.Event(), threading.Event()
fire_on = threading.Event()
fire_on.set()                    # 처음에는 불 있음
workers_on = threading.Event()
if DUMMY["workers"] > 0:
    workers_on.set()


def keyboard():
    for line in sys.stdin:
        k = line.strip().lower()
        if k == "r":
            reset_ev.set()
        elif k == "f":
            fire_on.clear() if fire_on.is_set() else fire_on.set()
            log(f"  [키보드] 불 {'있음' if fire_on.is_set() else '없음'}")
        elif k == "w":
            workers_on.clear() if workers_on.is_set() else workers_on.set()
            log(f"  [키보드] 작업자 {'있음' if workers_on.is_set() else '없음'}")
        elif k == "q":
            quit_ev.set()
            return


def make_reset_button():
    """리셋 버튼 인터럽트: 눌리면 reset_ev 표시만 함. GPIO를 못 쓰면 키보드 r만 사용."""
    if RESET_BUTTON_PIN is None:
        return None
    try:
        from gpiozero import Button
        button = Button(RESET_BUTTON_PIN, pull_up=True, bounce_time=0.2)
        button.when_pressed = reset_ev.set
        return button
    except Exception as e:
        log(f"리셋 버튼을 쓸 수 없어 키보드 r만 사용합니다 ({e})")
        return None


# ======================================================================
def main():
    judge = FireJudge()
    button = make_reset_button()
    prev_level = 0
    threading.Thread(target=keyboard, daemon=True).start()
    log("시작 (더미 데이터 + 실제 하드웨어 + DB)  f=불  w=작업자  r=리셋  q=종료")

    next_tick = time.monotonic()
    try:
        while not quit_ev.is_set():
            t = now()
            if RUN_SEC is not None and t >= RUN_SEC:
                break
            fires = DUMMY["fires"] if fire_on.is_set() else []
            workers = max(DUMMY["workers"], 1) if workers_on.is_set() else 0

            if reset_ev.is_set():
                reset_ev.clear()
                judge.reset()
                log("  ⏻ 리셋 → 정상")
                # 리셋은 눌린 순간 바로 기록 (불이 남아 있으면 같은 주기에 다시 대피가 되어
                # 단계 변화가 안 보이기 때문)
                if prev_level != 0:
                    record_stage_change(prev_level, 0, [], workers)
                    prev_level = 0

            response_start = time.perf_counter()      # 반응 시간 측정 시작

            cmd, events = judge.step(fires, workers, t)
            log(f"단계 {cmd['level']} | 불 {len(fires)} 사람 {workers} | "
                f"불 전달 {cmd['fire_present']} 사라짐 {cmd['fire_cleared']} | 하드웨어 {hw.state}")
            for e in events:
                log(f"  ★ {e}")

            send_if_changed(cmd)         # 바뀌었으면 하드웨어로 전달
            hw.update()                  # 하드웨어 한 단계 진행 (카운트다운, 분사 등)

            response_time_ms = (time.perf_counter() - response_start) * 1000   # 측정 끝

            # DB 저장 (단계가 바뀔 때만)
            new_level = cmd["level"]
            if new_level != prev_level:
                record_stage_change(prev_level, new_level, fires, workers, response_time_ms)
                prev_level = new_level

            next_tick += TICK_SEC
            time.sleep(max(0.0, next_tick - time.monotonic()))
    except KeyboardInterrupt:
        print()
    finally:
        hw.close()                       # 펌프부터 모든 장치 끄고 핀 반납
        if button is not None:
            button.close()
        log("종료 (모든 장치 OFF)")


if __name__ == "__main__":
    main()