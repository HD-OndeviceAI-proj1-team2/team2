"""온도 행렬에서 판단할 후보 구역(HotZone)을 묶기 + 온도 변화율 계산"""
from typing import List, Optional

import numpy as np

from core.models import Frame, HotZone, Rect


class ThermalAnalyzer:
    def __init__(self, candidate_temp: float, candidate_rise: float, min_pixels: int = 2):
        self.candidate_temp = candidate_temp    # 이 온도 이상이면 후보
        self.candidate_rise = candidate_rise    # 이 변화율(°C/s) 이상이어도 후보
        self.min_pixels = min_pixels            # 너무 작은 점(노이즈)은 무시
        self.prev: Optional[Frame] = None

    def findHotZones(self, frame: Frame) -> List[HotZone]:
        """
        위험 후보 구역 찾는 함수
        """

    def calcSlope(self, frame: Frame) -> np.ndarray:
        """
        픽셀별 온도 변화율 계산
        """
