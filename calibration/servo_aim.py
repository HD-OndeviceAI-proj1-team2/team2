"""분사 조준 보정: 일반 카메라 픽셀 → 바닥 좌표(cm) → 서보 각도.

웹 보정 도구(calibration/servo_aim_web.py)가 이 파일의 형식으로 calibration/servo_aim.json을 만들고,
output/output_controller.py는 loadAimCalculator()로 그 파일을 읽어 output.servo.AimCalculator를 만든다.

바닥 좌표계 (output/servo.py와 같음)
  원점 = 바닥에 놓은 A4 용지의 왼쪽 위 모서리, +x = 왼쪽 위 → 오른쪽 위, +y = 왼쪽 위 → 왼쪽 아래, 단위 cm
각도 기준
  0° = +x 방향, 90° = +y 방향 (카메라 화면에서 보면 시계 방향으로 증가)
서보 각도 계산 (AimCalculator.solve와 같은 식)
  방향 = atan2(목표 y - 펌프 y, 목표 x - 펌프 x)
  서보 = (반전이면 -1, 아니면 +1) × 배율 × (방향 - 중앙 방향) + 트림     → servo_min~servo_max로 제한

점 짝 자동 계산
  서보를 여러 각도로 돌리고 노즐이 가리키는 바닥 점(또는 시험 분사한 물이 떨어진 점)을 클릭하면
  (서보 각도, 방향) 짝이 생긴다. 짝들에 직선 "서보 = a × 방향 + b"를 맞추면
  반전 = (a < 0), 배율 = |a|, 중앙 방향 = -b / a (트림 0)

분사표 (거리 → 펌프 세기)
  노즐은 위아래로 움직이지 않으므로 물이 떨어지는 거리는 펌프 세기로 맞춘다 (output/water_pump.py).
  시험 분사한 세기와 물이 떨어진 점까지의 거리(펌프 기준)를 모아 [[거리 cm, 세기 0~1], ...] 표를 만든다.

카메라 위치 (cameraPose)
  바닥 보정 행렬과 카메라 화각으로 카메라 렌즈의 바닥 위치·높이를 계산한다. 따로 재지 않아도 된다.
  바닥에서 떠 있는 불꽃(불 박스 아래 끝)을 바로 아래 바닥 점으로 바꿀 때 쓴다 (output/servo.py AimCalculator.to_floor).
"""
import json
import math
import os
import time
from dataclasses import asdict, dataclass, field
from typing import List, Optional, Sequence, Tuple

import numpy as np

from calibration.thermal_to_rgb import computeHomography, transformPoints

SERVO_LIMIT = 90.0          # output/servo.py MIN_ANGLE/MAX_ANGLE (서보가 돌 수 있는 -90~90°)
MIN_FIT_PAIRS = 2           # 직선 맞추기에 필요한 최소 점 짝 수 (수학적 최소값. 확인용으로 3개 이상 권장)
MIN_FIT_SPREAD_DEG = 5.0    # 점 짝들의 방향이 이만큼(°)은 퍼져 있어야 배율을 믿을 수 있음
MIN_SPRAY_POINTS = 2        # 분사표를 만들 최소 분사 점 수 (거리가 서로 다른 것)
SPRAY_MERGE_CM = 1.0        # 거리가 이 안으로 같은 분사 점은 세기를 평균해서 한 줄로
CAMERA_HFOV_DEG = 66.3      # 일반 카메라(라즈베리파이 AI 카메라) 가로 화각 (°). 사양값 — 확인 필요. 카메라를 바꾸면 고칠 것
POSE_CHECK_TOL = 0.15       # 카메라 위치 계산을 믿을지 보는 허용 오차 (바닥 x·y축이 길이 1·직각에서 벗어난 정도)


def wrap180(angle: float) -> float:
    """각도를 -180 ~ 180도 사이로. 예: 190 → -170"""
    return (angle + 180.0) % 360.0 - 180.0


@dataclass
class FloorCalib:
    """카메라 픽셀 → 바닥 cm (A4 용지 네 모서리로 계산)"""
    corners_px: List[Tuple[float, float]]   # 왼쪽 위 → 오른쪽 위 → 오른쪽 아래 → 왼쪽 아래 (카메라 픽셀)
    width_cm: float                          # 왼쪽 위 → 오른쪽 위 길이
    height_cm: float                         # 왼쪽 위 → 왼쪽 아래 길이

    def homography(self) -> np.ndarray:
        paper = [(0, 0), (self.width_cm, 0), (self.width_cm, self.height_cm), (0, self.height_cm)]
        return computeHomography(self.corners_px, paper)


@dataclass
class AimParams:
    """AimCalculator에 넘기는 값 (output/servo.py AimCalculator 설명 참고)"""
    pump_x: float = 0.0           # 펌프(서보 회전축)의 바닥 좌표 (cm) — 줄자로 잰 값
    pump_y: float = 0.0
    center_heading: float = 0.0   # 서보 0°일 때 노즐이 가리키는 방향 (바닥 좌표계 각도)
    reverse: bool = False         # 서보가 반대로 돌면 True
    trim: float = 0.0             # 항상 같은 쪽으로 빗나가면 조정 (°)
    gain: float = 1.0             # 양옆으로 갈수록 덜/더 돌면 조정
    servo_min: float = -SERVO_LIMIT   # 노즐이 부딪히는 곳이 있으면 좁힘
    servo_max: float = SERVO_LIMIT


@dataclass
class AimPair:
    """서보를 angle°로 돌렸을 때 노즐이 가리킨(또는 물이 떨어진) 바닥 점 (카메라 픽셀)"""
    angle: float
    px: Tuple[float, float]
    source: str = "nozzle"        # nozzle: 노즐 방향을 보고 찍음 / water: 시험 분사한 물이 떨어진 곳


@dataclass
class SprayPoint:
    """세기 power로 시험 분사했을 때 물이 떨어진 바닥 점 (카메라 픽셀)"""
    angle: float                  # 그때 서보 각도
    power: float                  # 펌프 세기 0~1 (켜기/끄기만 하는 펌프면 1.0)
    px: Tuple[float, float]


# ---------------------------------------------------------------------
# 계산 (GPIO 없이 동작)
# ---------------------------------------------------------------------
def bearingTo(params: AimParams, floor_xy) -> float:
    """펌프에서 본 바닥 점의 방향 (도)"""
    return math.degrees(math.atan2(floor_xy[1] - params.pump_y, floor_xy[0] - params.pump_x))


def commandFor(params: AimParams, floor_xy) -> float:
    """바닥 점을 맞히는 서보 각도 (범위 제한 전). AimCalculator.solve의 command와 같은 식"""
    sign = -1.0 if params.reverse else 1.0
    return sign * params.gain * wrap180(bearingTo(params, floor_xy) - params.center_heading) + params.trim


def directionOf(params: AimParams, angle: float) -> float:
    """서보 각도 → 노즐이 가리키는 바닥 좌표계 방향 (commandFor의 반대 계산, 화면 표시용)"""
    sign = -1.0 if params.reverse else 1.0
    return wrap180(params.center_heading + sign * (angle - params.trim) / params.gain)


def cameraPose(homography, rgb_size, hfov_deg: float = CAMERA_HFOV_DEG) -> Optional[Tuple[float, float, float]]:
    """바닥 보정(픽셀 → 바닥 cm)으로 카메라 렌즈 위치를 계산: (바닥 x, 바닥 y, 바닥에서 높이) cm. 믿을 수 없으면 None

    핀홀 카메라: 초점거리(픽셀) = (가로 픽셀 / 2) / tan(가로 화각 / 2), 광축 = 화면 가운데
    바닥 → 픽셀 행렬 = K [r1 r2 t]  (r1·r2 = 카메라에서 본 바닥 x·y축 방향, t = 바닥 원점의 위치)
    r1·r2는 길이 1이고 서로 직각이어야 한다. 크게 벗어나면(화각이 다르거나 A4 모서리를 잘못 찍음) None
    """
    w, h = float(rgb_size[0]), float(rgb_size[1])
    f = (w / 2.0) / math.tan(math.radians(hfov_deg) / 2.0)
    k = np.array([[f, 0.0, w / 2.0], [0.0, f, h / 2.0], [0.0, 0.0, 1.0]])
    try:
        m = np.linalg.inv(k) @ np.linalg.inv(np.asarray(homography, np.float64))
        m = m / np.linalg.norm(m[:, 0])
        if m[2, 2] < 0:                  # 바닥 원점(A4 왼쪽 위)이 카메라 앞쪽에 오도록 부호를 맞춤
            m = -m
        r1, r2, t = m[:, 0], m[:, 1], m[:, 2]
        if abs(np.linalg.norm(r2) - 1.0) > POSE_CHECK_TOL or abs(float(r1 @ r2)) > POSE_CHECK_TOL:
            return None
        c = -np.linalg.solve(np.column_stack([r1, r2, np.cross(r1, r2)]), t)   # 렌즈 위치 (바닥 좌표)
    except np.linalg.LinAlgError:
        return None
    if not np.all(np.isfinite(c)):
        return None
    return float(c[0]), float(c[1]), float(abs(c[2]))


def fitAim(params: AimParams, angles: Sequence[float], floor_points) -> AimParams:
    """점 짝으로 중앙 방향·반전·배율을 계산한 새 AimParams (트림은 0, 나머지는 그대로).

    펌프 위치(params.pump_x, pump_y)는 미리 재서 넣어 두어야 한다. 계산할 수 없으면 ValueError.
    """
    if len(angles) < MIN_FIT_PAIRS:
        raise ValueError(f"점 짝이 {MIN_FIT_PAIRS}개 이상 필요합니다 (지금 {len(angles)}개)")
    bearings = np.array([bearingTo(params, p) for p in floor_points])
    # -180/180 경계를 넘는 경우를 위해, 평균 방향 기준으로 이어 붙임
    ref = math.degrees(math.atan2(np.sin(np.radians(bearings)).mean(), np.cos(np.radians(bearings)).mean()))
    u = np.array([ref + wrap180(b - ref) for b in bearings])
    if u.max() - u.min() < MIN_FIT_SPREAD_DEG:
        raise ValueError(f"점 짝들의 방향 차이가 {MIN_FIT_SPREAD_DEG:g}° 미만입니다. "
                         "서보를 더 크게 돌려 양쪽으로 넓게 찍으세요")
    a, b = np.polyfit(u, np.asarray(angles, np.float64), 1)
    if abs(a) < 1e-6:
        raise ValueError("서보 각도가 방향에 따라 바뀌지 않습니다. 펌프 위치를 확인하세요")
    out = AimParams(**asdict(params))
    out.reverse = bool(a < 0)
    out.gain = float(abs(a))
    out.center_heading = wrap180(float(-b / a))
    out.trim = 0.0
    return out


# ---------------------------------------------------------------------
# 보정 데이터 (JSON 파일 한 개)
# ---------------------------------------------------------------------
@dataclass
class ServoAimData:
    rgb_size: Tuple[int, int]
    floor: Optional[FloorCalib] = None
    params: AimParams = field(default_factory=AimParams)
    pairs: List[AimPair] = field(default_factory=list)
    spray_points: List[SprayPoint] = field(default_factory=list)
    created: Optional[float] = None

    def sprayDistances(self) -> List[Optional[float]]:
        """분사 점마다 펌프에서 물이 떨어진 곳까지 거리 (cm). 바닥 보정 전이면 None"""
        h = self.homography()
        if h is None or not self.spray_points:
            return [None] * len(self.spray_points)
        pts = transformPoints(h, [s.px for s in self.spray_points])
        p = self.params
        return [float(math.hypot(f[0] - p.pump_x, f[1] - p.pump_y)) if np.all(np.isfinite(f)) else None
                for f in pts]

    def sprayTable(self) -> Optional[List[List[float]]]:
        """[[거리 cm, 세기], ...] (거리순). 거리가 다른 분사 점이 MIN_SPRAY_POINTS개 미만이면 None"""
        rows = sorted((d, s.power) for d, s in zip(self.sprayDistances(), self.spray_points)
                      if d is not None and d > 0)
        merged: List[List[float]] = []
        for d, pw in rows:
            if merged and d - merged[-1][0] < SPRAY_MERGE_CM:
                n = merged[-1][2]
                merged[-1] = [(merged[-1][0] * n + d) / (n + 1), (merged[-1][1] * n + pw) / (n + 1), n + 1]
            else:
                merged.append([d, pw, 1])
        if len(merged) < MIN_SPRAY_POINTS:
            return None
        return [[round(d, 1), round(pw, 3)] for d, pw, _ in merged]

    def homography(self) -> Optional[np.ndarray]:
        """카메라 픽셀 → 바닥 cm. 바닥 보정 전이거나 계산할 수 없으면 None"""
        if self.floor is None:
            return None
        try:
            return self.floor.homography()
        except ValueError:
            return None

    def pairFloorPoints(self) -> Optional[np.ndarray]:
        h = self.homography()
        if h is None:
            return None
        return transformPoints(h, [p.px for p in self.pairs]) if self.pairs else np.zeros((0, 2))

    def pairErrors(self) -> List[Optional[float]]:
        """점 짝마다 '지금 값으로 계산한 서보 각도 - 실제로 돌렸던 각도' (도)"""
        pts = self.pairFloorPoints()
        if pts is None:
            return [None] * len(self.pairs)
        return [float(commandFor(self.params, f) - p.angle) if np.all(np.isfinite(f)) else None
                for p, f in zip(self.pairs, pts)]

    def toJson(self) -> dict:
        h = self.homography()
        return {
            "version": 1,
            "created": self.created,
            "rgb_size": list(self.rgb_size),
            "floor": None if self.floor is None else {
                "corners_px": [list(c) for c in self.floor.corners_px],
                "width_cm": self.floor.width_cm, "height_cm": self.floor.height_cm,
                "homography": None if h is None else h.tolist(),   # 카메라 픽셀 → 바닥 cm
            },
            "params": asdict(self.params),
            "pairs": [{"angle": p.angle, "px": list(p.px), "source": p.source} for p in self.pairs],
            "spray_points": [{"angle": s.angle, "power": s.power, "px": list(s.px)} for s in self.spray_points],
            "spray_table": self.sprayTable(),    # [[펌프에서 거리 cm, 세기 0~1], ...] 또는 null
        }

    @classmethod
    def fromJson(cls, d: dict) -> "ServoAimData":
        f = d.get("floor")
        return cls(
            rgb_size=tuple(d["rgb_size"]),
            floor=None if f is None else FloorCalib([tuple(c) for c in f["corners_px"]],
                                                     float(f["width_cm"]), float(f["height_cm"])),
            params=AimParams(**d.get("params", {})),
            pairs=[AimPair(float(p["angle"]), tuple(p["px"]), p.get("source", "nozzle")) for p in d.get("pairs", [])],
            spray_points=[SprayPoint(float(s["angle"]), float(s["power"]), tuple(s["px"]))
                          for s in d.get("spray_points", [])],
            created=d.get("created"),
        )


def saveServoAim(path: str, data: ServoAimData) -> None:
    """임시 파일에 쓴 뒤 바꿔치기 (저장 도중 꺼져도 반쯤 쓴 파일이 남지 않게)"""
    data.created = time.time()
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(data.toJson(), f, indent=2, ensure_ascii=False)
    os.replace(path + ".tmp", path)


def loadServoAim(path: str) -> Optional[ServoAimData]:
    """파일이 없으면 None. 내용이 깨졌으면 ValueError"""
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            return ServoAimData.fromJson(json.load(f))
    except (OSError, KeyError, TypeError, json.JSONDecodeError) as e:
        raise ValueError(f"조준 보정 파일을 읽을 수 없습니다: {path} ({e})") from e


def buildAimCalculator(data: ServoAimData):
    """보정 데이터 → output.servo.AimCalculator. 바닥 보정 전이거나 값이 잘못되면 ValueError"""
    from output.servo import AimCalculator   # gpiozero가 필요하므로 여기서 import
    h = data.homography()
    if h is None:
        raise ValueError("바닥 보정(A4 네 모서리)이 없습니다")
    p = data.params
    return AimCalculator(h, p.pump_x, p.pump_y, center_heading=p.center_heading, reverse=p.reverse,
                         trim=p.trim, gain=p.gain, servo_min=p.servo_min, servo_max=p.servo_max,
                         camera=cameraPose(h, data.rgb_size))


def loadSprayTable(path: str) -> Optional[List[List[float]]]:
    """본 프로그램용: 보정 파일의 실측 분사표 [[거리 cm, 세기], ...]. 없거나 아직 안 만들었으면 None"""
    try:
        data = loadServoAim(path)
    except ValueError as e:
        print(f"[조준 보정] {e}")
        return None
    return None if data is None else data.sprayTable()


def loadAimCalculator(path: str, rgb_size: Optional[Sequence[int]] = None):
    """본 프로그램용: 보정 파일 → AimCalculator. 없거나·깨졌거나·해상도가 다르면 이유를 출력하고 None"""
    try:
        data = loadServoAim(path)
        if data is None:
            print(f"[조준 보정] 파일이 없습니다: {path} (python -m calibration.servo_aim_web 로 보정)")
            return None
        if rgb_size is not None and tuple(data.rgb_size) != tuple(rgb_size):
            print(f"[조준 보정] {tuple(data.rgb_size)} 해상도로 만든 보정입니다. "
                  f"지금 해상도 {tuple(rgb_size)}로 다시 보정하세요")
            return None
        return buildAimCalculator(data)
    except ValueError as e:
        print(f"[조준 보정] {e}")
        return None
