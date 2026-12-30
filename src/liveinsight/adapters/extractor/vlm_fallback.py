"""DEV-35 VID-T3：VLM 多模态降级适配器（可选）。

当 PaddleOCR 识别置信度 < 0.5 时，把评论区子图喂给多模态大模型二次识别。

⚠️ 默认关闭（省成本）。启用条件：
  1. 设置 VLM_BASE_URL + VLM_API_KEY + VLM_MODEL（或与 MODEL_BASE_URL 复用）
  2. 应用服务显式把本适配器挂到 OCRAdapter.fallback 参数上
  3. 用户勾选"启用 VLM 降级"

实现走 OpenAI 兼容的 /v1/chat/completions + image_url。
"""
from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

import numpy as np

from liveinsight.ports.video_extractor import TextBlock


class VLMFallbackAdapter:
    """多模态 VLM 降级适配器（OpenAI 兼容）。"""

    PROMPT = (
        "下面这张图片是一个短视频平台的滚动评论区截图。"
        "请用中文列出你能看到的所有评论文本。"
        "只输出评论内容本身，每行一条，不要解释，不要输出不在图片里的内容。"
        "如果没看到任何评论，只输出 EMPTY。"
    )

    def __init__(
        self,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        enabled: bool = False,
    ) -> None:
        self._enabled = enabled
        self._base_url = base_url
        self._api_key = api_key
        self._model = model

    @property
    def enabled(self) -> bool:
        return self._enabled and bool(self._base_url and self._api_key and self._model)

    def detect(self, frame: np.ndarray) -> list[TextBlock]:
        """调用 VLM 识别图像。返回 [TextBlock]，失败返回空。"""
        if not self.enabled:
            return []
        if frame is None or frame.size == 0:
            return []

        try:
            import httpx
            import cv2

            # BGR → JPEG bytes → base64
            ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 75])
            if not ok:
                return []
            b64 = base64.b64encode(buf.tobytes()).decode()

            resp = httpx.post(
                f"{self._base_url.rstrip('/')}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": self._model,
                    "temperature": 0.0,
                    "messages": [{
                        "role": "user",
                        "content": [
                            {"type": "text", "text": self.PROMPT},
                            {"type": "image_url",
                             "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                        ],
                    }],
                },
                timeout=30.0,
            )
            resp.raise_for_status()
            data = resp.json()
            text = data["choices"][0]["message"]["content"].strip()
            if not text or text == "EMPTY":
                return []

            lines = [l.strip() for l in text.splitlines() if l.strip()]
            return [TextBlock(text=ln, confidence=0.75) for ln in lines]

        except Exception:
            return []  # 降级不影响主链路
