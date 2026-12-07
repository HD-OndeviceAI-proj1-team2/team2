"""열화상 좌표 → 일반 카메라(파이카메라) 좌표 변환.

두 카메라는 같은 바닥을 서로 조금 다른 위치·각도에서 내려다본다. 바닥(평면) 위의 점은
3x3 행렬(호모그래피) 하나로 "열화상 칸 좌표 → 일반 카메라 픽셀 좌표"로 바꿀 수 있다.
행렬은 웹 보정 도구(calibration/thermal_rgb_web.py)에서 만들고 JSON 파일로 저장한다.
(DOC-03 #24 2번: 두 카메라 위치는 열화상 좌표를 일반 카메라 좌표로 바꾼 뒤 비교)

좌표 약속
  - 열화상: 칸 (x, y)의 "중심"이 정수 (x, y). x 0~31, y 0~23.
            config.yaml thermal.flip_horizontal이 true면 센서 배열을 좌우로 뒤집은 뒤의 좌표
            (파이카메라 화면과 같은 방향).
            열화상을 읽는 코드(input/thermal_camera.py 포함)는 모두 이 설정대로 뒤집어야 한다.
  - 일반 카메라: 픽셀 (x, y). 해상도는 config.yaml rgb.width / rgb.height.
    해상도가 바뀌면 픽셀 좌표가 달라지므로 다시 보정해야 한다.
  - 배터리 영역: 일반 카메라 픽셀 점 4개 (보정 웹 3번 탭에서 클릭, 이 파일의 battery_zones).
    온도는 "칸 중심이 영역 안에 들어가는 열화상 칸"들의 최고값으로 잰다 (cellsInZone).
  - 호모그래피는 평면 하나(바닥·배터리 윗면 높이)에서만 정확하다. 높이가 다른 물체
    (촛불 불꽃 등)는 오차가 생기므로, 겹침 판단 때 calibration.overlap_margin_px로 여유를 둔다.

본 프로그램에서 쓰는 예 (저장소 루트에서 실행)
    from calibration.thermal_to_rgb import ThermalToRgb
    conv = ThermalToRgb.load("calibration/thermal_to_rgb.json", rgb_size=(640, 480))
    if conv is None:
        ...  # 보정 파일이 없거나 해상도가 다름 → 불 박스 ↔ ROI 겹침 판단 불가 (고장으로 기록)
    rx, ry = conv.toRgb(10, 5)
    for zone in conv.battery_zones:                        # 배터리 영역 (일반 카메라 픽셀)
        t_max = conv.zoneMaxTemp(thermal_frame, zone.id)   # 영역 안 열화상 칸의 최고 ℃, 못 재면 None
"""
import json
import math
import os
import time
from dataclasses import asdict, dataclass, field
from typing import List, Optional, Sequence, Tuple

import numpy as np

THERMAL_SIZE = (32, 24)    # MLX90640 해상도 (가로, 세로) — 센서 사양
MIN_PAIRS = 4              # 호모그래피 계산에 필요한 최소 점 짝 수 (수학적 최소값)
ZONE_CORNERS = 4           # 배터리 영역 = 점 4개 (REQ-014)


# ---------------------------------------------------------------------
# 행렬 계산
# ---------------------------------------------------------------------
def transformPoints(matrix, points) -> np.ndarray:
    """점 여러 개를 3x3 행렬로 변환. points: [[x, y], ...] → (N, 2) 배열"""
    pts = np.asarray(points, np.float64).reshape(-1, 2)
    homo = np.hstack([pts, np.ones((len(pts), 1))]) @ np.asarray(matrix, np.float64).T
    w = homo[:, 2:3]
    with np.errstate(divide="ignore", invalid="ignore"):
        out = homo[:, :2] / w
    out[np.abs(w[:, 0]) < 1e-12] = np.nan      # 무한히 먼 점 (보정이 잘못된 경우)
    return out


def _normalizer(pts: np.ndarray) -> np.ndarray:
    """점들의 중심을 원점으로, 평균 거리를 √2로 맞추는 행렬 (계산 오차를 줄이는 표준 방법)"""
    center = pts.mean(axis=0)
    dist = np.linalg.norm(pts - center, axis=1).mean()
    if dist < 1e-9:
        raise ValueError("점들이 모두 같은 자리에 있습니다")
    s = math.sqrt(2) / dist
    return np.array([[s, 0, -s * center[0]], [0, s, -s * center[1]], [0, 0, 1]])


def computeHomography(src_points, dst_points) -> np.ndarray:
    """점 짝(4개 이상)으로 src → dst 3x3 행렬 계산 (정규화 DLT, 5개 이상이면 최소제곱).

    점들이 한 줄에 가깝게 놓여 있으면 행렬을 정할 수 없으므로 ValueError.
    """
    src = np.asarray(src_points, np.float64).reshape(-1, 2)
    dst = np.asarray(dst_points, np.float64).reshape(-1, 2)
    if len(src) != len(dst):
        raise ValueError("두 점 목록의 개수가 다릅니다")
    if len(src) < MIN_PAIRS:
        raise ValueError(f"점 짝이 {MIN_PAIRS}개 이상 필요합니다 (지금 {len(src)}개)")

    t_src, t_dst = _normalizer(src), _normalizer(dst)
    s = transformPoints(t_src, src)
    d = transformPoints(t_dst, dst)
    rows = []
    for (x, y), (u, v) in zip(s, d):
        rows.append([-x, -y, -1, 0, 0, 0, u * x, u * y, u])
        rows.append([0, 0, 0, -x, -y, -1, v * x, v * y, v])
    _, sv, vt = np.linalg.svd(np.array(rows))
    if sv[-2] < 1e-6 * sv[0]:
        raise ValueError("점들이 한 줄에 가까워 행렬을 정할 수 없습니다. 넓게 흩어 놓으세요")

    h = np.linalg.inv(t_dst) @ vt[-1].reshape(3, 3) @ t_src
    if abs(h[2, 2]) < 1e-12:
        raise ValueError("점 배치가 나빠 행렬을 정할 수 없습니다")
    return h / h[2, 2]


def defaultMatrix(rgb_size: Sequence[int]) -> np.ndarray:
    """보정 전 초기값: 두 카메라 시야가 같다고 보고 확대만 (가로 640/32, 세로 480/24 배)"""
    sx = rgb_size[0] / THERMAL_SIZE[0]
    sy = rgb_size[1] / THERMAL_SIZE[1]
    # 열화상 칸 중심 x → 그 칸이 덮는 카메라 픽셀 구간의 중심 (x + 0.5) * sx - 0.5
    return np.array([[sx, 0, 0.5 * sx - 0.5], [0, sy, 0.5 * sy - 0.5], [0, 0, 1]])


@dataclass
class Adjust:
    """웹에서 슬라이더로 하는 미세조정 (일반 카메라 화면 기준)"""
    dx: float = 0.0        # 오른쪽으로 이동 (픽셀)
    dy: float = 0.0        # 아래로 이동 (픽셀)
    scale: float = 1.0     # 확대 배율 (화면 중심 기준)
    rot_deg: float = 0.0   # 회전 (도, 화면 중심 기준, 시계 방향 +)

    def toMatrix(self, rgb_size: Sequence[int]) -> np.ndarray:
        cx, cy = rgb_size[0] / 2.0, rgb_size[1] / 2.0
        r = math.radians(self.rot_deg)
        c, s = math.cos(r) * self.scale, math.sin(r) * self.scale
        to_origin = np.array([[1, 0, -cx], [0, 1, -cy], [0, 0, 1]])
        rot_scale = np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])
        back = np.array([[1, 0, cx + self.dx], [0, 1, cy + self.dy], [0, 0, 1]])
        return back @ rot_scale @ to_origin


@dataclass
class PointPair:
    """같은 물체(히터)를 두 카메라에서 본 위치 한 쌍"""
    thermal: Tuple[float, float]   # 열화상 칸 좌표
    rgb: Tuple[float, float]       # 일반 카메라 픽셀 좌표


@dataclass
class BatteryZone:
    """배터리 자리 1개 = 일반 카메라 픽셀 점 4개 (왼쪽 위부터 화면 기준 시계 방향)"""
    id: int
    corners: List[Tuple[float, float]]


# ---------------------------------------------------------------------
# 배터리 영역 → 열화상 칸
# ---------------------------------------------------------------------
def sortCorners(points) -> List[Tuple[float, float]]:
    """점들을 왼쪽 위부터 시계 방향으로 정렬. 아무 순서로 클릭해도 꼬이지 않은 사각형이 되게"""
    pts = np.asarray(points, np.float64).reshape(-1, 2)
    c = pts.mean(axis=0)
    # 화면은 y가 아래로 커지므로 각도가 커지는 방향 = 시계 방향
    pts = pts[np.argsort(np.arctan2(pts[:, 1] - c[1], pts[:, 0] - c[0]))]
    pts = np.roll(pts, -int(np.argmin(pts.sum(axis=1))), axis=0)   # x + y가 가장 작은 점 = 왼쪽 위
    return [(round(float(x), 1), round(float(y), 1)) for x, y in pts]


def pointsInPolygon(points, polygon) -> np.ndarray:
    """점마다 다각형 안에 있는지 (True/False 배열). NaN 점은 False"""
    pts = np.asarray(points, np.float64).reshape(-1, 2)
    poly = np.asarray(polygon, np.float64).reshape(-1, 2)
    x, y = pts[:, 0], pts[:, 1]
    inside = np.zeros(len(pts), bool)
    for (x1, y1), (x2, y2) in zip(poly, np.roll(poly, -1, axis=0)):
        crosses = (y1 > y) != (y2 > y)          # 이 변이 점의 가로줄을 지나는지
        with np.errstate(divide="ignore", invalid="ignore"):
            x_cross = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
        inside ^= crosses & (x < x_cross)
    return inside


def cellsInZone(matrix, corners) -> np.ndarray:
    """배터리 영역(카메라 픽셀) 안에 칸 중심이 들어가는 열화상 칸 (x, y) 목록 — (N, 2) 정수 배열.

    영역이 작아 중심이 들어가는 칸이 없으면 영역 가운데에 가장 가까운 칸 1개.
    영역 가운데가 열화상 시야 밖이면 빈 배열 (그 배터리 온도는 잴 수 없음).
    """
    tw, th = THERMAL_SIZE
    xs, ys = np.meshgrid(np.arange(tw), np.arange(th))
    cells = np.column_stack([xs.ravel(), ys.ravel()])
    centers = transformPoints(matrix, cells)
    inside = pointsInPolygon(centers, corners)
    if inside.any():
        return cells[inside]
    middle = np.asarray(corners, np.float64).reshape(-1, 2).mean(axis=0)
    view = transformPoints(matrix, [[-0.5, -0.5], [tw - 0.5, -0.5], [tw - 0.5, th - 0.5], [-0.5, th - 0.5]])
    if not np.all(np.isfinite(view)) or not pointsInPolygon([middle], view)[0]:
        return np.zeros((0, 2), int)
    dist = np.linalg.norm(centers - middle, axis=1)
    dist[~np.all(np.isfinite(centers), axis=1)] = np.inf
    return cells[[int(np.argmin(dist))]]


def maxTempInCells(thermal, cells) -> Optional[float]:
    """열화상 프레임(24x32 ℃)에서 칸들의 최고 온도. 프레임이나 칸이 없으면 None"""
    if thermal is None or len(cells) == 0:
        return None
    return float(np.max(np.asarray(thermal)[cells[:, 1], cells[:, 0]]))


# ---------------------------------------------------------------------
# 보정 데이터 (JSON 파일 한 개)
# ---------------------------------------------------------------------
@dataclass
class CalibrationData:
    rgb_size: Tuple[int, int]
    pairs: List[PointPair] = field(default_factory=list)
    adjust: Adjust = field(default_factory=Adjust)
    created: Optional[float] = None          # 저장한 시각 (time.time())
    base_matrix: Optional[np.ndarray] = None  # 점 짝으로 계산한 행렬. 4쌍 미만·계산 실패면 None
    battery_zones: List[BatteryZone] = field(default_factory=list)   # 일반 카메라 픽셀 좌표

    def recompute(self) -> Optional[str]:
        """점 짝으로 base_matrix를 다시 계산. 문제가 있으면 그 설명을 돌려줌"""
        self.base_matrix = None
        if len(self.pairs) < MIN_PAIRS:
            return None
        try:
            self.base_matrix = computeHomography([p.thermal for p in self.pairs],
                                                 [p.rgb for p in self.pairs])
        except ValueError as e:
            return str(e)
        return None

    def matrix(self) -> np.ndarray:
        """최종 행렬 = 미세조정 @ (점 짝 행렬, 없으면 초기값)"""
        base = self.base_matrix if self.base_matrix is not None else defaultMatrix(self.rgb_size)
        return self.adjust.toMatrix(self.rgb_size) @ base

    def errors(self) -> List[float]:
        """점 짝마다 '변환한 열화상 점'과 '클릭한 카메라 점' 사이 거리 (픽셀)"""
        if not self.pairs:
            return []
        warped = transformPoints(self.matrix(), [p.thermal for p in self.pairs])
        return [float(np.linalg.norm(w - np.asarray(p.rgb))) for w, p in zip(warped, self.pairs)]

    def toJson(self) -> dict:
        return {
            "version": 1,
            "created": self.created,
            "thermal_size": list(THERMAL_SIZE),
            "rgb_size": list(self.rgb_size),
            "pairs": [{"thermal": list(p.thermal), "rgb": list(p.rgb)} for p in self.pairs],
            "adjust": asdict(self.adjust),
            "base_matrix": None if self.base_matrix is None else self.base_matrix.tolist(),
            "matrix": self.matrix().tolist(),   # 다른 코드는 이 값만 읽으면 됨
            "battery_zones": [{"id": z.id, "corners": [list(c) for c in z.corners]}
                              for z in self.battery_zones],
        }

    @classmethod
    def fromJson(cls, d: dict) -> "CalibrationData":
        data = cls(
            rgb_size=tuple(d["rgb_size"]),
            pairs=[PointPair(tuple(p["thermal"]), tuple(p["rgb"])) for p in d.get("pairs", [])],
            adjust=Adjust(**d.get("adjust", {})),
            created=d.get("created"),
            battery_zones=[BatteryZone(int(z["id"]), [tuple(c) for c in z["corners"]])
                           for z in d.get("battery_zones", [])],
        )
        data.recompute()
        if data.base_matrix is None and d.get("base_matrix") is not None:
            data.base_matrix = np.asarray(d["base_matrix"], np.float64)
        return data


def saveCalibration(path: str, data: CalibrationData) -> None:
    """임시 파일에 쓴 뒤 바꿔치기 (저장 도중 꺼져도 반쯤 쓴 파일이 남지 않게)"""
    data.created = time.time()
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(data.toJson(), f, indent=2, ensure_ascii=False)
    os.replace(path + ".tmp", path)


def loadCalibration(path: str) -> Optional[CalibrationData]:
    """파일이 없으면 None. 내용이 깨졌으면 ValueError"""
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            return CalibrationData.fromJson(json.load(f))
    except (OSError, KeyError, TypeError, json.JSONDecodeError) as e:
        raise ValueError(f"보정 파일을 읽을 수 없습니다: {path} ({e})") from e


# ---------------------------------------------------------------------
# 본 프로그램용
# ---------------------------------------------------------------------
class ThermalToRgb:
    """열화상 칸 좌표 → 일반 카메라 픽셀 좌표, 배터리 영역별 온도"""

    def __init__(self, matrix, battery_zones: Optional[List[BatteryZone]] = None):
        self.matrix = np.asarray(matrix, np.float64)
        self.battery_zones: List[BatteryZone] = list(battery_zones or [])
        # 영역마다 온도를 잴 열화상 칸은 행렬이 같으면 변하지 않으므로 처음 한 번만 계산
        self._cells = {z.id: cellsInZone(self.matrix, z.corners) for z in self.battery_zones}

    def toRgb(self, x: float, y: float) -> Tuple[float, float]:
        rx, ry = transformPoints(self.matrix, [[x, y]])[0]
        return float(rx), float(ry)

    def pointsToRgb(self, points) -> np.ndarray:
        return transformPoints(self.matrix, points)

    def zoneCells(self, zone_id: int) -> np.ndarray:
        """그 배터리 영역의 온도를 재는 열화상 칸 (x, y) 목록. 시야 밖이면 빈 배열"""
        return self._cells.get(zone_id, np.zeros((0, 2), int))

    def zoneMaxTemp(self, thermal, zone_id: int) -> Optional[float]:
        """열화상 프레임(24x32 ℃)에서 그 배터리 영역의 최고 온도. 못 재면 None"""
        return maxTempInCells(thermal, self.zoneCells(zone_id))

    @classmethod
    def load(cls, path: str, rgb_size: Optional[Sequence[int]] = None) -> Optional["ThermalToRgb"]:
        """보정 파일을 읽음. 없거나·깨졌거나·카메라 해상도가 다르면 이유를 출력하고 None"""
        try:
            data = loadCalibration(path)
        except ValueError as e:
            print(f"[보정] {e}")
            return None
        if data is None:
            print(f"[보정] 파일이 없습니다: {path} (python -m calibration.thermal_rgb_web 로 보정)")
            return None
        if rgb_size is not None and tuple(data.rgb_size) != tuple(rgb_size):
            print(f"[보정] {data.rgb_size} 해상도로 만든 보정입니다. 지금 해상도 {tuple(rgb_size)}로 다시 보정하세요")
            return None
        if not data.battery_zones:
            print("[보정] 배터리 영역이 없습니다 (보정 웹 3번 탭에서 지정)")
        return cls(data.matrix(), data.battery_zones)
