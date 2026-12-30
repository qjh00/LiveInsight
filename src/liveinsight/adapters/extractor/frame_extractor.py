"""DEV-35 VID-T1：OpenCV 视频抽帧器。

实现 FrameExtractor 协议。按目标 fps 从视频中等间隔抽帧。
全程本地运行，不上传第三方。
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterator

import cv2

from liveinsight.ports.video_extractor import Frame


class OpenCVFrameExtractor:
    """OpenCV 实现的视频抽帧器。"""

    def extract(self, video_path: str, target_fps: float = 2.0) -> Iterator[Frame]:
        if target_fps <= 0:
            raise ValueError(f"target_fps 必须 > 0，收到 {target_fps}")

        p = Path(video_path)
        if not p.exists():
            raise FileNotFoundError(f"视频文件不存在: {video_path}")
        if p.stat().st_size == 0:
            raise ValueError(f"视频文件为空（0 字节）: {video_path}")

        cap = cv2.VideoCapture(str(p))
        if not cap.isOpened():
            raise RuntimeError(f"OpenCV 无法打开视频（可能格式不支持）: {video_path}")

        try:
            src_fps = cap.get(cv2.CAP_PROP_FPS)
            if src_fps <= 0:
                src_fps = 30.0  # 兜底

            # 抽帧步长：每 src_fps / target_fps 帧抽一帧
            step = max(1, int(round(src_fps / target_fps)))

            idx = 0
            while True:
                ok, frame = cap.read()
                if not ok:
                    break
                if idx % step == 0:
                    yield Frame(
                        image=frame,
                        frame_index=idx,
                        timestamp_sec=idx / src_fps,
                    )
                idx += 1
        finally:
            cap.release()
