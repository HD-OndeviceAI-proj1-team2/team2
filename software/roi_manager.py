"""
온도 기반 ROI 만들기 + ROI 단계 판단 + 경보 ROI 추적

매 프레임
  1. 불 객체 오감지 거르기 (불 위치 온도 <= T_FIRE 이면 무시)
  2. ROI 후보 만들기
       - 유효한 불: 불 좌표 + FIRE_ROI_RADIUS_PX
       - 불 없음: T_WARN 초과 이웃 픽셀 덩어리의 가장 뜨거운 점 + ROI_RADIUS_PX
       - 덩어리가 불 ROI와 겹치면 불 ROI 하나로 합침
  3. 이전 ROI와 위치가 가까우면 같은 ROI로 이어 붙임 (id·단계·타이머 유지)
  4. ROI 단계 판단 + 경보 추적
       - 유효한 불로 만든 ROI (불 + 온도 > T_FIRE)  → 대피
       - ROI 안 최고온도 > T_DANGER                 → 대피
       - 이전 단계가 경보                           → 경보 추적
           10초 전: 최고온도 < T_WARN - offset → CHECK
           10초 후: 최고온도 ≥ T_WARN - offset → 대피 / 그보다 낮으면 → CHECK
       - 최고온도 > T_WARN                          → 경보 (타이머 시작)
"""

from __future__ import annotations

import math
from typing import Dict, List, Optional, Set, Tuple

from .config import Config, Level
from .models import FireObject, Point, RoiState
from .thermal import ThermalMap


def _dist(p: Point, q: Point) -> float:
    return math.hypot(p[0] - q[0], p[1] - q[1])


class RoiManager:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.rois: Dict[str, RoiState] = {}
        self._next_id = 1

    # ------------------------------------------------------------------
    def update(self, tmap: ThermalMap, fires: List[FireObject], now: float
               ) -> Tuple[List[FireObject], List[RoiState]]:
        """return (유효한 불 목록, 이번 프레임에 새로 CHECK가 된 ROI 목록)"""
        c = self.cfg

        # 1. 불 오감지 거르기
        valid_fires = [f for f in fires if tmap.max_in_circle(f.point, c.FIRE_PROBE_PX) > c.T_FIRE]

        # 2. ROI 후보
        candidates: List[Tuple[Point, float, bool]] = [
            (f.point, c.FIRE_ROI_RADIUS_PX, True) for f in valid_fires]
        for point, _ in tmap.hot_blobs(c.T_WARN, c.MIN_BLOB_PIXELS):
            merged = any(_dist(point, fp) <= fr + c.ROI_RADIUS_PX
                         for fp, fr, is_fire in candidates if is_fire)
            if not merged:
                candidates.append((point, c.ROI_RADIUS_PX, False))

        # 3. 이전 ROI와 이어 붙이기 -> 이전에 잡혔던 ROI와 위치가 비슷하면 같은 ROI라고 판단
        seen: Set[str] = set()
        fire_now: Set[str] = set()                # 이번 프레임에 유효한 불로 만든 ROI
        for center, radius, is_fire in candidates:
            st = self._match(center, seen)

            # 불 ROI 생성 시 기존 열화상 ROI 추가 매칭
            if st is None and is_fire:
                overlapping = [
                    old for old in self.rois.values()
                    if old.roi_id not in seen
                    and not old.from_fire
                    and _dist(old.center, center) <= radius
                ]

                if overlapping:
                    st = min(
                        overlapping,
                        key=lambda old: _dist(old.center, center)
                    )
            
            if st is None:
                st = RoiState(f"R{self._next_id}", center, radius)
                self._next_id += 1
                self.rois[st.roi_id] = st
            st.center, st.radius, st.from_fire = center, radius, is_fire
            seen.add(st.roi_id)
            if is_fire:
                fire_now.add(st.roi_id)
                st.fire_seen_at = now             # ← 추가: 불을 마지막으로 본 시각

        # 4. 단계 판단 (이번에 안 보인 ROI도 자기 원 안의 현재 온도로 계속 판단)
        new_checks: List[RoiState] = []
        for st in list(self.rois.values()):
            st.max_temp = tmap.max_in_circle(st.center, st.radius)
            st.extinguished = (st.fire_seen_at is not None
                               and now - st.fire_seen_at > c.FIRE_GONE_SEC)
            if self._judge(st, now, st.roi_id in fire_now):
                new_checks.append(st)
            if st.level == Level.NORMAL and st.roi_id not in seen:
                del self.rois[st.roi_id]          # 정상이고 더 이상 안 보이면 정리

        return valid_fires, new_checks

    def level(self) -> Level:
        return max((st.level for st in self.rois.values()), default=Level.NORMAL)

    def reset(self) -> None:
        """리셋 버튼: 대피·CHECK ROI는 정상으로(삭제), 경보 ROI는 그대로."""
        self.rois = {k: v for k, v in self.rois.items() if v.level == Level.WARN}

    # ------------------------------------------------------------------
    def _judge(self, st: RoiState, now: float, fire: bool) -> bool:
        """ROI 단계 갱신. fire = 이번 프레임에 유효한 불(온도 > T_FIRE)로 만든 ROI. 새로 CHECK가 되면 True."""
        c, t = self.cfg, st.max_temp

        if fire:                                              # 불 + 온도 > T_FIRE → 대피
            if st.level != Level.DANGER:
                self._set(st, Level.DANGER, f"불 감지 + {t:.1f}℃ > {c.T_FIRE}℃")
            return False

        if t > c.T_DANGER:                                    # 온도 > T_DANGER → 대피
            if st.level != Level.DANGER:
                self._set(st, Level.DANGER, f"{t:.1f}℃ > {c.T_DANGER}℃")
            return False

        if st.level == Level.DANGER:                          # 대피는 리셋 전까지 유지
            return False

        if st.level == Level.WARN:                            # 이전 경보 → 추적
            elapsed = now - st.warn_since
            if elapsed < c.WARN_TRACK_SEC:
                if t < c.check_temp:
                    return self._set(st, Level.CHECK, f"{elapsed:.0f}초 만에 {t:.1f}℃로 하강")
                return False                                  # 계속 추적
            if t >= c.check_temp:                             # 10초 지나도 T_WARN - offset 이상 → 대피
                self._set(st, Level.DANGER,
                          f"{c.WARN_TRACK_SEC:.0f}초 후에도 {t:.1f}℃ ≥ {c.check_temp}℃")
                return False
            return self._set(st, Level.CHECK,                  # 10초 후 식음 → CHECK
                             f"{c.WARN_TRACK_SEC:.0f}초 후 {t:.1f}℃ < {c.check_temp}℃")

        if t > c.T_WARN:                                      # 새 경보 → 타이머 시작
            self._set(st, Level.WARN, f"{t:.1f}℃ > {c.T_WARN}℃")
            st.warn_since = now
            return False

        if st.level != Level.CHECK:                           # CHECK는 리셋 전까지 유지
            st.level = Level.NORMAL
        return False

    @staticmethod
    def _set(st: RoiState, level: Level, reason: str) -> bool:
        st.level, st.reason, st.warn_since = level, reason, None
        return level == Level.CHECK

    def _match(self, center: Point, used: Set[str]) -> Optional[RoiState]:
        best, best_d = None, self.cfg.ROI_MATCH_PX
        for st in self.rois.values():
            if st.roi_id in used:
                continue
            d = _dist(st.center, center)
            if d <= best_d:
                best, best_d = st, d
        return best
