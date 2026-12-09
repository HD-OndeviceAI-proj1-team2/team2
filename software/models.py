"""모듈 사이에 주고받는 데이터. 로직은 없다. 좌표는 모두 RGB 카메라 기준 px."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from .config import Level

Point = Tuple[float, float]


# ======================================================================
# 입력: 카메라 쪽에서 받는 한 프레임
# ======================================================================
@dataclass(frozen=True, slots=True)
class FireObject:
    point: Point              # 바운딩 박스 바닥 중앙 (RGB)
    conf: float


@dataclass(frozen=True, slots=True)
class Battery:
    battery_id: int
    corners: Tuple[Point, Point, Point, Point]   # 네 모서리 (RGB), 둘레 순서대로


@dataclass(frozen=True, slots=True)
class FrameInput:
    temps: Sequence[Sequence[float]]   # 열화상 전체 픽셀 온도 [행][열] (℃)
    fires: List[FireObject]            # 클래스가 fire인 것만
    workers: int                       # 클래스가 worker인 것의 개수
    batteries: List[Battery]
    # 작업자 Bounding Box 좌표 목록
    worker_boxes: List[Tuple[float, float, float, float]] = field(default_factory=list)


# ======================================================================
# 상태 / 결과
# ======================================================================
@dataclass(slots=True)
class RoiState:
    """ROI 하나. 프레임이 지나도 유지되며 단계와 타이머를 기억한다."""
    roi_id: str
    center: Point
    radius: float
    from_fire: bool = False
    max_temp: float = 0.0
    level: Level = Level.NORMAL
    warn_since: Optional[float] = None   # 경보 타이머 (None = 꺼짐)
    hot_since: Optional[float] = None
    fire_since: Optional[float] = None
    fire_seen_at: Optional[float] = None   # ← 추가: 이 ROI 안에서 불을 마지막으로 본 시각
    extinguished: bool = False             # ← 추가: 불이 있던 ROI인데 1초 넘게 불이 안 보임 (진화됨)
    reason: str = ""


@dataclass(frozen=True, slots=True)
class HardwareCommand:
    """하드웨어로 보내는 명령 - 내용 바뀔 때만 보냄"""
    level: Level
    causes: Tuple[str, ...]                     # ("temp",) ("gas",) ("temp", "gas") ()
    workers_present: Optional[bool] = None      # 온도 원인 대피일 때만
    fire_present: Optional[bool] = None         # 온도 원인 대피일 때만
    fire_points: Optional[Tuple[Point, ...]] = None   # 대피 ROI 안의 불 좌표, 없으면 None
    fire_cleared: Optional[bool] = None         # 온도 원인 대피일 때만 있던 불이 없어졌으면 True
    # 주의 및 경보 단계에서 작업자 ROI 진입 여부
    worker_in_roi: Optional[bool] = None

@dataclass(slots=True)
class Decision:
    level: Level
    causes: Tuple[str, ...]
    temp_level: Level
    gas_level: Level
    rois: List[RoiState]
    batteries: Dict[int, Level]
    hardware: HardwareCommand
    events: List[dict] = field(default_factory=list)   # 관제실 일회성 알림
