"""DEV-35 VID-T2：SimHash 滚动去重纯函数。

零依赖（只用 Python 标准库 hashlib）。用于视频滚动评论去重。

算法：
  1. 文本 → 分词 → 每个 token 算 hash → 加权累加 → 生成 64-bit 指纹
  2. 两条文本 Hamming 距离 ≤ 阈值（默认 8 位）视为相似
  3. 结合时间窗口（默认 60s）：窗口内相似文本只保留首次出现

业务规则来源：BR-VID-009
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter
from typing import Iterable


def _tokenize(text: str) -> list[str]:
    """简单中文分词：单字 + 连续英文/数字 token。

    MVP 不依赖 jieba 等重型库，用启发式分词足够。
    """
    tokens: list[str] = []
    buf: list[str] = []
    for ch in text:
        if '\u4e00' <= ch <= '\u9fff':  # 中文字符 → 单字分词
            if buf:
                tokens.append(''.join(buf).lower())
                buf = []
            tokens.append(ch)
        elif ch.isalnum():
            buf.append(ch)
        else:  # 标点/空格
            if buf:
                tokens.append(''.join(buf).lower())
                buf = []
    if buf:
        tokens.append(''.join(buf).lower())
    return [t for t in tokens if t]


def _token_hash(token: str, width: int = 64) -> int:
    """token → 64-bit 整数 hash。"""
    hex_str = hashlib.md5(token.encode("utf-8")).hexdigest()
    return int(hex_str[:width // 4], 16)


def simhash_text(text: str, width: int = 64) -> int:
    """把任意字符串转为 width-bit SimHash 指纹。"""
    tokens = _tokenize(text)
    if not tokens:
        return 0

    # 每个 token 权重按出现频次
    weights = Counter(tokens)
    vector = [0] * width

    for token, w in weights.items():
        h = _token_hash(token, width)
        for i in range(width):
            if (h >> i) & 1:
                vector[i] += w
            else:
                vector[i] -= w

    # 降维：≥ 0 → 1，< 0 → 0
    result = 0
    for i in range(width):
        if vector[i] >= 0:
            result |= 1 << i
    return result


def hamming_distance(a: int, b: int, width: int = 64) -> int:
    """两个整数的 Hamming 距离（不同 bit 数）。"""
    x = (a ^ b) & ((1 << width) - 1)
    return bin(x).count("1")


def deduplicate_comments(
    items: Iterable[dict],
    *,
    time_window_sec: float = 60.0,
    sim_threshold: int = 8,
    width: int = 64,
) -> list[dict]:
    """滚动评论去重。

    Args:
        items: [{"text": ..., "ts": epoch秒, ...}, ...] 必须按 ts 升序
        time_window_sec: 时间窗口（秒），窗口内相似文本视为重复
        sim_threshold: SimHash Hamming 距离阈值，≤ 此值视为相似
        width: SimHash 位宽

    Returns:
        去重后的列表（保留首次出现，保持原顺序）
    """
    items = list(items)
    if not items:
        return []

    # 先按时间排序
    sorted_items = sorted(items, key=lambda x: x.get("ts", 0.0))

    result: list[dict] = []
    fingerprints: list[tuple[float, int]] = []  # (ts, simhash)

    for item in sorted_items:
        text = item.get("text", "").strip()
        if not text:
            continue
        ts = item.get("ts", 0.0)
        fp = simhash_text(text, width=width)

        # 只看时间窗口内的历史指纹
        window_fps = [(t, h) for t, h in fingerprints if ts - t <= time_window_sec]

        is_dup = False
        for _, old_fp in window_fps:
            if hamming_distance(fp, old_fp, width) <= sim_threshold:
                is_dup = True
                break

        if not is_dup:
            result.append(item)
            fingerprints.append((ts, fp))

    return result
