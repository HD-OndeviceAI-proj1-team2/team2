"""단계 정의와 모든 기준값. 숫자를 바꿀 때는 이 파일만 고친다."""

from dataclasses import dataclass
from enum import IntEnum


class Level(IntEnum):
    NORMAL = 0
    CHECK = 1     # 관리자 확인 필요
    WARN = 2      # 경보
    DANGER = 3    # 대피


@dataclass(frozen=True)
class Config:
    # ---- 온도 (℃) ----
    T_WARN: float = 50.0
    T_DANGER: float = 70.0
    T_FIRE: float = 60.0          # 불 객체 위치 온도가 이보다 높으면 '불' → 대피, 낮으면 오감지
    WARN_OFFSET: float = 10.0     # 경보 추적: T_WARN - 이 값보다 낮아지면 CHECK, 10초 뒤에도 이상이면 대피
    WARN_TRACK_SEC: float = 10.0  # 경보 ROI 추적 시간 (시연용 10초)

    # ---- 가스 (센서 단위 그대로, 예시값) ----
    GAS_DANGER: float = 200.0

    WARN_HOLD_SEC: float = 1.0     # (현재 코드에서 안 씀) 경보 전 유지 시간. ROI는 T_WARN 한 번 초과로 바로 경보
    FIRE_HOLD_SEC: float = 1.0     # (현재 코드에서 안 씀) 불 확인 유지 시간. 유효한 불 한 번으로 바로 대피
    GAS_WARMUP_SEC: float = 180.0  # (현재 코드에서 안 씀) 실제 예열 시간은 config.yaml gas.warmup_sec

    # ---- ROI (RGB 좌표 px) ----
    ROI_RADIUS_PX: float = 60.0        # 뜨거운 픽셀 덩어리 기준 ROI 반지름
    FIRE_ROI_RADIUS_PX: float = 90.0   # 불 객체 기준 ROI 반지름
    FIRE_PROBE_PX: float = 45.0        # 불 좌표 주변 이 반경 안의 최고온도로 오감지 판단
    ROI_MATCH_PX: float = 60.0         # 이전 ROI 중심과 이 거리 안이면 같은 ROI (id·타이머 유지)
    MIN_BLOB_PIXELS: int = 2           # 이보다 작은 픽셀 덩어리는 잡음

    # ---- 불 없어짐 ----
    FIRE_GONE_SEC: float = 1.0         # 대피 중 불이 이 시간 이상 연속으로 안 보이면 '불 없어짐'
                                       # (0.5초 주기면 2프레임. 한 프레임 놓친 걸로 꺼지지 않게)

    @property
    def check_temp(self) -> float:
        """T_WARN - WARN_OFFSET"""
        return self.T_WARN - self.WARN_OFFSET
