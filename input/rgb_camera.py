"""IMX500 AI 카메라 입력 및 객체 탐지."""

from __future__ import annotations

import time

from input.base import FrameSource
from software.models import FireObject


class RGBCamera(FrameSource):

    def __init__(
        self,
        model_path: str,
        width: int = 640,
        height: int = 480,
        fps: int = 8,
        threshold: float = 0.5,
        batteries=None,
    ):
        super().__init__("rgb", (width, height), fps)

        self.model_path = model_path
        self.threshold = threshold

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

        boxes = outputs[0][0]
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