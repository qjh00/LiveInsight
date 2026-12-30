"""覆盖与空档、分块预览、超限阻断的领域层单元测试（DEV-07）。

这些函数都是纯函数：零框架依赖（只用 math / std Python），
零 I/O，零随机数；同输入永远同输出——天生适合单元测试。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import pytest

from liveinsight.domain.coverage import (
    BatchBoundary,
    ChunkPreview,
    GapInfo,
    OverLimitStatus,
    compute_gaps,
    chunk_preview,
    evaluate_over_limit,
)


# ============================================================
# 辅助：构造批次边界
# ============================================================

def _bb(batch_id: str, from_at: float, to_at: float, accepted: int = 10, source: str = "mock") -> BatchBoundary:
    return BatchBoundary(
        batch_id=batch_id, source_type=source,
        from_at=from_at, to_at=to_at, accepted_rows=accepted,
    )


# ============================================================
# GAP 计算：批次间 + 批次内
# ============================================================

class TestComputeGaps:
    # --- 无批次边界 → 无空档 ---
    def test_empty_batches_no_gaps(self):
        gaps = compute_gaps([])
        assert gaps == []

    def test_single_batch_no_gaps(self):
        gaps = compute_gaps([_bb("b1", 100.0, 200.0)])
        assert gaps == []

    # --- 批次间空档（同场两个批次不挨着） ---
    def test_two_batches_with_gap(self):
        # batch1 最后一条在 200，batch2 第一条在 800 → 差 600 秒
        gaps = compute_gaps([
            _bb("b1", 100.0, 200.0),
            _bb("b2", 800.0, 900.0),
        ])
        assert len(gaps) == 1
        g = gaps[0]
        assert g.kind == "batch_boundary"
        assert g.from_at == 200.0
        assert g.to_at == 800.0
        assert g.gap_seconds == pytest.approx(600.0)

    # --- 批次间紧挨着（差值 ≤ 阈值）不标记空档 ---
    def test_two_batches_adjacent_no_gap(self):
        gaps = compute_gaps([
            _bb("b1", 100.0, 200.0),
            _bb("b2", 201.0, 900.0),  # 差 1 秒
        ])
        assert gaps == []  # 默认阈值 300 秒，1 秒不算空档

    # --- 批次内空档（同一 batch 内相邻间隔超过阈值） ---
    def test_within_batch_gap(self):
        # 一个 batch 跨了 100→900，但中间有 100→700（600 秒间隔）
        # 通过把一个 batch 拆成两个同 batch_id 的边界模拟
        gaps = compute_gaps([
            _bb("b1", 100.0, 200.0),  # 同 batch
            _bb("b1", 800.0, 900.0),  # 同一 batch 内空档
        ])
        # kind="within_batch_gap"
        assert len(gaps) == 1
        assert gaps[0].kind == "within_batch_gap"

    # --- 阈值可配置 ---
    def test_custom_threshold(self):
        # 默认阈值 300 秒 → 200 秒不算空档
        gaps = compute_gaps([
            _bb("b1", 100.0, 200.0),
            _bb("b2", 350.0, 500.0),  # 差 150 秒
        ])
        assert gaps == []  # 默认 300 秒阈值

        # 阈值改成 100 秒 → 150 秒算空档
        gaps = compute_gaps([
            _bb("b1", 100.0, 200.0),
            _bb("b2", 350.0, 500.0),
        ], gap_threshold_seconds=100)
        assert len(gaps) == 1
        assert gaps[0].gap_seconds == pytest.approx(150.0)

    # --- 多批次多个空档按时间排序 ---
    def test_multiple_gaps_sorted(self):
        gaps = compute_gaps([
            _bb("b1", 100.0, 200.0),
            _bb("b2", 1000.0, 1100.0),   # 空档 A：200→1000（800 秒）
            _bb("b3", 1500.0, 1600.0),   # 空档 B：1100→1500（400 秒）
        ])
        assert len(gaps) == 2
        # 按时间升序
        assert gaps[0].from_at == 200.0
        assert gaps[1].from_at == 1100.0
        # 时长
        assert gaps[0].gap_seconds == pytest.approx(800.0)
        assert gaps[1].gap_seconds == pytest.approx(400.0)

    # --- 时间完全重叠不产生空档 ---
    def test_overlapping_batches_no_gap(self):
        gaps = compute_gaps([
            _bb("b1", 100.0, 500.0),
            _bb("b2", 300.0, 600.0),  # 部分重叠
        ])
        # 重叠段不产生空档；批次边界空档从 b1.to_at=500 到 b2.to_at=600 ？不对
        # 应该是 b1.to_at=500 到 b2.from_at=300，但 from_at ≤ to_at 时间隔为负 → 跳过
        # 批次间空档只看前一批 to_at 到后一批 from_at；若 from_at ≤ to_at 则间隔 ≤ 0，跳过
        assert gaps == []


# ============================================================
# 分块预览
# ============================================================

class TestChunkPreview:
    def test_zero_count_no_chunks(self):
        cp = chunk_preview(0)
        assert cp.estimated_chunks == 0
        assert cp.within_limit is True
        assert cp.over_chunk_max is False

    def test_one_count_one_chunk(self):
        cp = chunk_preview(1)
        assert cp.estimated_chunks == 1
        assert cp.within_limit is True

    def test_at_target_exact_one_chunk(self):
        cp = chunk_preview(1000)
        assert cp.estimated_chunks == 1

    def test_at_target_plus_one_two_chunks(self):
        cp = chunk_preview(1001)
        assert cp.estimated_chunks == 2

    def test_5000_exact_five_chunks(self):
        cp = chunk_preview(5000)
        assert cp.estimated_chunks == 5
        assert cp.within_limit is True
        assert cp.over_chunk_max is False

    def test_5001_over_limit(self):
        cp = chunk_preview(5001)
        assert cp.estimated_chunks == 6  # ceil(5001/1000)
        assert cp.within_limit is False

    def test_20001_over_chunk_max(self):
        # 20001 / 1000 = 20.001 → ceil=21 → 超过 chunk_max=20
        cp = chunk_preview(20001)
        assert cp.estimated_chunks == 21
        assert cp.within_limit is False
        assert cp.over_chunk_max is True

    def test_exactly_20000_20_chunks_ok(self):
        cp = chunk_preview(20000)
        assert cp.estimated_chunks == 20
        assert cp.over_chunk_max is False

    def test_custom_target(self):
        cp = chunk_preview(5000, target=500)
        assert cp.estimated_chunks == 10


# ============================================================
# 超限阻断（BR-022）
# ============================================================

class TestEvaluateOverLimit:
    def test_exactly_5000_not_blocked(self):
        status = evaluate_over_limit(5000)
        assert status.blocked is False
        assert status.reason is None

    def test_5001_blocked(self):
        status = evaluate_over_limit(5001)
        assert status.blocked is True
        assert status.reason is not None
        assert "5,000" in status.reason

    def test_zero_not_blocked(self):
        status = evaluate_over_limit(0)
        assert status.blocked is False

    def test_custom_max(self):
        status = evaluate_over_limit(100, max_allowed=50)
        assert status.blocked is True
        assert status.max_allowed == 50

    def test_equals_custom_max_not_blocked(self):
        status = evaluate_over_limit(50, max_allowed=50)
        assert status.blocked is False
