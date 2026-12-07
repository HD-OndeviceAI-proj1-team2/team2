"""MLX90640 열화상 카메라 (I2C). read()는 24x32 온도(℃) 배열을 돌려준다."""
from typing import Optional

import numpy as np

from input.base import FrameSource

WIDTH, HEIGHT = 32, 24
READ_RETRY = 3      # getFrame()은 가끔 ValueError가 나는데, 바로 다시 읽으면 됨

# config.yaml thermal.refresh_hz → adafruit_mlx90640.RefreshRate 이름
REFRESH_RATES = {0.5: "REFRESH_0_5_HZ", 1: "REFRESH_1_HZ", 2: "REFRESH_2_HZ",
                 4: "REFRESH_4_HZ", 8: "REFRESH_8_HZ", 16: "REFRESH_16_HZ"}


class ThermalCamera(FrameSource):
    def __init__(self, refresh_hz: float = 4):
        super().__init__("thermal", (WIDTH, HEIGHT), refresh_hz)
        self.mlx = None
        self._buf = [0.0] * (WIDTH * HEIGHT)

    def open(self) -> None:
        """MLX90640 연결 (I2C 버스 1: GPIO2=SDA, GPIO3=SCL)"""
        if self.isOpened():
            return

        # 라즈베리파이 전용 라이브러리는 함수 안에서 import (노트북에서도 다른 코드가 돌게)
        import board
        import busio
        import adafruit_mlx90640

        i2c = busio.I2C(board.SCL, board.SDA)
        self.mlx = adafruit_mlx90640.MLX90640(i2c)
        self.mlx.refresh_rate = getattr(adafruit_mlx90640.RefreshRate,
                                        REFRESH_RATES[self.fps])

    def read(self) -> Optional[np.ndarray]:
        """24x32 온도(℃) 배열 [행 y][열 x]. 연결 안 됐거나 계속 실패하면 None"""
        if not self.isOpened():
            return None
        for _ in range(READ_RETRY):
            try:
                self.mlx.getFrame(self._buf)    # 다음 프레임이 나올 때까지 기다림
            except (ValueError, RuntimeError, OSError):
                continue
            return np.array(self._buf, dtype=np.float32).reshape(HEIGHT, WIDTH)
        return None

    def close(self) -> None:
        self.mlx = None

    def isOpened(self) -> bool:
        return self.mlx is not None
