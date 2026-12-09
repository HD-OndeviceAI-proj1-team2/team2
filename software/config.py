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
    WARN_OFFSET: float = 2.0      # 경보 추적 기준 온도 = T_WARN - 이 값 (50 - 2 = 48℃)
                                  #   WARN_TRACK_SEC 전에 48℃ 아래로 내려가면 CHECK, 그 뒤에도 48℃ 이상이면 대피
    WARN_TRACK_SEC: float = 90.0  # 경보 ROI 추적 시간 (시연용 1분 30초)

    # ---- 가스 (센서 단위 그대로, 예시값) ----
    GAS_DANGER: float = 200.0

    WARN_HOLD_SEC: float = 1.0
    FIRE_HOLD_SEC: float = 1.0
    GAS_WARMUP_SEC: float = 10.0       # (현재 코드에서 안 씀: main.py는 config.yaml gas.warmup_sec을 씀)

    # ---- ROI (RGB 좌표 px) ----
    ROI_RADIUS_PX: float = 60.0        # 뜨거운 픽셀 덩어리 기준 ROI 반지름
    FIRE_ROI_RADIUS_PX: float = 90.0   # 불 객체 기준 ROI 반지름
    FIRE_PROBE_PX: float = 45.0        # 불 좌표 주변 이 반경 안의 최고온도로 오감지 판단
    ROI_MATCH_PX: float = 60.0         # 이전 ROI 중심과 이 거리 안이면 같은 ROI (id·타이머 유지)
    MIN_BLOB_PIXELS: int = 2           # 이보다 작은 픽셀 덩어리는 잡음

     # ---- 리셋 ----
    RESET_HOLD_SEC: float = 5.0        # 리셋 버튼 후 이 시간 동안 전체 단계를 정상으로 보냄 (하드웨어 정지·초기화)

    # ---- 불 없어짐 ----
    FIRE_GONE_SEC: float = 1.0         # 대피 중 불이 이 시간 이상 연속으로 안 보이면 '불 없어짐'
                                       # (0.5초 주기면 2프레임. 한 프레임 놓친 걸로 꺼지지 않게)

    @property
    def check_temp(self) -> float:
        """T_WARN - WARN_OFFSET"""
        return self.T_WARN - self.WARN_OFFSET
