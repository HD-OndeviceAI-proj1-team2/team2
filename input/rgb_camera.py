"""IMX500 AI 카메라 입력 및 객체 탐지.

박스 좌표 해석 (불 좌표 → 서보 조준의 출발점이라 중요)
  picamera2의 convert_inference_coords()는 박스를 '0~1로 정규화된 (y0, x0, y1, x1)'로 받는다.
  그런데 Ultralytics(YOLO)로 만든 IMX500 모델은 '모델 입력 픽셀 단위 (x0, y0, x1, y1)'로 준다.
  그대로 넘기면 좌표가 화면 밖으로 나갔다가 오른쪽 아래 구석(640, 480)으로 잘려서,
  불 위치와 상관없이 같은 좌표가 나온다 → 열화상 확인에서 오감지로 버려지고 서보가 움직이지 않음.
  해석 방법을 정하는 순서:
    1) config.yaml vision.bbox_normalization / bbox_order (null이 아니면 이 값)
    2) 모델(.rpk)에 들어 있는 정보(network intrinsics)
    3) 둘 다 없으면 첫 탐지 결과의 값 크기로 판단: 1보다 크면 픽셀 단위 → Ultralytics 방식(나누기 + x,y 순서)
  정한 방법은 시작할 때 한 번 출력한다 ([RGB] 박스 좌표 ...).
"""

from __future__ import annotations

import time

import numpy as np

from input.base import FrameSource
from software.models import FireObject


class RGBCamera(FrameSource):

    def __init__(
        self,
        model_path: str,
        width: int = 640,
        height: int = 480,
        fps: int = 10,
        threshold: float = 0.5,
        batteries=None,
        bbox_normalization=None,
        bbox_order=None,
    ):
        """bbox_normalization: True면 박스를 모델 입력 크기로 나눔 / bbox_order: "yx" 또는 "xy".
        None이면 모델 정보 → 없으면 첫 탐지 결과로 자동 판단 (파일 위 설명 참고)"""
        super().__init__("rgb", (width, height), fps)

        self.model_path = model_path
        self.threshold = threshold

        self.bbox_normalization = bbox_normalization
        self.bbox_order = bbox_order
        self.input_h = None          # 모델 입력 높이 (open()에서 채움)
        self._bbox_auto = False      # 모델 정보도 설정도 없어 값 크기로 판단해야 하는지
        self._bbox_reported = False  # 판단 결과를 한 번 출력했는지

        self.cam = None
        self.imx500 = None

        self.labels = ["worker", "fire"]

        self.batteries = list(batteries or [])


    def open(self) -> None:
        """AI 카메라 및 모델 초기화."""

        if self.isOpened():
            return

        # 라즈베리파이 전용 라이브러리는 여기서 import (노트북에서도 이 파일을 import할 수 있게)
        from picamera2 import Picamera2
        from picamera2.devices import IMX500

        self.imx500 = IMX500(self.model_path)

        # 박스 좌표 해석 방법: 설정 → 모델 정보 → (없으면) 첫 탐지 결과로 자동 판단
        intr = self.imx500.network_intrinsics
        self.input_h = self.imx500.get_input_size()[1]
        keep_aspect = False
        if intr is not None:
            if self.bbox_normalization is None:
                self.bbox_normalization = bool(getattr(intr, "bbox_normalization", False))
            if self.bbox_order is None:
                self.bbox_order = getattr(intr, "bbox_order", None) or "yx"
            keep_aspect = bool(getattr(intr, "preserve_aspect_ratio", False))
        self._bbox_auto = self.bbox_normalization is None or self.bbox_order is None
        if not self._bbox_auto:
            self._reportBbox("설정/모델 정보")

        self.cam = Picamera2(
            self.imx500.camera_num
        )

        config = self.cam.create_preview_configuration(
            main={
                "size": self.resolution,
                "format": "RGB888"
            },
            controls={
                "FrameRate": self.fps
            },
            buffer_count=12
        )

        self.imx500.show_network_fw_progress_bar()

        self.cam.start(config)
        if keep_aspect:
            self.imx500.set_auto_aspect_ratio()

        print("[RGB] AI 카메라 연결 완료")


    def read(self) -> dict:
        """현재 영상 및 객체 탐지 결과 읽기."""

        if not self.isOpened():
            raise RuntimeError("RGB 카메라가 열려 있지 않습니다.")

        # 영상과 객체 탐지 메타데이터 가져오기
        request = self.cam.capture_request()

        try:
            frame = request.make_array("main").copy()
            metadata = request.get_metadata()

        finally:
            request.release()

        # IMX500 추론 결과 가져오기
        outputs = self.imx500.get_outputs(
            metadata,
            add_batch=True
        )

        # 아직 추론 결과가 없는 경우
        if outputs is None:
            return {
                "frame": frame,
                "valid": False,
                "timestamp": time.monotonic()
            }

        if len(outputs) < 3:
            raise RuntimeError("지원하지 않는 모델 출력 형식")

        boxes = self._toNormalizedYx(outputs[0][0])
        scores = outputs[1][0]
        classes = outputs[2][0]

        fires = []
        workers = 0
        detections = []

        for box, score, cls in zip(
            boxes, scores, classes
        ):

            confidence = float(score)

            if confidence < self.threshold:
                continue

            class_id = int(cls)

            if not 0 <= class_id < len(self.labels):
                continue

            label = self.labels[class_id]

            # 모델 좌표 → 실제 RGB 영상 좌표
            x, y, w, h = (
                self.imx500.convert_inference_coords(
                    box,
                    metadata,
                    self.cam
                )
            )

            # 바운딩 박스 아래쪽 중앙 좌표
            point = (
                float(x + w / 2),
                float(y + h)
            )

            # 전체 탐지 결과 (웹 표시 등에 활용)
            detections.append({
                "class": label,
                "conf": confidence,
                "bbox": (
                    int(x),
                    int(y),
                    int(x + w),
                    int(y + h)
                ),
                "point": point
            })

            # 작업자 개수 계산
            if label == "worker":
                workers += 1

            # 불 객체 생성
            elif label == "fire":
                fires.append(
                    FireObject(
                        point=point,
                        conf=confidence
                    )
                )

        return {
            "frame": frame,
            "valid": True,
            "workers": workers,
            "fires": fires,
            "batteries": list(self.batteries),
            "detections": detections,
            "timestamp": time.monotonic()
        }


    def _toNormalizedYx(self, boxes):
        """모델 박스 → convert_inference_coords가 받는 0~1 (y0, x0, y1, x1)"""
        boxes = np.asarray(boxes, dtype=np.float32)
        if self._bbox_auto and boxes.size and float(np.max(boxes)) > 0:
            # 모델 정보·설정이 없음 → 값 크기로 판단하고 고정 (픽셀 단위로 나오는 모델 = Ultralytics)
            pixel_units = float(np.max(boxes)) > 1.5
            if self.bbox_normalization is None:
                self.bbox_normalization = pixel_units
            if self.bbox_order is None:
                self.bbox_order = "xy" if pixel_units else "yx"
            self._bbox_auto = False
            self._reportBbox("첫 탐지 결과로 자동 판단")
        if self.bbox_normalization:
            boxes = boxes / float(self.input_h)
        if self.bbox_order == "xy":
            boxes = boxes[:, [1, 0, 3, 2]]
        return boxes

    def _reportBbox(self, why: str) -> None:
        if not self._bbox_reported:
            print(f"[RGB] 박스 좌표 해석 ({why}): 입력 크기로 나누기={self.bbox_normalization}, "
                  f"순서={self.bbox_order}  (불 박스가 엉뚱하면 config.yaml vision.bbox_* 로 직접 지정)")
            self._bbox_reported = True


    def get_vision_data(self):
        """판단 로직에서 필요한 데이터만 반환."""

        data = self.read()

        if not data["valid"]:
            return None

        return (
            data["workers"],
            data["fires"]
        )


    def close(self) -> None:
        """카메라 종료 및 자원 반납."""

        if self.cam is not None:
            try:
                self.cam.stop()
            finally:
                self.cam.close()
                self.cam = None

        self.imx500 = None

        print("[RGB] AI 카메라 종료")


    def isOpened(self) -> bool:
        return self.cam is not None