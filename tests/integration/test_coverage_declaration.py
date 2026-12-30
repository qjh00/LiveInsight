"""DEV-12 覆盖声明集成测试（coverage.py 扩展部分）。

覆盖 C1-C10：
  C1  5000 条，单来源，无空档 → 全部分块参与、未采样、未截断
  C2  模拟数据 → source_types=["mock"]，声明含"模拟数据"
  C3  CSV 导入 → source_types=["csv_upload"]，声明含"CSV 导入"
  C4  有 2 个批次间隔 > 300 秒 → gap_count=2
  C5  chunk_plan.chunk_count=5 → CoverageDeclaration.chunk_count=5
  C6  analyzed_count=5000, total_in_range=5000 → 声明含"未截断"
  C7  analyzed_count=4800, truncated=200 → 声明含"已截断"
  C8  sampling_policy="random_1000" → 声明含"已采样"
  C9  混合来源 → source_types 排序后
  C10 覆盖声明数字与快照一致；模型给的数字被忽略

测试**不依赖** application 层，只测 domain/coverage.py 里的 build_coverage_declaration。
"""
from __future__ import annotations

import pytest

from liveinsight.domain.chunking import ChunkPlan
from liveinsight.domain.coverage import (
    BatchBoundary,
    build_coverage_declaration,
)


# ============================================================
# 工具：构造 ChunkPlan
# ============================================================

def _chunk_plan(count: int) -> ChunkPlan:
    """快速构造一个分块规划（ranges 不关心，build_coverage_declaration 只需要 chunk_count）。"""
    if count <= 0:
        return ChunkPlan(
            total=0, target=1000, cap=1200, max_chunks=20,
            chunk_count=1, chunk_size=0, ranges=[(0, 0)],
        )
    chunk_count = max(1, -(-count // 1000))  # ceil(count / 1000)
    ranges = [(i * 1000, min((i + 1) * 1000, count)) for i in range(chunk_count)]
    return ChunkPlan(
        total=count, target=1000, cap=1200, max_chunks=20,
        chunk_count=chunk_count, chunk_size=-(-count // chunk_count),
        ranges=ranges,
    )


def _batch_boundaries(batches: list[tuple[float, float, str, int]]) -> list[BatchBoundary]:
    """构造批次边界列表。"""
    return [
        BatchBoundary(
            batch_id=f"b{i+1}",
            source_type=source,
            from_at=start,
            to_at=end,
            accepted_rows=rows,
        )
        for i, (start, end, source, rows) in enumerate(batches)
    ]


# ============================================================
# C1-C10 核心测试
# ============================================================

class TestCoverageDeclaration:
    """覆盖声明构建测试。"""

    # ---------- C1 ----------
    def test_C1_5000_all_source_no_gap(self):
        """5000 条单来源无空档 → "全部分块参与、未采样、未截断"。"""
        meta = {
            "analyzed_count": 5000,
            "total_in_range": 5000,
            "from_at": 1000000.0,
            "to_at": 1005000.0,
            "truncated": 0,
            "sampling_policy": "none",
        }
        plan = _chunk_plan(5000)  # chunk_count=5
        boundaries = _batch_boundaries([
            (1000000.0, 1005000.0, "csv_upload", 5000),
        ])

        cov = build_coverage_declaration(
            snapshot_meta=meta,
            chunk_plan=plan,
            batch_boundaries=boundaries,
        )

        assert cov.analyzed_count == 5000
        assert cov.total_in_range == 5000
        assert cov.chunk_count == 5
        assert cov.sampling is False
        assert cov.truncated == 0
        assert cov.gap_count == 0
        # 关键字段存在性
        assert any("分块" in d for d in cov.declarations)
        assert any("未采样" in d for d in cov.declarations)
        assert any("未截断" in d for d in cov.declarations)
        # 不能有"完整无遗漏"或类似夸大措辞
        assert not any("完整无遗漏" in d for d in cov.declarations)

    # ---------- C2 ----------
    def test_C2_mock_source(self):
        """模拟数据 → source_types=["mock"]。"""
        meta = {
            "analyzed_count": 60,
            "total_in_range": 60,
            "from_at": 1000.0,
            "to_at": 1260.0,
            "truncated": 0,
            "sampling_policy": "none",
        }
        plan = _chunk_plan(60)  # chunk_count=1
        boundaries = _batch_boundaries([
            (1000.0, 1260.0, "mock", 60),
        ])

        cov = build_coverage_declaration(meta, plan, boundaries)

        assert cov.source_types == ["mock"]
        # 声明里必须含来源
        source_texts = [d for d in cov.declarations if "来源" in d or "模拟" in d]
        assert len(source_texts) >= 1

    # ---------- C3 ----------
    def test_C3_csv_upload_source(self):
        """CSV 导入 → source_types=["csv_upload"]。"""
        meta = {
            "analyzed_count": 100, "total_in_range": 100,
            "from_at": 1000.0, "to_at": 2000.0,
            "truncated": 0, "sampling_policy": "none",
        }
        plan = _chunk_plan(100)
        boundaries = _batch_boundaries([
            (1000.0, 2000.0, "csv_upload", 100),
        ])

        cov = build_coverage_declaration(meta, plan, boundaries)
        assert cov.source_types == ["csv_upload"]
        assert any("CSV" in d or "csv" in d.lower() for d in cov.declarations)

    # ---------- C4 ----------
    def test_C4_two_batches_with_gap(self):
        """两个批次间隔 > 300 秒 → gap_count=1。"""
        meta = {
            "analyzed_count": 200, "total_in_range": 200,
            "from_at": 1000.0, "to_at": 5000.0,  # 覆盖整个区间
            "truncated": 0, "sampling_policy": "none",
        }
        plan = _chunk_plan(200)
        # 批次 1 在 1000-1500，批次 2 在 3000-5000 → 间隔 1500 秒 > 300
        boundaries = _batch_boundaries([
            (1000.0, 1500.0, "csv_upload", 100),
            (3000.0, 5000.0, "csv_upload", 100),
        ])

        cov = build_coverage_declaration(meta, plan, boundaries)
        assert cov.gap_count == 1
        # 不能写"完整无遗漏"
        assert not any("完整无遗漏" in d or "完整历史" in d for d in cov.declarations)

    # ---------- C5 ----------
    def test_C5_chunk_count_from_plan(self):
        """chunk_count 必须从 chunk_plan 取，不相信模型。"""
        meta = {
            "analyzed_count": 5000, "total_in_range": 5000,
            "from_at": 1000.0, "to_at": 10000.0,
            "truncated": 0, "sampling_policy": "none",
        }
        plan = _chunk_plan(5000)  # chunk_count=5
        boundaries = _batch_boundaries([
            (1000.0, 10000.0, "csv_upload", 5000),
        ])

        cov = build_coverage_declaration(meta, plan, boundaries)
        assert cov.chunk_count == 5

    # ---------- C6 ----------
    def test_C6_full_participation_not_truncated(self):
        """analyzed_count == total_in_range, truncated == 0 → "未截断"。"""
        meta = {
            "analyzed_count": 3000, "total_in_range": 3000,
            "from_at": 1000.0, "to_at": 5000.0,
            "truncated": 0, "sampling_policy": "none",
        }
        plan = _chunk_plan(3000)
        boundaries = _batch_boundaries([
            (1000.0, 5000.0, "csv_upload", 3000),
        ])

        cov = build_coverage_declaration(meta, plan, boundaries)
        assert cov.truncated == 0
        assert cov.sampling is False
        assert any("未截断" in d for d in cov.declarations)
        assert any("全部分块" in d or "全部参与" in d for d in cov.declarations)

    # ---------- C7 ----------
    def test_C7_truncated_200(self):
        """truncated > 0 → "已截断 200 条"。"""
        meta = {
            "analyzed_count": 4800, "total_in_range": 5000,
            "from_at": 1000.0, "to_at": 5000.0,
            "truncated": 200, "sampling_policy": "none",
        }
        plan = _chunk_plan(4800)
        boundaries = _batch_boundaries([
            (1000.0, 5000.0, "csv_upload", 4800),
        ])

        cov = build_coverage_declaration(meta, plan, boundaries)
        assert cov.truncated == 200
        # 声明里要明确说截断数量
        truncated_texts = [d for d in cov.declarations if "截断" in d]
        assert len(truncated_texts) >= 1
        assert "200" in truncated_texts[0]

    # ---------- C8 ----------
    def test_C8_sampling_enabled(self):
        """sampling_policy != "none" → "已采样"。"""
        meta = {
            "analyzed_count": 1000, "total_in_range": 10000,
            "from_at": 1000.0, "to_at": 5000.0,
            "truncated": 0, "sampling_policy": "random_1000",
        }
        plan = _chunk_plan(1000)
        boundaries = _batch_boundaries([
            (1000.0, 5000.0, "csv_upload", 1000),
        ])

        cov = build_coverage_declaration(meta, plan, boundaries)
        assert cov.sampling is True
        assert cov.sampling_policy == "random_1000"
        assert any("采样" in d for d in cov.declarations)

    # ---------- C9 ----------
    def test_C9_mixed_source_types_sorted(self):
        """混合来源 → source_types 排序后。"""
        meta = {
            "analyzed_count": 500, "total_in_range": 500,
            "from_at": 1000.0, "to_at": 5000.0,
            "truncated": 0, "sampling_policy": "none",
        }
        plan = _chunk_plan(500)
        boundaries = _batch_boundaries([
            (1000.0, 3000.0, "mock", 200),
            (3000.0, 5000.0, "csv_upload", 300),
        ])

        cov = build_coverage_declaration(meta, plan, boundaries)
        assert cov.source_types == ["csv_upload", "mock"]  # 排序后

    # ---------- C10 ----------
    def test_C10_numbers_from_not_model(self):
        """覆盖声明数字必须全部来自快照元数据，模型给的数字即使错误也不采用。

        验证：即使我们传入的 meta 里数字和 chunk_plan 一致，覆盖声明字段也一致。
        不传任何模型数字输入（build_coverage_declaration 根本不接收 model 输出参数）。
        """
        meta = {
            "analyzed_count": 4200,
            "total_in_range": 4200,
            "from_at": 1111.0,
            "to_at": 9999.0,
            "truncated": 0,
            "sampling_policy": "none",
        }
        plan = _chunk_plan(4200)
        boundaries = _batch_boundaries([
            (1111.0, 9999.0, "csv_upload", 4200),
        ])

        cov = build_coverage_declaration(meta, plan, boundaries)
        # 数字必须精确等于 meta 里的值
        assert cov.analyzed_count == 4200
        assert cov.total_in_range == 4200
        assert cov.range_from == 1111.0
        assert cov.range_to == 9999.0
        # chunk_count 来自 chunk_plan（不是 meta）
        assert cov.chunk_count == plan.chunk_count


# ============================================================
# 空数据 / 边界情况
# ============================================================

class TestCoverageEdgeCases:
    def test_empty_snapshot(self):
        """analyzed_count=0 → 跳过声明中的块数。"""
        meta = {
            "analyzed_count": 0,
            "total_in_range": 0,
            "from_at": None,
            "to_at": None,
            "truncated": 0,
            "sampling_policy": "none",
        }
        plan = _chunk_plan(0)
        cov = build_coverage_declaration(meta, plan, [])

        assert cov.analyzed_count == 0
        assert cov.total_in_range == 0
        assert cov.chunk_count == 0  # 空快照时块数应为 0
        # 声明里不该有"全部分块参与"（因为根本没有块）
        assert not any("全部分块" in d for d in cov.declarations)

    def test_chunk_plan_none(self):
        """chunk_plan=None → chunk_count=0。"""
        meta = {
            "analyzed_count": 100,
            "total_in_range": 100,
            "from_at": 1000.0,
            "to_at": 2000.0,
            "truncated": 0,
            "sampling_policy": "none",
        }
        cov = build_coverage_declaration(meta, None, [])
        assert cov.chunk_count == 0

    def test_no_boundaries_no_gap(self):
        """无批次边界 → gap_count=0。"""
        meta = {
            "analyzed_count": 100, "total_in_range": 100,
            "from_at": 1000.0, "to_at": 2000.0,
            "truncated": 0, "sampling_policy": "none",
        }
        plan = _chunk_plan(100)
        cov = build_coverage_declaration(meta, plan, [])
        assert cov.gap_count == 0
        # 声明必须包含"范围内未发现已知空档"类措辞
        assert any("未发现已知空档" in d for d in cov.declarations)

    def test_coverage_declaration_is_frozen(self):
        """CoverageDeclaration 必须是 frozen dataclass（不可变）。"""
        meta = {
            "analyzed_count": 100, "total_in_range": 100,
            "from_at": 1000.0, "to_at": 2000.0,
            "truncated": 0, "sampling_policy": "none",
        }
        plan = _chunk_plan(100)
        cov = build_coverage_declaration(meta, plan, [])

        with pytest.raises(Exception):
            cov.analyzed_count = 999  # type: ignore[misc]
