"""DEV-35 VID-T1：OpenCV 抽帧 + FrameExtractor 端口协议单元测试。

覆盖：
  - generate_test_video：生成一个小的合成 mp4 用于测试（真实视频）
  - FrameExtractor.extract：按 fps 抽帧
  - RegionDetector.crop_region：裁剪评论区子图
  - 异常处理：文件不存在 / 无法解码 / 空文件

注意：测试自己生成 mp4，不依赖外部视频样本。
"""
from __future__ import annotations

import os
from pathlib import Path

import cv2
import numpy as np
import pytest


# ============================================================
# 测试辅助：生成合成视频
# ============================================================

def _make_test_video(path: Path, *, frames: int = 30, fps: int = 10) -> Path:
    """生成一个简单的合成 mp4（每帧递增一个数字，方便验证抽帧顺序）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    h, w = 120, 200
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(path), fourcc, float(fps), (w, h))
    try:
        for i in range(frames):
            img = np.full((h, w, 3), 30 + i * 5, dtype=np.uint8)
            cv2.putText(img, str(i), (10, 60),
                        cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 2)
            writer.write(img)
    finally:
        writer.release()
    assert path.exists() and path.stat().st_size > 0
    return path


# ============================================================
# 端口协议测试（FrameExtractor）
# ============================================================

def test_extractor_extracts_correct_frame_count(tmp_path):
    """30 帧 @10fps → 每秒 2 帧抽 → 约 6 帧。"""
    from liveinsight.adapters.extractor.frame_extractor import OpenCVFrameExtractor

    video = _make_test_video(tmp_path / "test.mp4", frames=30, fps=10)
    ext = OpenCVFrameExtractor()
    frames = list(ext.extract(str(video), target_fps=2.0))
    # 3 秒视频 × 2 fps = 6 帧（允许 ±1 边界）
    assert 5 <= len(frames) <= 7


def test_extractor_frames_are_numpy_array(tmp_path):
    from liveinsight.adapters.extractor.frame_extractor import OpenCVFrameExtractor

    video = _make_test_video(tmp_path / "test.mp4", frames=10, fps=5)
    ext = OpenCVFrameExtractor()
    for frame in ext.extract(str(video), target_fps=5.0):
        assert isinstance(frame.image, np.ndarray)
        assert frame.image.ndim == 3  # H, W, BGR
        assert frame.image.shape[2] == 3
        assert isinstance(frame.frame_index, int)
        assert frame.timestamp_sec >= 0


def test_extractor_nonexistent_file(tmp_path):
    """文件不存在 → 抛异常（不返回空迭代器静默通过）。"""
    from liveinsight.adapters.extractor.frame_extractor import OpenCVFrameExtractor

    ext = OpenCVFrameExtractor()
    with pytest.raises((FileNotFoundError, ValueError)):
        list(ext.extract(str(tmp_path / "nope.mp4")))


def test_extractor_zero_fps_rejected(tmp_path):
    from liveinsight.adapters.extractor.frame_extractor import OpenCVFrameExtractor

    video = _make_test_video(tmp_path / "test.mp4", frames=10, fps=5)
    ext = OpenCVFrameExtractor()
    with pytest.raises(ValueError):
        list(ext.extract(str(video), target_fps=0))


def test_extractor_empty_file_rejected(tmp_path):
    """0 字节文件 → 抛异常。"""
    from liveinsight.adapters.extractor.frame_extractor import OpenCVFrameExtractor

    p = tmp_path / "empty.mp4"
    p.write_bytes(b"")
    ext = OpenCVFrameExtractor()
    with pytest.raises((OSError, ValueError, RuntimeError)):
        list(ext.extract(str(p)))


# ============================================================
# RegionDetector 测试
# ============================================================

def test_region_detector_crops(tmp_path):
    from liveinsight.adapters.extractor.region_detector import ManualRegionDetector
    from liveinsight.adapters.extractor.frame_extractor import OpenCVFrameExtractor

    video = _make_test_video(tmp_path / "test.mp4", frames=5, fps=5)
    ext = OpenCVFrameExtractor()
    det = ManualRegionDetector(x=20, y=50, w=160, h=60)

    frames = list(ext.extract(str(video), target_fps=5.0))
    assert frames, "应至少抽出 1 帧"
    sub = det.crop(frames[0].image)
    assert sub.shape[:2] == (60, 160)  # H, W


def test_region_detector_clamps_overflow(tmp_path):
    """坐标溢出时自动 clamp 到图像边界。"""
    from liveinsight.adapters.extractor.region_detector import ManualRegionDetector

    img = np.zeros((100, 100, 3), dtype=np.uint8)
    det = ManualRegionDetector(x=-10, y=200, w=50, h=300)  # 全溢出
    sub = det.crop(img)
    assert sub.shape[:2] == (0, 90) or sub.size == 0  # clamp 后可能空


# ============================================================
# 端到端小型集成：抽帧 → 裁剪
# ============================================================

def test_e2e_extract_then_crop(tmp_path):
    from liveinsight.adapters.extractor.frame_extractor import OpenCVFrameExtractor
    from liveinsight.adapters.extractor.region_detector import ManualRegionDetector

    video = _make_test_video(tmp_path / "e2e.mp4", frames=20, fps=10)
    ext = OpenCVFrameExtractor()
    det = ManualRegionDetector(x=0, y=0, w=200, h=60)  # 评论区占上半部分

    cropped_frames = []
    for frame in ext.extract(str(video), target_fps=4.0):
        cropped = det.crop(frame.image)
        cropped_frames.append(cropped)

    assert len(cropped_frames) >= 4
    for sub in cropped_frames:
        assert sub.shape[:2] == (60, 200)
