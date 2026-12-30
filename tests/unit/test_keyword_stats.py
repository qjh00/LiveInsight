"""T1: domain/keyword_stats.py 单元测试（纯函数，零框架依赖）。

覆盖：停用词过滤、2-gram、共现关联词、自动分桶、趋势序列。
"""
from __future__ import annotations

import math

import pytest

from liveinsight.domain.keyword_stats import (
    _auto_bucket_size,
    _extract_ngrams,
    _load_stopwords,
    extract_keywords,
    extract_trends,
)


# ============================================================
# Fixture
# ============================================================

def _make_comments(*texts: str, base_ts: float = 1_700_000_000.0, step: float = 60.0) -> list[dict]:
    """构造评论 dict 列表：每个含 content + occurred_at。"""
    return [
        {"content": t, "occurred_at": base_ts + i * step}
        for i, t in enumerate(texts)
    ]


# ============================================================
# 停用词 & n-gram
# ============================================================

class TestStopwords:
    def test_load_returns_set(self):
        sw = _load_stopwords()
        assert isinstance(sw, set)
        assert len(sw) > 50  # 至少有几十个

    def test_common_noise_in_stopwords(self):
        sw = _load_stopwords()
        # 典型中文无意义词必须在停用词表里
        for w in ("的", "了", "吗", "啊", "呢", "吧", "是", "在", "有",
                  "我", "你", "他", "她", "这", "那", "就", "都"):
            assert w in sw, f"停用词表缺少 '{w}'"

    def test_meaningful_words_not_in_stopwords(self):
        sw = _load_stopwords()
        # 电商场景有意义的词不应被误列入停用词
        for w in ("多少钱", "发货", "尺码", "连衣裙", "优惠"):
            assert w not in sw, f"停用词表不应包含 '{w}'"


class TestNgrams:
    def test_basic_2gram(self):
        grams = _extract_ngrams("连衣裙多少钱")
        # 2-gram 滑窗：3 字短语被切成两个 2-gram
        assert "连衣" in grams
        assert "衣裙" in grams
        assert "多少" in grams
        assert "少钱" in grams

    def test_short_text_produces_no_ngram(self):
        assert _extract_ngrams("好") == []
        assert _extract_ngrams("") == []

    def test_two_chars_produces_one_ngram(self):
        grams = _extract_ngrams("发货")
        assert grams == ["发货"]

    def test_with_punctuation(self):
        # 标点/空格应被过滤
        grams = _extract_ngrams("发货 吗？")
        assert "发货" in grams
        # " 发"、"货 "、"吗？"这类脏 gram 不应出现
        assert not any(" " in g for g in grams)
        assert not any("？" in g for g in grams)

    def test_whitespace_normalized(self):
        # 自动清洗后 "多少钱" → 3 字 → 2 个 2-gram
        grams = _extract_ngrams("  多少钱  ")
        assert grams == ["多少", "少钱"]


# ============================================================
# extract_keywords
# ============================================================

class TestExtractKeywords:
    def test_basic(self):
        comments = _make_comments(
            "连衣裙多少钱",
            "连衣裙好看吗",
            "连衣裙有货吗",
            "发货快吗",
            "发货多久能到",
        )
        result = extract_keywords(comments, top_n=5)
        assert isinstance(result, list)
        assert len(result) <= 5
        # 返回结构
        item = result[0]
        assert set(item.keys()) == {"word", "count", "coverage", "related"}
        assert isinstance(item["count"], int)
        assert isinstance(item["coverage"], float)
        assert 0.0 <= item["coverage"] <= 1.0
        assert isinstance(item["related"], list)

    def test_top_n_respected(self):
        comments = _make_comments(*["连衣裙有货" for _ in range(10)])
        result = extract_keywords(comments, top_n=3)
        assert len(result) <= 3

    def test_empty_comments(self):
        assert extract_keywords([], top_n=10) == []

    def test_none_comments(self):
        assert extract_keywords(None, top_n=10) == []

    def test_coverage_calculation(self):
        comments = _make_comments(
            "连衣裙好看",  # 含 "连衣"/"衣裙"
            "连衣裙便宜",  # 含 "连衣"/"衣裙"
            "发货快",      # 不含
        )
        result = extract_keywords(comments, top_n=20)
        # "连衣裙" 作为 2-gram 会被拆成 "连衣" + "衣裙"
        # 两者都出现在前两条评论中 → coverage ≈ 2/3
        dress_item = next(
            (r for r in result if r["word"] in ("连衣", "衣裙")), None
        )
        assert dress_item is not None
        assert abs(dress_item["coverage"] - 2 / 3) < 0.01

    def test_stopwords_filtered(self):
        comments = _make_comments(
            "好的好的好的好的好的",
            "好的好的好的好的好的好的",
        )
        result = extract_keywords(comments, top_n=20)
        words = [r["word"] for r in result]
        # "好的"是停用词？其实"好的"可能有意义——检查单字停用词
        # 关键：纯无意义单字不应占榜首
        assert "的" not in words
        assert "了" not in words

    def test_related_words_count(self):
        comments = _make_comments(
            "连衣裙多少钱",
            "连衣裙好看吗",
            "连衣裙有货吗",
            "连衣裙贵不贵",
        )
        result = extract_keywords(comments, top_n=10)
        # "连衣裙" 2-gram 拆为 "连衣"/"衣裙"，都应在 Top N 中
        dress_item = next(
            (r for r in result if r["word"] in ("连衣", "衣裙")), None
        )
        assert dress_item is not None
        # 关联词最多 3 个
        assert len(dress_item["related"]) <= 3

    def test_deterministic(self):
        """同输入必须同输出（纯函数）。"""
        comments = _make_comments(
            "连衣裙多少钱", "连衣裙好看", "发货快", "有货吗", "优惠多少",
        )
        r1 = extract_keywords(comments, top_n=5)
        r2 = extract_keywords(comments, top_n=5)
        assert r1 == r2

    def test_top_n_zero(self):
        comments = _make_comments("连衣裙好看")
        assert extract_keywords(comments, top_n=0) == []


# ============================================================
# auto_bucket_size
# ============================================================

class TestAutoBucketSize:
    def test_small_range(self):
        # 30 分钟 = 1800 秒 → 5 分钟桶 = 300 秒
        assert _auto_bucket_size(1800) == 300

    def test_medium_range(self):
        # 1.5 小时 = 5400 秒 → 15 分钟桶 = 900 秒
        assert _auto_bucket_size(5400) == 900

    def test_large_range(self):
        # 8 小时 = 28800 秒 → 30 分钟桶 = 1800 秒
        assert _auto_bucket_size(28800) == 1800

    def test_boundary_exact(self):
        # 边界值
        assert _auto_bucket_size(1800) == 300    # 恰好 30 分钟
        assert _auto_bucket_size(1801) == 900    # 超过一点点 → 进中档
        assert _auto_bucket_size(10800) == 900   # 恰好 3 小时
        assert _auto_bucket_size(10801) == 1800   # 超过一点点 → 进大档


# ============================================================
# extract_trends
# ============================================================

class TestExtractTrends:
    def test_basic(self):
        # 5 条评论，每隔 100 秒一条，关键词 "连衣裙" 出现在前 3 条
        base = 1_700_000_000.0
        comments = [
            {"content": "连衣裙好看",  "occurred_at": base + 0},
            {"content": "连衣裙便宜",  "occurred_at": base + 100},
            {"content": "连衣裙有货吗", "occurred_at": base + 200},
            {"content": "发货快吗",    "occurred_at": base + 300},
            {"content": "什么时候到",  "occurred_at": base + 400},
        ]
        result = extract_trends(
            comments, keywords=["连衣裙"], bucket_size=150
        )
        assert result["bucket_size_seconds"] == 150
        assert len(result["buckets"]) >= 2
        # 第一个桶（0-150s）应含 "连衣裙"
        first_bucket = result["buckets"][0]
        assert "连衣裙" in first_bucket["keyword_counts"]

    def test_keyword_not_found(self):
        comments = _make_comments("发货快", "有货吗", "什么时候到")
        result = extract_trends(
            comments, keywords=["连衣裙"], bucket_size=100
        )
        # 所有桶的该关键词计数都是 0
        for b in result["buckets"]:
            assert b["keyword_counts"].get("连衣裙", 0) == 0

    def test_empty_comments(self):
        result = extract_trends([], keywords=["连衣裙"], bucket_size=100)
        assert result["buckets"] == []
        assert result["bucket_size_seconds"] == 100

    def test_none_comments(self):
        result = extract_trends(None, keywords=["连衣裙"], bucket_size=100)
        assert result["buckets"] == []

    def test_multiple_keywords(self):
        base = 1_700_000_000.0
        comments = [
            {"content": "连衣裙多少钱", "occurred_at": base + 0},
            {"content": "发货快吗",     "occurred_at": base + 50},
            {"content": "连衣裙有货",   "occurred_at": base + 100},
            {"content": "发货多久",     "occurred_at": base + 150},
        ]
        result = extract_trends(
            comments, keywords=["连衣裙", "发货"], bucket_size=200
        )
        assert len(result["buckets"]) == 1
        b = result["buckets"][0]
        assert b["keyword_counts"].get("连衣裙", 0) == 2
        assert b["keyword_counts"].get("发货", 0) == 2

    def test_bucket_start_is_epoch(self):
        base = 1_700_000_000.0
        comments = [
            {"content": "连衣裙好看", "occurred_at": base + 500},
            {"content": "连衣裙便宜", "occurred_at": base + 700},
        ]
        result = extract_trends(
            comments, keywords=["连衣裙"], bucket_size=500
        )
        bucket = result["buckets"][0]
        assert isinstance(bucket["bucket_start"], (int, float))
        assert bucket["bucket_start"] >= base

    def test_total_buckets_matches(self):
        base = 1_700_000_000.0
        comments = [
            {"content": "连衣裙", "occurred_at": base + 0},
            {"content": "连衣裙", "occurred_at": base + 99},
            {"content": "连衣裙", "occurred_at": base + 200},
            {"content": "连衣裙", "occurred_at": base + 300},
        ]
        result = extract_trends(
            comments, keywords=["连衣裙"], bucket_size=100
        )
        assert result["total_buckets"] == len(result["buckets"])
