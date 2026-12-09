# 안내 방송 스피커 (블루투스·유선 공통)
#
# 블루투스 연결은 운영체제(PipeWire)가 맡고, 이 파일은 "기본 소리 장치로 mp3 재생"만 합니다.
# 그래서 블루투스 스피커를 유선(3.5mm·USB) 스피커로 바꿔도 이 코드는 그대로 씁니다.
#
# 재생은 별도 프로그램(mpg123)을 따로 띄워서 하고, 이 클래스는 바로 돌아옵니다.
# → 방송이 나오는 동안에도 판단 루프(0.5초 주기)가 멈추지 않음
#
# 쓰는 방법 (output_controller.py에서)
#   speaker.announce("warn")      지금 방송을 끊고 바로 재생 + repeat_sec마다 반복 (경고·주의·대피)
#   speaker.request_once("spray") 지금 방송이 끝나면 1번 재생, 그다음 반복 방송으로 돌아감
#   speaker.started_at("spray")   그 1번 방송이 실제로 시작된 시각 (아직이면 None)
#   speaker.finished_at("spray")  그 방송이 끝까지 재생되고 끝난 시각 (아직·실패·끊김이면 None) — 분사 시각 기준
#   speaker.is_playing("spray")   지금 그 방송이 나오고 있는지
#   speaker.add_finish_listener(fn) 방송이 끝까지 재생되면 바로 fn(이름, 끝난 시각)을 부름 (0.5초 주기를 기다리지 않음)
#   speaker.stop()                모두 끄기 (정상·리셋)
#   speaker.status()              관제 화면용 상태
#
# 고장 처리 (ADR-0005): 재생 프로그램이 없거나 스피커가 끊겨도 예외로 멈추지 않고 error에 이유만 남김

import shutil
import subprocess
import threading
import time

from output.base import Device

POLL_SEC = 0.05          # 재생이 끝났는지 확인하는 주기 (초)
SINK_CHECK_SEC = 10.0    # 블루투스 스피커가 연결돼 있는지 확인하는 주기 (초)


class Speaker(Device):
    def __init__(self, files, player=None, repeat_sec=10.0, sink_keyword=None):
        """
        files       : {"check": 경로, "warn": 경로, "evac": 경로, "spray": 경로, "fault": 경로}
        player      : 재생 명령 목록. 마지막에 파일 경로가 붙음. 기본 ["mpg123", "-q"]
        repeat_sec  : 반복 방송 간격. 재생 '시작' 시각 기준 (None이면 반복 안 함)
        sink_keyword: 이 글자가 소리 장치 목록(pactl)에 없으면 '스피커 연결 안 됨'으로 표시. 예: "bluez"
        """
        super().__init__()
        self.files = dict(files)
        self.player = list(player or ["mpg123", "-q"])
        self.repeat_sec = repeat_sec
        self.sink_keyword = sink_keyword

        self._lock = threading.Lock()
        self._proc = None            # 지금 재생 중인 프로그램
        self._playing = None         # 지금 재생 중인 방송 이름
        self._queue = []             # 지금 방송이 끝나면 1번씩 재생할 목록
        self._repeat = None          # 반복할 방송 이름
        self._next_at = None         # 다음 반복 재생 시각 (time.monotonic)
        self._started = {}           # {방송 이름: 마지막으로 시작한 시각}
        self._finished = {}          # {방송 이름: 마지막으로 끝까지 재생되고 끝난 시각}
        self._listeners = []         # 방송이 끝까지 재생되면 부를 함수 fn(이름, 끝난 시각)
        self.error = None            # 스피커 연결·재생 고장 이유 (정상이면 None)
        self.player_error = None     # 재생 프로그램이 없을 때 (설치하기 전까지 계속 남음)

        if shutil.which(self.player[0]) is None:
            self.player_error = f"재생 프로그램 없음: {self.player[0]} (sudo apt install -y {self.player[0]})"
            print(f"    [스피커] {self.player_error}")

        self._stop_ev = threading.Event()
        self._thread = threading.Thread(target=self._run, name="speaker", daemon=True)
        self._thread.start()

    # ------------------------------------------------------------------
    # output_controller가 부르는 것
    # ------------------------------------------------------------------
    def announce(self, name):
        """지금 방송과 대기 목록을 모두 끊고 바로 재생. 그 뒤 repeat_sec마다 반복."""
        self.check_open()
        with self._lock:
            self._queue.clear()
            self._kill()
            self._repeat = name
            self._next_at = time.monotonic()      # 바로 재생 (스레드가 다음 확인 때 시작)

    def request_once(self, name):
        """지금 방송이 끝나면 1번 재생. 끝나면 반복 방송으로 돌아감 (바로 한 번 재생 후 repeat_sec마다)."""
        self.check_open()
        with self._lock:
            if name in self._queue or name == self._playing:   # 이미 대기 중이거나 재생 중이면 또 넣지 않음
                return                                         # (재생 중에 지우면 같은 안내가 두 번 나와 분사가 늦어짐)
            self._started.pop(name, None)          # started_at·finished_at(name)이 이번 요청 기준이 되도록
            self._finished.pop(name, None)
            self._queue.append(name)

    def set_repeat(self, name):
        """반복 방송의 '다음 차례'에 틀 방송만 바꿈.
        지금 나오는 방송은 끊지 않고, 10초 간격(시작 시각 기준)도 그대로 유지."""
        self.check_open()
        with self._lock:
            if self._repeat is not None:     # 정상(반복 없음)일 때는 무시
                self._repeat = name

    def started_at(self, name):
        """그 방송이 마지막으로 시작된 시각(time.monotonic). 아직 시작 안 했으면 None"""
        with self._lock:
            return self._started.get(name)

    def finished_at(self, name):
        """그 방송이 끝까지 재생되고 끝난 시각(time.monotonic). 아직이거나 실패·중간에 끊겼으면 None"""
        with self._lock:
            return self._finished.get(name)

    def is_playing(self, name):
        """지금 그 방송이 나오고 있는지 (재생 프로그램이 아직 안 끝났는지)"""
        with self._lock:
            return self._playing == name

    def add_finish_listener(self, fn):
        """방송이 끝까지 재생되면 fn(이름, 끝난 시각)을 부름. 재생 감시 스레드에서 불리므로 fn은 빨리 끝나야 함"""
        with self._lock:
            self._listeners.append(fn)

    def stop(self):
        with self._lock:
            self._queue.clear()
            self._repeat = None
            self._next_at = None
            self._kill()

    def off(self):          # Device 규칙: 끄기
        self.stop()

    def release(self):      # Device 규칙: 반납 (핀은 없고 스레드만 정리)
        self._stop_ev.set()
        self._thread.join(timeout=1.0)

    def status(self):
        with self._lock:
            return {"playing": self._playing, "repeat": self._repeat,
                    "error": self.player_error or self.error}

    # ------------------------------------------------------------------
    # 내부: 재생 관리 스레드
    # ------------------------------------------------------------------
    def _run(self):
        next_sink_check = 0.0
        while not self._stop_ev.wait(POLL_SEC):
            now = time.monotonic()
            if self.sink_keyword and now >= next_sink_check:
                next_sink_check = now + SINK_CHECK_SEC
                self._checkSink()
            with self._lock:
                if self._proc is not None:
                    continue                                    # 아직 재생 중 (끝나면 _waitEnd가 비움)
                if self._queue:                                 # 1번짜리 방송이 먼저
                    name = self._queue.pop(0)
                    self._play(name, now)
                    if self._repeat is not None:                # 끝나면 반복 방송을 바로 이어서
                        self._next_at = now
                elif self._repeat is not None and self._next_at is not None and now >= self._next_at:
                    self._play(self._repeat, now)
                    if self.repeat_sec:
                        self._next_at = now + self.repeat_sec   # 시작 시각 기준 (절대 간격)
                    else:
                        self._next_at = None

    def _play(self, name, now):
        """잠금을 잡은 상태에서 부름"""
        self._started[name] = now          # 재생 실패해도 '시작 시도 시각'은 남김 (분사가 영원히 막히지 않게)
        path = self.files.get(name)
        if not path:
            self.error = f"방송 파일 설정 없음: {name}"
            return
        try:
            # stdin을 터미널과 끊음 (예방): mpg123은 터미널을 감지하면 키보드 조작 모드(스페이스=일시정지, q=끝)를 켤 수 있음.
            # 방송은 터미널 입력을 쓸 일이 없으므로 처음부터 넘기지 않음
            self._proc = subprocess.Popen(self.player + [path], stdin=subprocess.DEVNULL,
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self._playing = name
            # 재생이 끝나는 순간을 바로 알기 위해 프로그램마다 기다리는 스레드를 하나 둠 (POLL_SEC 오차 없음)
            threading.Thread(target=self._waitEnd, args=(self._proc, name), name="speaker-wait", daemon=True).start()
            print(f"    [스피커] 방송: {name}")
        except Exception as e:
            self.error = f"재생 실패: {e}"
            print(f"    [스피커] {self.error}")

    def _waitEnd(self, proc, name):
        """재생 프로그램 하나가 끝날 때까지 기다렸다가 끝난 시각을 남김 (별도 스레드)
        끝까지 정상 재생(종료 코드 0)됐을 때만 '끝남'으로 기록하고 listener를 부름.
        _kill로 끊긴 방송이나 재생 오류(스피커 끊김 등)는 기록하지 않음 → 분사 쪽은 방송 실패로 보고 따로 처리"""
        code = proc.wait()
        t = time.monotonic()
        with self._lock:
            if proc is not self._proc:          # 이미 _kill로 끊김 (다른 방송으로 교체·정지)
                return
            self._proc, self._playing = None, None
            if code != 0:
                self.error = f"재생 실패: {name} (종료 코드 {code})"
                print(f"    [스피커] {self.error}")
                return
            self._finished[name] = t
            listeners = list(self._listeners)
        for fn in listeners:                    # 잠금 밖에서 부름 (fn이 스피커 함수를 불러도 멈추지 않게)
            try:
                fn(name, t)
            except Exception as e:
                print(f"    [스피커] 방송 끝 알림 처리 실패: {e}")

    def _kill(self):
        """잠금을 잡은 상태에서 부름. 지금 재생 중인 방송을 끊음"""
        if self._proc is not None and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                self._proc.kill()
        self._proc, self._playing = None, None

    def _checkSink(self):
        """블루투스 스피커가 소리 장치 목록에 있는지 확인. 없으면 error에 남김 (판단은 계속)"""
        try:
            out = subprocess.run(["pactl", "list", "short", "sinks"], capture_output=True,
                                 text=True, timeout=2).stdout
        except Exception as e:
            msg = f"소리 장치 확인 실패: {e}"
        else:
            msg = None if self.sink_keyword in out else "블루투스 스피커 연결 안 됨"
        if msg != self.error and (msg or self.error):
            print(f"    [스피커] {msg or '스피커 다시 연결됨'}")
        self.error = msg
