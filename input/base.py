from abc import ABC, abstractmethod
from typing import Tuple


class FrameSource(ABC):

    def __init__(
        self,
        name: str,
        resolution: Tuple[int, int],
        fps: float
    ):
        self.name = name
        self.resolution = resolution
        self.fps = fps

    @abstractmethod
    def open(self) -> None:
        pass

    @abstractmethod
    def read(self):
        pass

    @abstractmethod
    def close(self) -> None:
        pass

    @abstractmethod
    def isOpened(self) -> bool:
        pass