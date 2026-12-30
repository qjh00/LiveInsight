"""DEV-34 RAG 检索规则纯函数单元测试（domain/retrieval_rules.py）。

覆盖 R1-R15：
  R1  extract_keywords 基础 2-gram 提取
  R2  extract_keywords 停用词过滤
  R3  extract_keywords 空字符串 / 纯停用词
  R4  bm25_score 基础打分（idf 大 + 词频高 → 高分）
  R5  bm25_score 文档频率高（df 大 → idf 低 → 低分）
  R6  bm25_score 无匹配词 → 0
  R7  jaccard_similarity 完全相同 → 1.0
  R8  jaccard_similarity 完全不同 → 0.0
  R9  jaccard_similarity 部分重叠 → 0~1
  R10 truncate_summary 超长硬截断
  R11 truncate_summary 短于阈值不变
  R12 rank_and_dedupe 同 run_id 去重（每组取最高分 1-2 条）
  R13 rank_and_dedupe 超过 top_k 截断
  R14 build_empty_rag_context
  R15 external_key_detection 外部 Session key 拦截

只测 domain 层纯函数；application 层 rag_retriever 由集成测试覆盖。
"""
from __future__ import annotations

import pytest

from liveinsight.domain.retrieval_rules import (
    RAGContext,
    RAGRetrievalResult,
    build_empty_rag_context,
    bm25_score,
    extract_keywords,
    external_key_detection,
    jaccard_similarity,
    rank_and_dedupe,
    truncate_summary,
)


# ============================================================
# R1-R3: 关键词提取
# ============================================================

class TestExtractKeywords:
    def test_R1_basic_2gram(self):
        """基础 2-gram 提取（'这个' 是停用词，被过滤）。"""
        result = extract_keywords("这个尺码问题很多人问")
        assert "尺码" in result
        assert "问题" in result
        assert len(result) >= 2

    def test_R2_stopwords_filtered(self):
        """停用词过滤（的、了、是、在、和 等中文无意义词）。"""
        result = extract_keywords("尺码的问题是价格怎么样啊")
        # 停用词单独出现时不应该成为关键词
        assert "的" not in result
        assert "了" not in result

    def test_R3_empty_or_all_stopwords(self):
        """空字符串 / 纯停用词 → 空列表。"""
        assert extract_keywords("") == []
        assert extract_keywords("的了是在和") == []

    def test_mixed_chinese_english(self):
        """中英文混合文本。"""
        result = extract_keywords("Python 尺码问题")
        assert len(result) >= 1

    def test_numbers_only(self):
        """纯数字 → 空列表。"""
        assert extract_keywords("12345") == []


# ============================================================
# R4-R6: BM25 打分
# ============================================================

class TestBM25Score:
    """BM25 是纯数学，不依赖 SQLite FTS5。直接测核心公式。"""

    def test_R4_high_score_when_query_matches(self):
        """查询词都在文档里 + 文档短 → 高分。"""
        query = ["尺码", "尺寸"]
        doc = ["尺码", "标准", "尺寸", "偏大"]
        avgdl = 4.0
        N = 100
        df_map = {"尺码": 5, "尺寸": 3}  # 都比较稀有

        score = bm25_score(query, doc, avgdl, N, df_map)
        assert score > 0

    def test_R5_low_score_when_df_high(self):
        """文档频率高（词常见）→ idf 低 → 分数低。"""
        query = ["尺码"]
        doc = ["尺码", "尺码", "尺码"]  # 词频高
        avgdl = 3.0
        N = 100
        df_map = {"尺码": 95}  # 几乎所有文档都有 → idf 极低

        score_common = bm25_score(query, doc, avgdl, N, df_map)
        df_map_rare = {"尺码": 5}  # 稀有
        score_rare = bm25_score(query, doc, avgdl, N, df_map_rare)

        assert score_rare > score_common  # 稀有词得分更高

    def test_R6_no_match_zero(self):
        """查询词完全不在文档里 → 0 分。"""
        query = ["尺码", "尺寸"]
        doc = ["价格", "优惠", "折扣"]
        avgdl = 3.0
        N = 100
        df_map = {"尺码": 5, "尺寸": 3}

        score = bm25_score(query, doc, avgdl, N, df_map)
        assert score == 0.0


# ============================================================
# R7-R9: Jaccard 相似度
# ============================================================

class TestJaccardSimilarity:
    def test_R7_identical_sets(self):
        assert jaccard_similarity({"a", "b", "c"}, {"a", "b", "c"}) == 1.0

    def test_R8_no_overlap(self):
        assert jaccard_similarity({"a", "b"}, {"c", "d"}) == 0.0

    def test_R9_partial_overlap(self):
        score = jaccard_similarity({"a", "b", "c"}, {"b", "c", "d", "e"})
        # 交集 {b,c}=2，并集 {a,b,c,d,e}=5 → 0.4
        assert score == pytest.approx(0.4)

    def test_empty_sets(self):
        assert jaccard_similarity(set(), set()) == 0.0  # 防除零
        assert jaccard_similarity({"a"}, set()) == 0.0
        assert jaccard_similarity(set(), {"a"}) == 0.0


# ============================================================
# R10-R11: 文本截断
# ============================================================

class TestTruncateSummary:
    def test_R10_long_text_truncated(self):
        long_text = "A" * 500
        result = truncate_summary(long_text, max_len=200)
        assert len(result) == 200
        assert result.endswith("...")  # 截断有省略号

    def test_R11_short_text_unchanged(self):
        short = "短文本不截断"
        result = truncate_summary(short, max_len=200)
        assert result == short  # 不变
        assert len(result) <= 200

    def test_exact_boundary(self):
        """刚好等于 max_len → 不截断。"""
        text = "A" * 200
        result = truncate_summary(text, max_len=200)
        assert len(result) == 200
        assert not result.endswith("...")


# ============================================================
# R12-R13: 排序去重截断
# ============================================================

class TestRankAndDedupe:
    def test_R12_per_run_dedupe(self):
        """同 run_id 的多个结论 → 每组只保留 top 1-2 条。"""
        candidates = [
            RAGRetrievalResult(
                session_id="ses_run_a", room_id="rm_001",
                theme_label="尺码", summary="", evidence_count=5, run_id="run_a_1",
                bm25_score=2.0, jaccard_score=0.8,
            ),
            RAGRetrievalResult(
                session_id="ses_run_a", room_id="rm_001",
                theme_label="价格", summary="", evidence_count=3, run_id="run_a_1",
                bm25_score=1.8, jaccard_score=0.5,
            ),
            RAGRetrievalResult(
                session_id="ses_run_a", room_id="rm_001",
                theme_label="发货", summary="", evidence_count=2, run_id="run_a_1",
                bm25_score=0.5, jaccard_score=0.1,
            ),
            # 另一个 run
            RAGRetrievalResult(
                session_id="ses_run_b", room_id="rm_001",
                theme_label="质量", summary="", evidence_count=10, run_id="run_b_1",
                bm25_score=1.5, jaccard_score=0.7,
            ),
        ]
        result = rank_and_dedupe(candidates, top_k=5, per_run_limit=2)

        # run_a_1 3 条 → 只保留 2 条（score 前 2）
        # run_b_1 1 条 → 全保留
        assert len(result) == 3
        # 排序后：run_a_1 第一条(2.0) > run_a_1 第二条(1.8) > run_b_1(1.5)
        assert result[0].run_id == "run_a_1"
        assert result[0].bm25_score == 2.0
        assert result[1].run_id == "run_a_1"
        assert result[1].bm25_score == 1.8
        assert result[2].run_id == "run_b_1"

    def test_R13_top_k_truncation(self):
        """超过 top_k → 截断。"""
        candidates = [
            RAGRetrievalResult(
                session_id=f"ses_{i}", room_id="rm_001",
                theme_label=f"主题{i}", summary="", evidence_count=1,
                run_id=f"run_{i}",
                bm25_score=float(10 - i), jaccard_score=0.5,
            )
            for i in range(10)
        ]
        result = rank_and_dedupe(candidates, top_k=5, per_run_limit=2)
        assert len(result) == 5
        # 分数递减
        for i in range(4):
            assert result[i].bm25_score >= result[i + 1].bm25_score

    def test_empty_candidates(self):
        assert rank_and_dedupe([], top_k=5) == []


# ============================================================
# R14: 空上下文构建
# ============================================================

class TestBuildEmptyRAGContext:
    def test_R14_structure(self):
        ctx = build_empty_rag_context()
        assert isinstance(ctx, RAGContext)
        assert len(ctx.items) == 0
        assert ctx.total_history_sessions == 0
        assert ctx.retrieval_latency_ms == 0.0


# ============================================================
# R15: 外部 Session key 检测
# ============================================================

class TestExternalKeyDetection:
    def test_R15_current_key_not_external(self):
        """属于当前快照的 key → 不是外部。"""
        assert external_key_detection("c000001", {"c000001", "c000002"}) is False

    def test_R15_legal_format_but_not_in_current(self):
        """格式合法但不在当前集合 → 外部 Session key。"""
        assert external_key_detection("c000099", {"c000001", "c000002"}) is True

    def test_R15_illegal_format(self):
        """格式非法的 key → 不标记为外部（让现有 FORMAT_INVALID 处理）。"""
        assert external_key_detection("abc", {"c000001"}) is False
        assert external_key_detection("x000001", {"c000001"}) is False
        assert external_key_detection("c123", {"c000001"}) is False

    def test_R15_empty_current_set(self):
        """当前集合为空 → 所有合法格式 key 都是外部。"""
        assert external_key_detection("c000001", set()) is True
