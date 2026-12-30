"""DEV-35 VID-T2：SimHash 滚动去重单元测试。

SimHash 原理：把字符串分词 → 每个 token 算 hash → 合成为一个 64-bit 指纹 →
两个指纹 Hamming 距离越小越相似，距离 ≤ 阈值视为重复。

用于：视频滚动评论中同一评论在多帧出现时去重。
"""
from __future__ import annotations

import pytest

from liveinsight.domain.dedup import simhash_text, hamming_distance, deduplicate_comments


# ============================================================
# SimHash 核心
# ============================================================

def test_simhash_identical_text_equal():
    h1 = simhash_text("你好直播")
    h2 = simhash_text("你好直播")
    assert h1 == h2


def test_simhash_similar_texts_close():
    h1 = simhash_text("这个主播真有意思")
    h2 = simhash_text("这个主播真有意思啊")  # 加了个语气词
    d = hamming_distance(h1, h2)
    assert d <= 10  # 语义相近 → Hamming 距离小


def test_simhash_different_texts_far():
    h1 = simhash_text("主播唱歌好听")
    h2 = simhash_text("求个粉丝牌")
    d = hamming_distance(h1, h2)
    assert d > 15  # 语义不同 → 距离大


def test_hamming_distance_zero_for_same():
    assert hamming_distance(0, 0) == 0
    assert hamming_distance(0xFFFFFFFFFFFFFFFF, 0xFFFFFFFFFFFFFFFF) == 0


def test_hamming_distance_known_values():
    # 0b101 和 0b100 → 只有最低位不同 → Hamming=1
    assert hamming_distance(0b101, 0b100) == 1


# ============================================================
# 滚动去重（核心业务）
# ============================================================

def test_dedup_removes_duplicates():
    """完全相同的 10 条 → 只留 1 条。"""
    items = [
        {"text": "主播好帅", "ts": 1.0},
        {"text": "主播好帅", "ts": 2.0},
        {"text": "主播好帅", "ts": 3.0},
        {"text": "主播好帅", "ts": 4.0},
    ]
    result = deduplicate_comments(items, time_window_sec=10.0)
    assert len(result) == 1
    assert result[0]["ts"] == 1.0  # 保留首次出现


def test_dedup_keeps_different_texts():
    """完全不同的文本全部保留。"""
    items = [
        {"text": "主播好帅", "ts": 1.0},
        {"text": "求关注", "ts": 2.0},
        {"text": "唱歌好听", "ts": 3.0},
    ]
    result = deduplicate_comments(items, time_window_sec=10.0)
    assert len(result) == 3


def test_dedup_similar_within_window():
    """时间窗口内相似文本也去重。"""
    items = [
        {"text": "这个主播真有意思", "ts": 1.0},
        {"text": "这个主播真有意思啊", "ts": 2.0},  # 相似 + 在 10s 窗口内
    ]
    result = deduplicate_comments(items, time_window_sec=10.0)
    assert len(result) == 1


def test_dedup_similar_outside_window_kept():
    """时间窗口外的相似文本保留（可能是用户再次发送）。"""
    items = [
        {"text": "这个主播真有意思", "ts": 1.0},
        {"text": "这个主播真有意思啊", "ts": 100.0},  # 99s 后
    ]
    result = deduplicate_comments(items, time_window_sec=10.0)
    assert len(result) == 2  # 窗口外保留


def test_dedup_empty_input():
    assert deduplicate_comments([], time_window_sec=10.0) == []


def test_dedup_single_item():
    items = [{"text": "hi", "ts": 1.0}]
    assert len(deduplicate_comments(items, time_window_sec=10.0)) == 1
