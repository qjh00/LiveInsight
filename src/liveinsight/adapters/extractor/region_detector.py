"""DEV-35 VID-T1：评论区区域检测器。

MVP 先用手动坐标标注（用户提供 x, y, w, h），
后续可扩展模板匹配 / YOLO 自动检测。
"""
from __future__ import annotations

import numpy as np

from liveinsight.ports.video_extractor import Region


class ManualRegionDetector:
    """用户手动标注坐标 → 裁剪评论区子图。"""

    def __init__(self, x: int, y: int, w: int, h: int) -> None:
        self._region = Region(x=x, y=y, w=w, h=h)

    def crop(self, frame: np.ndarray) -> np.ndarray:
        if frame.ndim != 3 or frame.shape[2] != 3:
            # 灰度图或空帧 → 直接返回空裁剪
            return np.zeros((0, 0, 3), dtype=np.uint8)

        h, w = frame.shape[:2]
        r = self._region.clamp(h, w)

        # 裁剪区域退化（w/h 太小）→ 返回空数组
        if r.w <= 0 or r.h <= 0:
            return np.zeros((0, 0, 3), dtype=np.uint8)

        return frame[r.y:r.y + r.h, r.x:r.x + r.w].copy()
