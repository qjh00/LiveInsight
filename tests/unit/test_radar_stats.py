"""radar_stats 单元测试（DEV-RT-02）。

SpecDD 规格：
  - Domain 层纯函数，零框架依赖（BR-RT-003 热词纯本地零成本）
  - 复用 keyword_stats.extract_keywords 的 2-gram + 停用词逻辑
  - 滑动窗口语义：输入指定时间范围评论，输出热词 Top N + 窗口元数据
  - None/空输入安全返回空结果

测试覆盖：
  1. extract_sliding_hotwords 基本流程
  2. 空评论 / 评论不足 边界
  3. 窗口截断（超过 max_comments_to_process）
  4. 停用词过滤生效
  5. 时间范围过滤生效（只取 occurred_at ∈ [window_start, window_end) 的评论）
  6. 返回结构完整性
"""
from __future__ import annotations

import time

import pytest


# -------------------------------------------------- 构造辅助

def _make_comment(content: str, ts_offset: float = 0.0) -> dict:
    now = time.time()
    return {
        "content": content,
        "occurred_at": now + ts_offset,
    }


# ============================================================
# 1. 基本流程
# ============================================================

class TestRadarStats_BasicFlow:
    def test_extract_returns_top_n_with_meta(self):
        from liveinsight.domain.radar_stats import extract_sliding_hotwords

        # 10 条评论，窗口覆盖 30 秒范围
        now = time.time()
        comments = [
            _make_comment("发货什么时候发货", ts_offset=-30 + i * 3)
            for i in range(10)
        ] + [
            _make_comment("尺码偏大", ts_offset=-15 + i * 2)
            for i in range(5)
        ]
        window_start = now - 60
        window_end = now

        result = extract_sliding_hotwords(comments, window_start=window_start, window_end=window_end, top_n=5)

        # 返回结构
        assert "window_start" in result
        assert "window_end" in result
        assert "comment_count" in result
        assert "processed_count" in result
        assert "truncated" in result
        assert "hotwords" in result

        # 窗口元数据正确
        assert result["window_start"] == window_start
        assert result["window_end"] == window_end
        assert result["comment_count"] == 15  # 15 条全在窗口内

        # 热词不超过 top_n
        assert len(result["hotwords"]) <= 5

        # 热词每项有 word + count + coverage
        for hw in result["hotwords"]:
            assert "word" in hw
            assert "count" in hw
            assert "coverage" in hw

    def test_extract_empty_comments(self):
        from liveinsight.domain.radar_stats import extract_sliding_hotwords

        now = time.time()
        result = extract_sliding_hotwords([], window_start=now - 60, window_end=now)
        assert result["comment_count"] == 0
        assert result["hotwords"] == []
        assert result["truncated"] is False


# ============================================================
# 2. 边界：评论不足
# ============================================================

class TestRadarStats_EdgeCases:
    def test_none_comments(self):
        from liveinsight.domain.radar_stats import extract_sliding_hotwords

        now = time.time()
        result = extract_sliding_hotwords(None, window_start=now - 60, window_end=now)
        assert result["comment_count"] == 0
        assert result["hotwords"] == []

    def test_top_n_zero(self):
        from liveinsight.domain.radar_stats import extract_sliding_hotwords

        now = time.time()
        comments = [_make_comment("发货发货", ts_offset=-10)]
        result = extract_sliding_hotwords(comments, window_start=now - 60, window_end=now, top_n=0)
        assert result["hotwords"] == []

    def test_top_n_negative(self):
        from liveinsight.domain.radar_stats import extract_sliding_hotwords

        now = time.time()
        comments = [_make_comment("发货发货", ts_offset=-10)]
        result = extract_sliding_hotwords(comments, window_start=now - 60, window_end=now, top_n=-1)
        assert result["hotwords"] == []


# ============================================================
# 3. 窗口截断（max_comments_to_process）
# ============================================================

class TestRadarStats_Truncation:
    def test_truncation_flag_set(self):
        from liveinsight.domain.radar_stats import extract_sliding_hotwords

        now = time.time()
        # 造 20 条评论，但 max=10 → 截断
        comments = [
            _make_comment(f"发货尺码多少钱连衣裙好不好看{i}", ts_offset=-60 + i * 2)
            for i in range(20)
        ]
        result = extract_sliding_hotwords(
            comments,
            window_start=now - 60,
            window_end=now,
            max_comments_to_process=10,
        )
        assert result["comment_count"] == 20  # 窗口内实际条数
        assert result["processed_count"] == 10  # 处理了 10 条
        assert result["truncated"] is True

    def test_no_truncation_when_within_limit(self):
        from liveinsight.domain.radar_stats import extract_sliding_hotwords

        now = time.time()
        comments = [
            _make_comment("发货什么时候发", ts_offset=-30 + i)
            for i in range(5)
        ]
        result = extract_sliding_hotwords(
            comments,
            window_start=now - 60,
            window_end=now,
            max_comments_to_process=100,
        )
        assert result["processed_count"] == 5
        assert result["truncated"] is False


# ============================================================
# 4. 停用词过滤
# ============================================================

class TestRadarStats_Stopwords:
    def test_stopwords_not_in_result(self):
        from liveinsight.domain.radar_stats import extract_sliding_hotwords

        now = time.time()
        # 只有停用词的评论 → 热词应该很少或为空
        comments = [
            _make_comment("的了吗啊呢吧是在有我你他她它这那就都也还要会能可不没好", ts_offset=-10)
            for _ in range(20)
        ]
        result = extract_sliding_hotwords(comments, window_start=now - 60, window_end=now, top_n=5)
        # 停用词多但没实际名词短语 → 热词空或极少
        for hw in result["hotwords"]:
            assert hw["word"] not in {"的了", "吗啊", "呢吧", "是在", "有我", "你他", "她它", "那就", "都也", "还要", "会能", "可不", "没好"}


# ============================================================
# 5. 时间范围过滤
# ============================================================

class TestRadarStats_TimeRange:
    def test_outside_window_excluded(self):
        from liveinsight.domain.radar_stats import extract_sliding_hotwords

        now = time.time()
        window_start = now - 60
        window_end = now

        comments = [
            # 在窗口内（-30 秒）
            _make_comment("发货发货", ts_offset=-30),
            _make_comment("发货发货", ts_offset=-20),
            _make_comment("发货发货", ts_offset=-10),
            # 在窗口外（-120 秒，太早）
            _make_comment("尺码尺码", ts_offset=-120),
            _make_comment("尺码尺码", ts_offset=-110),
            _make_comment("尺码尺码", ts_offset=-100),
        ]
        result = extract_sliding_hotwords(comments, window_start=window_start, window_end=window_end, top_n=3)
        assert result["comment_count"] == 3  # 只有窗口内的 3 条
        # 热词应该是发货相关，尺码不在里
        words = [hw["word"] for hw in result["hotwords"]]
        assert not any("尺码" in w for w in words), f"尺码不应出现在窗口内热词: {words}"
