"""DEV-35 VID-T4：MockOCR 适配器（测试用，返回固定文字）。

真实 PaddleOCR 替换此文件即可，不影响上层编排。
"""
from __future__ import annotations

import numpy as np

from liveinsight.ports.video_extractor import TextBlock


class MockOCRAdapter:
    """测试用 Mock：每帧返回 'hello world' + 帧序号。"""

    def __init__(self, *, confidence: float = 0.9, frame_index_offset: int = 0) -> None:
        self._confidence = confidence
        self._counter = frame_index_offset

    def detect(self, frame: np.ndarray) -> list[TextBlock]:
        if frame is None or frame.size == 0:
            return []
        text = f"hello world frame {self._counter}"
        self._counter += 1
        return [TextBlock(text=text, confidence=self._confidence)]
