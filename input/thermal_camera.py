"""MLX90640 열화상 카메라 (I2C). 24행 x 32열 온도(℃) 배열을 읽는다.

좌표 기준: config.yaml thermal.flip_horizontal이 true면 좌우를 뒤집은 배열을 준다.
보정 파일(calibration/thermal_to_rgb.json)도 같은 기준으로 만들었으므로 반드시 같은 설정으로 읽어야 한다.

라즈베리파이 전용 라이브러리(board, busio, adafruit_mlx90640)는 open() 안에서 import한다.
그래서 노트북에서도 이 파일을 import할 수 있다.
"""
from typing import List

import numpy as np

from input.base import FrameSource

THERMAL_SIZE = (32, 24)    # MLX90640 해상도 (가로, 세로) — 센서 사양

# config.yaml thermal.refresh_hz → adafruit_mlx90640.RefreshRate 이름 (calibration/sources.py와 같은 표)
REFRESH_RATES = {0.5: "REFRESH_0_5_HZ", 1: "REFRESH_1_HZ", 2: "REFRESH_2_HZ",
                 4: "REFRESH_4_HZ", 8: "REFRESH_8_HZ", 16: "REFRESH_16_HZ"}


class ThermalCamera(FrameSource):
    def __init__(self, refresh_hz: float = 4, flip_horizontal: bool = False):
        super().__init__("thermal", THERMAL_SIZE, refresh_hz)
        if refresh_hz not in REFRESH_RATES:
            raise ValueError(f"refresh_hz는 {list(REFRESH_RATES)} 중 하나여야 합니다 (지금 {refresh_hz})")
        self.flip_horizontal = flip_horizontal
        self.mlx = None
        self._i2c = None
        self._buf = [0.0] * (THERMAL_SIZE[0] * THERMAL_SIZE[1])

    def open(self) -> None:
        """센서 연결. 라이브러리가 없거나 배선 문제면 예외가 난다 (부르는 쪽에서 고장으로 처리)"""
        if self.isOpened():
            return
        import board
        import busio
        import adafruit_mlx90640

        self._i2c = busio.I2C(board.SCL, board.SDA)
        mlx = adafruit_mlx90640.MLX90640(self._i2c)
        mlx.refresh_rate = getattr(adafruit_mlx90640.RefreshRate, REFRESH_RATES[self.fps])
        self.mlx = mlx
        print("[열화상] MLX90640 연결 완료")

    def read(self) -> List[List[float]]:
        """한 프레임 = temps[행 y][열 x] (℃), 24행 x 32열.

        새 프레임이 나올 때까지 기다린다 (refresh_hz). 가끔 ValueError가 나는데 다시 읽으면 된다.
        """
        if not self.isOpened():
            raise RuntimeError("열화상 카메라가 열려 있지 않습니다.")
        self.mlx.getFrame(self._buf)
        frame = np.asarray(self._buf, np.float32).reshape(THERMAL_SIZE[1], THERMAL_SIZE[0])
        if self.flip_horizontal:
            frame = frame[:, ::-1]               # 왼쪽 ↔ 오른쪽 (파이카메라 화면과 같은 방향)
        return frame.tolist()                    # 판단 코드(software/thermal.py)는 파이썬 리스트로 반복

    def close(self) -> None:
        self.mlx = None
        if self._i2c is not None:
            try:
                self._i2c.deinit()
            except Exception:
                pass
            self._i2c = None

    def isOpened(self) -> bool:
        return self.mlx is not None
