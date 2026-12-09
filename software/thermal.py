"""
열화상 픽셀 배열을 RGB 좌표로 다루는 도우미.
픽셀 RGB 좌표는 배열 크기가 바뀔 때만 한 번 계산해둔다.
"""

from __future__ import annotations

import math
from typing import Callable, List, Optional, Sequence, Tuple

from .models import Point


class ThermalMap:
    def __init__(self, to_rgb: Callable[[int, int], Point]) -> None:
        """to_rgb(열 번호 x, 행 번호 y) → RGB 좌표. 좌표 통일 함수(mpy)를 넣는다."""
        self.to_rgb = to_rgb
        self._shape: Optional[Tuple[int, int]] = None
        self._xy: List[Point] = []        # 픽셀별 RGB 좌표 (행 우선으로 펼침)
        self._t: List[float] = []         # 픽셀별 온도 (같은 순서)
        self.temps: Sequence[Sequence[float]] = ()

    def load(self, temps: Sequence[Sequence[float]]) -> None:
        shape = (len(temps), len(temps[0]))
        if shape != self._shape:
            self._shape = shape
            self._xy = [self.to_rgb(x, y) for y in range(shape[0]) for x in range(shape[1])]
        self.temps = temps
        self._t = [t for row in temps for t in row]

    def max_in_circle(self, center: Point, radius: float) -> float:
        """원 안 픽셀의 최고온도. 원 안에 픽셀이 없으면 가장 가까운 픽셀 온도."""
        cx, cy = center
        r2 = radius * radius
        best = None
        near_d, near_t = math.inf, 0.0
        
        for (px, py), t in zip(self._xy, self._t):
            d2 = (px - cx) ** 2 + (py - cy) ** 2
            if d2 <= r2 and (best is None or t > best):
                best = t
            if d2 < near_d:
                near_d, near_t = d2, t
        return near_t if best is None else best

    def hot_blobs(self, t_min: float, min_pixels: int) -> List[Tuple[Point, float]]:
        """t_min(ROI는 T_WARN을 넘김) 초과 픽셀 중 상하좌우로 붙은 것끼리 묶음.
        min_pixels(현재 2)칸 이상인 덩어리만 (가장 뜨거운 픽셀 RGB 좌표, 최고온도) 목록으로 돌려준다."""
        h, w = self._shape
        t = self._t
        seen = [False] * (h * w)
        result = []

        # DFS
        for start in range(h * w):
            if seen[start] or t[start] <= t_min:
                continue
            seen[start] = True
            stack, hottest, count = [start], start, 0

            while stack:
                i = stack.pop()
                count += 1

                if t[i] > t[hottest]:
                    hottest = i

                y, x = divmod(i, w)
                for ny, nx in ((y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1)):
                    if 0 <= ny < h and 0 <= nx < w:
                        j = ny * w + nx
                        if not seen[j] and t[j] > t_min:
                            seen[j] = True
                            stack.append(j)
            if count >= min_pixels:
                result.append((self._xy[hottest], t[hottest]))
        return result
