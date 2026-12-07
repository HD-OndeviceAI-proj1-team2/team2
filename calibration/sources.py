"""보정 도구가 쓰는 영상 입력: 열화상(MLX90640), 파이카메라(picamera2), 노트북 확인용 가짜 입력.

input/thermal_camera.py · input/rgb_camera.py 는 아직 내용이 비어 있고 core.models 가 없어
import할 수 없으므로, 보정 도구에서만 쓰는 간단한 읽기 코드를 여기 둔다.
input/ 쪽 카메라 클래스가 완성되면 그걸 쓰도록 바꾼다.

라즈베리파이 전용 라이브러리(board, busio, adafruit_mlx90640, picamera2)는 함수 안에서 import한다.
그래서 노트북에서도 --fake 로 실행해 볼 수 있다.
"""
import math
import threading
import time
from typing import Optional, Sequence

import numpy as np

RETRY_SEC = 0.5   # 카메라 읽기 오류가 나면 이만큼 쉬고 다시 시도

# config.yaml thermal.refresh_hz → adafruit_mlx90640.RefreshRate 이름
REFRESH_RATES = {0.5: "REFRESH_0_5_HZ", 1: "REFRESH_1_HZ", 2: "REFRESH_2_HZ",
                 4: "REFRESH_4_HZ", 8: "REFRESH_8_HZ", 16: "REFRESH_16_HZ"}


class LatestFrame:
    """다른 스레드가 계속 넣어 주는 가장 최근 프레임 하나와 상태"""

    def __init__(self):
        self._lock = threading.Lock()
        self._frame = None
        self.running = False           # 장치 연결 성공 여부
        self.error: Optional[str] = None

    def put(self, frame: np.ndarray) -> None:
        with self._lock:
            self._frame = frame
        self.error = None

    def get(self) -> Optional[np.ndarray]:
        with self._lock:
            return self._frame


def startThermal(refresh_hz: float, out: LatestFrame, flip_horizontal: bool = False) -> None:
    """MLX90640을 열고, 읽은 24x32 온도(℃) 배열을 계속 out에 넣는 스레드 시작.

    flip_horizontal: config.yaml thermal.flip_horizontal. True면 좌우를 뒤집어 파이카메라 화면과 방향을 맞춤
    """

    def run():
        try:
            import board
            import busio
            import adafruit_mlx90640
            mlx = adafruit_mlx90640.MLX90640(busio.I2C(board.SCL, board.SDA))
            mlx.refresh_rate = getattr(adafruit_mlx90640.RefreshRate, REFRESH_RATES[refresh_hz])
        except Exception as e:     # 라이브러리 없음·배선 문제 등 — 프로그램은 멈추지 않음
            out.error = f"열화상 연결 실패: {e}"
            return
        out.running = True
        buf = [0.0] * 768
        while True:
            try:
                mlx.getFrame(buf)      # 가끔 ValueError가 나는데, 바로 다시 읽으면 됨
            except (ValueError, RuntimeError, OSError) as e:
                out.error = f"열화상 읽기 오류: {e}"
                continue
            frame = np.array(buf, np.float32).reshape(24, 32)
            if flip_horizontal:
                frame = np.ascontiguousarray(frame[:, ::-1])   # 왼쪽 ↔ 오른쪽
            out.put(frame)

    threading.Thread(target=run, daemon=True).start()


def startCamera(size: Sequence[int], out: LatestFrame) -> None:
    """파이카메라(IMX500 포함)를 열고, BGR 배열을 계속 out에 넣는 스레드 시작"""

    def run():
        try:
            from picamera2 import Picamera2
            cam = Picamera2()
            # "RGB888"은 메모리상 B,G,R 순서 → OpenCV 배열과 같은 순서
            cam.configure(cam.create_preview_configuration(
                main={"size": (int(size[0]), int(size[1])), "format": "RGB888"}))
            cam.start()
        except Exception as e:
            out.error = f"카메라 연결 실패: {e}"
            return
        out.running = True
        while True:
            try:
                out.put(cam.capture_array())
            except Exception as e:
                out.error = f"카메라 읽기 오류: {e}"
                time.sleep(RETRY_SEC)

    threading.Thread(target=run, daemon=True).start()


def startFake(size: Sequence[int], thermal_out: LatestFrame, camera_out: LatestFrame,
              true_matrix: np.ndarray, move_sec: float = 4.0) -> None:
    """노트북 확인용 가짜 입력. 히터(주황 원)가 move_sec마다 다른 자리로 옮겨 다닌다.

    열화상은 true_matrix(열화상 → 카메라)의 역변환으로 만들므로,
    보정 결과가 true_matrix와 비슷하게 나오는지로 도구가 맞게 동작하는지 볼 수 있다.
    """
    import cv2

    w, h = int(size[0]), int(size[1])
    spots = [(0.22, 0.25), (0.78, 0.22), (0.80, 0.75), (0.20, 0.78), (0.50, 0.50), (0.62, 0.35)]
    inv = np.linalg.inv(true_matrix)
    ys, xs = np.mgrid[0:24, 0:32].astype(np.float32)
    floor = np.full((h, w, 3), 90, np.uint8)
    for gx in range(0, w, 40):
        cv2.line(floor, (gx, 0), (gx, h), (110, 110, 110), 1)
    for gy in range(0, h, 40):
        cv2.line(floor, (0, gy), (w, gy), (110, 110, 110), 1)
    rng = np.random.default_rng(0)
    thermal_out.running = camera_out.running = True

    def run():
        while True:
            fx, fy = spots[int(time.time() / move_sec) % len(spots)]
            px, py = fx * w, fy * h
            cam = floor.copy()
            cv2.circle(cam, (int(px), int(py)), 14, (0, 140, 255), -1)
            camera_out.put(cam)

            p = inv @ np.array([px, py, 1.0])
            tx, ty = p[0] / p[2], p[1] / p[2]
            d2 = (xs - tx) ** 2 + (ys - ty) ** 2
            temp = 24 + 40 * np.exp(-d2 / (2 * 0.7 ** 2)) + rng.normal(0, 0.3, d2.shape)
            thermal_out.put(temp.astype(np.float32))
            time.sleep(0.125)

    threading.Thread(target=run, daemon=True).start()


def fakeServoScene(size: Sequence[int], floor_to_px: np.ndarray, paper_cm: Sequence[float],
                   truth, angle: Optional[float], ray_cm: float = 80.0, splash_floor=None) -> np.ndarray:
    """서보 보정 도구용 가짜 카메라 화면 (노트북 확인용).

    바닥에 A4 용지(흰색)와 펌프(파란 원)가 있고, 노즐 방향(빨간 선)은 '진짜' 조준값 truth(AimParams)와
    지금 서보 각도로 정해진다. 도구가 맞게 동작하면 보정 결과가 truth와 비슷하게 나온다.
    """
    import cv2
    from calibration.servo_aim import directionOf
    from calibration.thermal_to_rgb import transformPoints

    w, h = int(size[0]), int(size[1])
    img = np.full((h, w, 3), 85, np.uint8)
    for gx in range(0, w, 40):
        cv2.line(img, (gx, 0), (gx, h), (100, 100, 100), 1)
    for gy in range(0, h, 40):
        cv2.line(img, (0, gy), (w, gy), (100, 100, 100), 1)
    pw, ph = paper_cm
    paper = transformPoints(floor_to_px, [(0, 0), (pw, 0), (pw, ph), (0, ph)])
    cv2.fillPoly(img, [np.int32(np.round(paper))], (235, 235, 235))
    pump = transformPoints(floor_to_px, [(truth.pump_x, truth.pump_y)])[0]
    if angle is not None:
        d = math.radians(directionOf(truth, angle))
        end = transformPoints(floor_to_px, [(truth.pump_x + ray_cm * math.cos(d),
                                             truth.pump_y + ray_cm * math.sin(d))])[0]
        cv2.line(img, (int(pump[0]), int(pump[1])), (int(end[0]), int(end[1])), (40, 40, 220), 3)
    cv2.circle(img, (int(pump[0]), int(pump[1])), 10, (200, 120, 30), -1)
    if splash_floor is not None:     # 시험 분사한 물 자국
        s = transformPoints(floor_to_px, [splash_floor])[0]
        cv2.circle(img, (int(s[0]), int(s[1])), 12, (255, 200, 120), -1)
    return img


def fakeTrueMatrix(size: Sequence[int]) -> np.ndarray:
    """가짜 입력에 쓰는 '진짜' 열화상 → 카메라 행렬 (조금 회전·이동·축소 + 약한 원근)"""
    from calibration.thermal_to_rgb import Adjust, defaultMatrix
    perspective = np.array([[1, 0, 0], [0, 1, 0], [0.004, 0, 1]])
    m = Adjust(dx=30, dy=-12, scale=0.85, rot_deg=math.degrees(0.07)).toMatrix(size) @ defaultMatrix(size)
    return m @ perspective
