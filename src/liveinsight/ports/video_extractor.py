"""DEV-35 VID-T1：视频提取端口协议。

定义 FrameExtractor / RegionDetector / TextDetector 的 Protocol 接口。
所有适配器实现这些协议——遵循项目已有的端口适配器模式。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterator, Protocol, runtime_checkable

import numpy as np


@dataclass
class Frame:
    """抽帧输出：一帧图像 + 位置元数据。"""

    image: np.ndarray       # BGR uint8，H×W×3
    frame_index: int        # 原视频中的第几帧
    timestamp_sec: float    # 该帧对应的视频时间（秒）


@dataclass
class Region:
    """评论区矩形区域（像素坐标，左上角原点）。"""

    x: int
    y: int
    w: int
    h: int

    def clamp(self, img_h: int, img_w: int) -> "Region":
        """把坐标 clamp 到图像边界内。"""
        nx = max(0, min(self.x, img_w))
        ny = max(0, min(self.y, img_h))
        nw = max(1, min(self.w, img_w - nx))
        nh = max(1, min(self.h, img_h - ny))
        return Region(x=nx, y=ny, w=nw, h=nh)


@dataclass
class TextBlock:
    """OCR 输出：一段识别到的文本。"""

    text: str
    confidence: float       # 0~1
    bbox: tuple[int, int, int, int] | None = None  # x, y, w, h


@runtime_checkable
class FrameExtractor(Protocol):
    """视频抽帧：video_path → Frame 迭代器。"""

    def extract(self, video_path: str, target_fps: float = 2.0) -> Iterator[Frame]: ...


@runtime_checkable
class RegionDetector(Protocol):
    """评论区裁剪：frame + region → 子图 numpy array。"""

    def crop(self, frame: np.ndarray) -> np.ndarray: ...
