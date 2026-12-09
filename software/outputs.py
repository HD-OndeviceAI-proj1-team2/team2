"""
판단 결과를 밖으로 내보내는 곳.
- HardwareLink : 하드웨어 명령을 바뀔 때만 보낸다
- ControlRoomBoard : 웹페이지가 읽어갈 현재 상태 + 알림 (스레드 안전)
"""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Callable, Optional

from .config import Level
from .models import Decision, HardwareCommand


class HardwareLink:
    def __init__(self, send: Callable[[HardwareCommand], None]) -> None:
        self._send = send
        self._last: Optional[HardwareCommand] = None

    def apply(self, cmd: HardwareCommand) -> bool:
        if cmd == self._last:
            return False
        self._send(cmd)
        self._last = cmd
        return True


class ControlRoomBoard:
    """판단 루프가 publish()로 쓰고, 웹 서버가 status() / events_since(seq)로 읽는다."""

    def __init__(self, max_events: int = 200) -> None:
        self._lock = threading.Lock()
        self._status: dict = {"level": "NORMAL"}
        self._events: deque = deque(maxlen=max_events)
        self._seq = 0

    def publish(self, d: Decision, gas: Optional[float]) -> None:
        status = {
            "level": d.level.name,
            "causes": list(d.causes),
            "temp_level": d.temp_level.name,
            "gas_level": d.gas_level.name,
            "gas": gas,
            "rois": [{"roi_id": r.roi_id, "center": r.center, "radius": r.radius,
                      "temp": round(r.max_temp, 1), "level": r.level.name,
                      "from_fire": r.from_fire, "reason": r.reason, "extinguished": r.extinguished} for r in d.rois if r.level >= Level.WARN],
            "batteries": {str(k): v.name for k, v in d.batteries.items()},
            "check_batteries": [k for k, v in d.batteries.items() if v == Level.CHECK],
            "updated": time.time(),
        }
        with self._lock:
            self._status = status
            for e in d.events:
                self._seq += 1
                self._events.append({"seq": self._seq, "time": time.time(), **e})

    def status(self) -> dict:
        with self._lock:
            return self._status

    def events_since(self, seq: int) -> list:
        with self._lock:
            return [e for e in self._events if e["seq"] > seq]
