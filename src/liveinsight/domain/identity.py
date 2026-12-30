"""确定性规则：内容归一化、去重键、昵称脱敏、PII 标记。

从旧项目 storage/models.py REFACTOR：复用 NFKC 归一化、两层去重键、recv_at→occurred_at
唯一时间权威的思路；字段按新 CommentEvent 规范重命名，不复制旧源码。
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from typing import Any

_WHITESPACE = re.compile(r"\s+")
# 疑似手机号（中国大陆 11 位）与邮箱，仅做标记不阻断
_PHONE_RE = re.compile(r"1[3-9]\d{9}")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")


def normalize_content(text: Any) -> str:
    """NFKC（全角→半角）+ 去首尾空白 + 连续空白折叠为单个空格。"""
    if text is None:
        return ""
    return _WHITESPACE.sub(" ", unicodedata.normalize("NFKC", str(text))).strip()


def dedup_key(
    channel_id: str,
    message_id: str | None,
    author_id: str | None,
    content: str,
    occurred_at: float,
) -> str:
    """两层去重键（架构 §5.2）：平台 message_id 优先；缺失时用 channel/user/归一化内容/秒桶。"""
    if message_id:
        return f"m:{channel_id}:{message_id}"
    digest = hashlib.sha256(normalize_content(content).encode("utf-8")).hexdigest()[:16]
    return f"h:{channel_id}:{author_id or ''}:{digest}:{int(occurred_at)}"


def mask_author_name(name: str | None, author_id: str | None = None) -> str:
    """脱敏用户号（UXQ-03 + DEV-47 R-47-02）。

    - 有 author_id：按平台稳定用户编号生成 `用户` + 8 位大写十六进制后缀；
      同一用户改昵称不变号，不同用户即使昵称相同也不撞号。
    - 无 author_id（上传/旧兼容）：保留按昵称 4 位后缀的旧规则。
    """
    aid = str(author_id).strip() if author_id is not None else ""
    if aid:
        suffix = hashlib.sha256(f"author_id:{aid}".encode("utf-8")).hexdigest()[:8].upper()
        return f"用户{suffix}"
    if not name:
        return "用户0000"
    suffix = hashlib.sha256(name.encode("utf-8")).hexdigest()[:4].upper()
    return f"用户{suffix}"


def detect_pii(text: str | None) -> list[str]:
    """标记疑似个人信息类别，仅返回命中类别列表（不修改原文）。"""
    if not text:
        return []
    flags: list[str] = []
    if _PHONE_RE.search(text):
        flags.append("phone")
    if _EMAIL_RE.search(text):
        flags.append("email")
    return flags
