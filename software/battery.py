"""ROI(원)와 배터리(사각형) 겹침 계산 → 배터리 단계."""

from __future__ import annotations

import math
from typing import Dict, Iterable, List

from .config import Level
from .models import Battery, Point, RoiState


def _inside(p: Point, poly) -> bool:
    x, y = p
    inside = False
    n = len(poly)
    for i in range(n):
        (x1, y1), (x2, y2) = poly[i], poly[(i + 1) % n]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def _seg_dist(p: Point, a: Point, b: Point) -> float:
    (px, py), (ax, ay), (bx, by) = p, a, b
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    u = 0.0 if L2 == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L2))
    return math.hypot(px - (ax + u * dx), py - (ay + u * dy))


def overlaps(roi: RoiState, battery: Battery) -> bool:
    """원이 사각형과 조금이라도 겹치면 True."""
    poly = battery.corners
    if _inside(roi.center, poly):
        return True
    return any(_seg_dist(roi.center, poly[i], poly[(i + 1) % 4]) <= roi.radius for i in range(4))


def battery_levels(batteries: Iterable[Battery], rois: List[RoiState]) -> Dict[int, Level]:
    """배터리마다 겹치는 ROI 중 가장 높은 단계."""
    active = [r for r in rois if r.level > Level.NORMAL]
    return {b.battery_id: max((r.level for r in active if overlaps(r, b)), default=Level.NORMAL)
            for b in batteries}


def batteries_of(roi: RoiState, batteries: Iterable[Battery]) -> List[int]:
    return [b.battery_id for b in batteries if overlaps(roi, b)]
