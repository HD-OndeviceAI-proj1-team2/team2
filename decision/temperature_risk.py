# 경보 단계 판단
from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Dict, List, Optional, Tuple

Point = Tuple[float, float]    # (x, y) - 공통 좌표계 픽셀

# ======================================================================
# 데이터 정의
# ======================================================================
class Level(IntEnum):
    NORMAL = 0
    WARN = 1
    DANGER = 2


def _dist(p: Point, q: Point) -> float:
    return math.hypot(p[0] - q[0], p[1] - q[1])


@dataclass(frozen=True)
class RoiCandidate:
    """열화상에서 찾은 ROI 후보 (공통 좌표계로 변환된 중심점)"""
    roi_id: str
    center: Point
    max_temp: float


@dataclass(frozen=True)
class Detection:
    """YOLO/AI 카메라 감지 결과 (작업자, 불, 연기).
    center: 박스의 바닥 중심점
    """
    center: Point
    conf: float
    label: str = ""


@dataclass(frozen=True)
class FrameInput:
    """앞 단계에서 받아오는 한 프레임의 정보"""
    candidates: List[RoiCandidate]
    avg_temp: float
    workers: List[Detection]
    fires: List[Detection]          # 불 + 연기 객체


@dataclass(frozen=True)
class RiskZone:
    """RiskClassifier 결과: ROI 후보 하나의 위험단계"""
    candidate: RoiCandidate
    level: Level
    fire_matched: bool


@dataclass(frozen=True)
class ConfirmedZone:
    """ZoneManager 결과: 확정된 위험 구역 (원)"""
    roi_id: str
    center: Point
    radius: float
    level: Level
    max_temp: float
    fire_matched: bool


@dataclass(frozen=True)
class ZoneOccupancy:
    """WorkerDetector 결과: 구역별 작업자"""
    zone: ConfirmedZone
    workers_inside: List[Detection]


@dataclass
class RiskConfig:
    # ---- 온도 ----
    t_warn: float = 60.0               # 예시값
    t_danger: float = 80.0             # 예시값

    # ---- ROI 크기 (bbox가 없으므로 설정으로 지정) ----
    roi_radius_px: Dict[str, float] = field(default_factory=dict)
    #   충전면별 반지름. 예) {"bay1": 80.0, "bay2": 80.0}
    
    default_roi_radius_px: float = 50.0   # roi_radius_px에 없는 ROI에 쓰는 값

    # ---- 불 매칭 ----
    fire_tolerance_px: float = 30.0    # ROI 반지름 + 오차범위 -> 안에 불 중심이 있으면 매칭

    # ---- 위험 구역 ----
    margin_px: Dict[Level, float] = field(
        default_factory=lambda: {Level.WARN: 20.0, Level.DANGER: 60.0}
    )                                  # 단계별 위험 구역 여유 반경 (오차값)

    # ---- 작업자 ----
    worker_tolerance_px: float = 0.0   # 구역 반지름에 더할 여유값 (오차값)

    # 뜨거운 충전면 없이 불·연기만 감지됐을 때 단계
    # NORMAL = 오탐지로 보고 경보를 내지 않는다 (unmatched_fires에는 기록 남음)
    fire_only_level: Level = Level.NORMAL

    def roi_radius(self, roi_id: str) -> float:
        return self.roi_radius_px.get(roi_id, self.default_roi_radius_px)


# ======================================================================
# 1단계: 위험 단계 판단
# ======================================================================
class RiskClassifier:
    """ROI 후보 온도 + 불 객체 좌표로 1차 위험 단계를 판단"""

    def __init__(self, cfg: RiskConfig) -> None:
        self.cfg = cfg

    def classify_temp(self, temp: float) -> Level:
        if temp >= self.cfg.t_danger:
            return Level.DANGER
        if temp >= self.cfg.t_warn:
            return Level.WARN
        return Level.NORMAL

    def _match_fire(self, cand: RoiCandidate, fire: Detection) -> bool:
        """불 중심이 ROI 반지름 + 오차 안에 있으면 매칭"""
        limit = self.cfg.roi_radius(cand.roi_id) + self.cfg.fire_tolerance_px
        return _dist(fire.center, cand.center) <= limit

    def classify(
        self, candidates: List[RoiCandidate], fires: List[Detection]
    ) -> Tuple[Level, List[RiskZone], List[Detection]]:
        """
        return (1차 위험 단계, ROI별 판단 결과, 어떤 ROI와도 안 맞는 불 객체)
        """
        zones: List[RiskZone] = []
        matched_fire_ids = set()

        for cand in candidates:
            level = self.classify_temp(cand.max_temp)
            fire_matched = False
            if level >= Level.WARN:
                for i, f in enumerate(fires):
                    if self._match_fire(cand, f):
                        fire_matched = True
                        matched_fire_ids.add(i)
                if fire_matched:
                    level = Level.DANGER          # 고온 + 불 = 대피
            zones.append(RiskZone(cand, level, fire_matched))

        unmatched = [f for i, f in enumerate(fires) if i not in matched_fire_ids]

        overall = max((z.level for z in zones), default=Level.NORMAL)
        if unmatched:
            overall = max(overall, self.cfg.fire_only_level)
        return overall, zones, unmatched


# ======================================================================
# 2단계: ROI 구역 확정
# ======================================================================
class ZoneManager:
    """WARN 이상 ROI를 원 형태의 위험 구역(중심, 반지름)으로 확정"""

    def __init__(self, cfg: RiskConfig) -> None:
        self.cfg = cfg

    def confirm(self, risk_zones: List[RiskZone]) -> List[ConfirmedZone]:
        result: List[ConfirmedZone] = []
        for rz in risk_zones:
            if rz.level < Level.WARN:
                continue
            c = rz.candidate
            radius = self.cfg.roi_radius(c.roi_id) + self.cfg.margin_px.get(rz.level, 0.0)
            result.append(ConfirmedZone(
                roi_id=c.roi_id, center=c.center, radius=radius,
                level=rz.level, max_temp=c.max_temp, fire_matched=rz.fire_matched,
            ))
        return result


# ======================================================================
# 3단계: 위험 구역 내 작업자 확인
# ======================================================================
class WorkerDetector:
    """확정된 구역 안에 작업자가 있는지 확인"""

    def __init__(self, cfg: RiskConfig) -> None:
        self.cfg = cfg

    def check(self, zones: List[ConfirmedZone], workers: List[Detection]) -> List[ZoneOccupancy]:
        tol = self.cfg.worker_tolerance_px
        return [
            ZoneOccupancy(z, [w for w in workers if _dist(w.center, z.center) <= z.radius + tol])
            for z in zones
        ]


# ======================================================================
# 결과 + 조립
# ======================================================================
@dataclass
class FrameResult:
    level: Level
    frame: FrameInput
    occupancy: List[ZoneOccupancy]
    unmatched_fires: List[Detection]
    t_warn: float

    @property
    def max_temp(self) -> Optional[float]:
        return max((c.max_temp for c in self.frame.candidates), default=None)

    """
    def to_payload(self) -> dict:
        # MQTT로 보낼 형태 - 배열 순서 대신 key&value 목록으로 묶음
        p: dict = {"level": self.level.name, "max_temp": self.max_temp}

        if self.max_temp is not None and self.max_temp >= self.t_warn:
            p["hot_rois"] = [
                {
                    "roi_id": o.zone.roi_id,
                    "x": round(o.zone.center[0], 1),
                    "y": round(o.zone.center[1], 1),
                    "radius": round(o.zone.radius, 1),
                    "temp": round(o.zone.max_temp, 1),
                    "level": o.zone.level.name,
                    "fire": o.zone.fire_matched,
                    "workers_inside": len(o.workers_inside),
                }
                for o in self.occupancy
            ]
        else:
            p["avg_temp"] = round(self.frame.avg_temp, 1)

        p["workers"] = {
            "count": len(self.frame.workers),
            "positions": [[round(v, 1) for v in w.center] for w in self.frame.workers],
        }
        p["workers_in_zone"] = sum(len(o.workers_inside) for o in self.occupancy)
        p["fires"] = [[round(v, 1) for v in f.center] for f in self.frame.fires]
        p["fire_without_heat"] = len(self.unmatched_fires) > 0
        return p
    """


class RiskPipeline:
    """세 클래스를 순서대로 부르고 값 return"""

    def __init__(self, cfg: Optional[RiskConfig] = None) -> None:
        self.cfg = cfg or RiskConfig()
        self.classifier = RiskClassifier(self.cfg)
        self.zones = ZoneManager(self.cfg)
        self.workers = WorkerDetector(self.cfg)

    def process(self, frame: FrameInput) -> FrameResult:
        level, risk_zones, unmatched = self.classifier.classify(frame.candidates, frame.fires)
        confirmed = self.zones.confirm(risk_zones)
        occupancy = self.workers.check(confirmed, frame.workers)
        return FrameResult(level, frame, occupancy, unmatched, self.cfg.t_warn)
