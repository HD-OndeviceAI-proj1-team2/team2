"""
전체 판단 엔진 (+ 가스 단계 판단)

  픽셀 → ROI 단계 → 겹치는 배터리 단계 → (가스와 비교) 전체 단계 → 하드웨어 명령·관제실 알림

리셋 버튼: 대피·CHECK → 정상, 경보는 그대로. 가스 대피 유지도 풀림.
"""

from __future__ import annotations

import math
from typing import Callable, List, Optional

from .battery import batteries_of, battery_levels
from .config import Config, Level
from .models import Decision, FrameInput, HardwareCommand, Point
from .roi_manager import RoiManager
from .thermal import ThermalMap

def worker_overlaps_roi(box, roi) -> bool:
    """작업자 Bounding Box와 ROI 원의 겹침 여부 판단."""

    x1, y1, x2, y2 = box
    cx, cy = roi.center

    # ROI 중심에서 가장 가까운 사각형 내부 좌표
    x = max(min(x1, x2), min(cx, max(x1, x2)))
    y = max(min(y1, y2), min(cy, max(y1, y2)))

    # 최단 거리가 ROI 반지름 이하이면 겹침
    return math.hypot(cx - x, cy - y) <= roi.radius


class SafetyEngine:
    def __init__(self, cfg: Config, to_rgb: Callable[[int, int], Point]) -> None:
        self.cfg = cfg
        self.tmap = ThermalMap(to_rgb)
        self.roi = RoiManager(cfg)
        self._gas_danger_latched = False
        self._in_temp_danger = False        # 팝업을 대피 진입 때 한 번만 띄우기 위함
        self._reset_hold_until: Optional[float] = None   # ← 추가: 리셋 후 정상 유지 끝나는 시각
        self._clear_fire_state()

    def _clear_fire_state(self) -> None:
        self._fire_seen = False             # 이번 대피 중 불을 본 적 있는지
        self._fire_last_points: tuple = ()  # 마지막으로 본 불 좌표
        self._fire_missing_since: Optional[float] = None
        self._fire_cleared = False

    def gas_level(self, gas: Optional[float]) -> Level:
        c = self.cfg

        if gas is None:
            lv = Level.NORMAL

        elif gas >= c.GAS_DANGER:
            lv = Level.DANGER

        else:
            lv = Level.NORMAL
        
        if lv == Level.DANGER:
            self._gas_danger_latched = True
        return Level.DANGER if self._gas_danger_latched else lv

    def step(self, frame: FrameInput, gas: Optional[float], now: float,
             reset_pressed: bool = False) -> Decision:
        events: List[dict] = []

        # ---- 리셋 ----
        if reset_pressed:
            self.roi.reset()
            self._gas_danger_latched = False
            self._in_temp_danger = False
            self._clear_fire_state()
            self._reset_hold_until = now + self.cfg.RESET_HOLD_SEC
            events.append({"type": "reset"})
            # output에 전달 필요

        # ---- 온도: 픽셀 → ROI ----
        self.tmap.load(frame.temps)
        valid_fires, new_checks = self.roi.update(self.tmap, frame.fires, now)
        rois = list(self.roi.rois.values())
        temp_level = self.roi.level()

        # ---- ROI → 배터리 ----
        batteries = battery_levels(frame.batteries, rois)
        for st in new_checks:
            events.append({"type": "check", "roi_id": st.roi_id,
                           "batteries": batteries_of(st, frame.batteries),
                           "temp": round(st.max_temp, 1), "reason": st.reason})

        # ---- 가스 ----
        gas_level = self.gas_level(gas)

        # ---- 전체 단계 ----
        level = max(temp_level, gas_level)
        causes = tuple(name for name, lv in (("temp", temp_level), ("gas", gas_level))
                       if level >= Level.WARN and lv == level)

        # ---- 대피 ROI 안의 불 좌표 (소화재 분사 위치) ----
        danger_rois = [r for r in rois if r.level == Level.DANGER]
        fire_points = tuple(f.point for f in valid_fires
                            if any(math.hypot(f.point[0] - r.center[0], f.point[1] - r.center[1])
                                   <= r.radius for r in danger_rois))

        # ---- 온도 대피 진입 시 팝업 (불 없을 때) ----
        if temp_level == Level.DANGER:
            if not self._in_temp_danger and not fire_points:
                events.append({"type": "popup",
                               "batteries": [b for b, lv in batteries.items() if lv == Level.DANGER],
                               "message": "불 객체 없이 온도로 대피 단계 진입. 현장 확인 필요"})
            self._in_temp_danger = True
            fire_points = self._track_fire(fire_points, now, events)
        else:
            self._in_temp_danger = False
            self._clear_fire_state()

        # ---- 하드웨어 명령 ----
        if level == Level.DANGER and "temp" in causes:
            hw = HardwareCommand(level, causes,
                                 workers_present=frame.workers > 0,
                                 fire_present=bool(fire_points),
                                 fire_points=fire_points or None,
                                 fire_cleared=self._fire_cleared)
        # 주의 또는 경보 단계에서만 작업자 ROI 진입 판단
        elif level in (Level.CHECK, Level.WARN):
            # 주의 또는 경보 상태의 ROI만 추출
            active_rois = [
                r for r in rois
                if r.level in (Level.CHECK, Level.WARN)
            ]

            # 작업자와 ROI가 하나라도 겹치는지 확인
            overlap = any(
                worker_overlaps_roi(box, r)
                for box in frame.worker_boxes
                for r in active_rois
            )

            # 하드웨어에 작업자 ROI 진입 신호 전달
            hw = HardwareCommand(
                level,
                causes,
                worker_in_roi=overlap
            )
        else:
            hw = HardwareCommand(level, causes)

        # ROI·타이머 판단은 그대로 계속하고, 전체 단계와 하드웨어 명령만 정상으로 덮어씀
        if self._reset_hold_until is not None:
            if now < self._reset_hold_until:
                level, causes = Level.NORMAL, ()
                hw = HardwareCommand(level, causes)
                rois, batteries = [], {k: Level.NORMAL for k in batteries}   # ← 추가: 웹에 ROI 안 보냄, 배터리도 정상
                temp_level = gas_level = Level.NORMAL
            else:
                self._reset_hold_until = None

        return Decision(level, causes, temp_level, gas_level, rois, batteries, hw, events)

    def _track_fire(self, points: tuple, now: float, events: List[dict]) -> tuple:
        """
        대피 중 불 추적.
        - 불이 보이면: 그 좌표 사용
        - 있던 불이 안 보이면: FIRE_GONE_SEC 동안은 마지막 좌표 유지 (한두 프레임 놓침 방지)
        - FIRE_GONE_SEC 이상 안 보이면: 불 없어짐 (fire_cleared=True, 알림 1회)
        """
        if points:
            self._fire_seen, self._fire_last_points = True, points
            self._fire_missing_since, self._fire_cleared = None, False
            return points
        if not self._fire_seen or self._fire_cleared:
            return ()
        if self._fire_missing_since is None:
            self._fire_missing_since = now
        if now - self._fire_missing_since < self.cfg.FIRE_GONE_SEC:
            return self._fire_last_points
        self._fire_cleared = True
        events.append({"type": "fire_cleared", "last_points": list(self._fire_last_points)})
        return ()
