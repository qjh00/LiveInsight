"""DEV-48：RapidOCR 本地 OCR 适配器（真实识别，全程本机运行）。

依赖：rapidocr-onnxruntime（可选依赖组 video）。
- 懒加载模型：首次实例化时创建 RapidOCR 引擎。
- 输出映射为端口层 TextBlock（text / confidence / bbox）。
"""
from __future__ import annotations

from typing import Any

import numpy as np

from liveinsight.ports.video_extractor import TextBlock


def _create_engine() -> Any:
    try:
        from rapidocr_onnxruntime import RapidOCR
    except ImportError as exc:  # pragma: no cover - 依赖缺失分支由单测 monkeypatch 覆盖
        raise RuntimeError(
            "RapidOCR 未安装，请执行 pip install rapidocr-onnxruntime（或 pip install -e \".[video]\"）"
        ) from exc
    return RapidOCR()


class RapidOCRAdapter:
    """把 RapidOCR 推理结果转换为项目统一 TextBlock。"""

    def __init__(self, engine: Any = None) -> None:
        self._engine = engine if engine is not None else _create_engine()

    def detect(self, frame: np.ndarray) -> list[TextBlock]:
        if frame is None or getattr(frame, "size", 0) == 0:
            return []
        result = self._engine(frame)
        # RapidOCR 返回 (ocr_result, elapse)；兼容自定义引擎只返回 ocr_result
        if isinstance(result, tuple):
            ocr_result = result[0] if result else None
        else:
            ocr_result = result
        if not ocr_result:
            return []
        blocks: list[TextBlock] = []
        for item in ocr_result:
            if not item or len(item) < 3:
                continue
            box, text, confidence = item[0], item[1], item[2]
            text_str = str(text).strip()
            if not text_str:
                continue
            try:
                conf = float(confidence)
            except (TypeError, ValueError):
                conf = 0.0
            blocks.append(TextBlock(
                text=text_str,
                confidence=max(0.0, min(1.0, conf)),
                bbox=self._to_bbox(box),
            ))
        return blocks

    @staticmethod
    def _to_bbox(box: object) -> tuple[int, int, int, int] | None:
        try:
            pts = np.asarray(box, dtype=float)
        except (TypeError, ValueError):
            return None
        if pts.ndim != 2 or pts.shape[0] < 2 or pts.shape[1] < 2:
            return None
        xs, ys = pts[:, 0], pts[:, 1]
        x = int(round(float(xs.min())))
        y = int(round(float(ys.min())))
        w = max(1, int(round(float(xs.max()))) - x)
        h = max(1, int(round(float(ys.max()))) - y)
        return (x, y, w, h)
