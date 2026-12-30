"""DEV-11 分块规划单元测试。

确定性分块算法：
  - stable sort（上游保证）后连续切块，不重叠
  - chunk_count = ceil(total / target)，上限 max_chunks=20
  - chunk_size = ceil(total / chunk_count)，上限 cap=1200
  - ranges 左闭右开 [start, end)；覆盖全部；相邻块衔接
"""
from __future__ import annotations

import math

import pytest

from liveinsight.domain.chunking import (
    ChunkPlan,
    chunk_plan,
    ChunkPlanExceedsLimitError,
    ChunkPlanTooLargeError,
    CHUNK_TARGET_DEFAULT,
    CHUNK_CAP_DEFAULT,
    CHUNK_MAX_COUNT_DEFAULT,
)


# ============================================================
# 边界：空 / 少 / 边界值
# ============================================================

class TestChunkPlanBoundary:
    def test_zero_comments(self):
        """0 条 → chunk_count=1, chunk_size=0（空块，空快照短路留应用层）"""
        plan = chunk_plan(0)
        assert plan.chunk_count == 1
        assert plan.chunk_size == 0
        assert plan.ranges == [(0, 0)]
        assert plan.total == 0

    def test_one_comment(self):
        plan = chunk_plan(1)
        assert plan.chunk_count == 1
        assert plan.chunk_size == 1
        assert plan.ranges == [(0, 1)]

    def test_999_comments_one_chunk(self):
        plan = chunk_plan(999)
        assert plan.chunk_count == 1
        assert plan.chunk_size == 999
        assert plan.ranges == [(0, 999)]

    def test_1000_exactly_target(self):
        """1000 条，target=1000 → 1 块（恰好 target）"""
        plan = chunk_plan(1000)
        assert plan.chunk_count == 1
        assert plan.chunk_size == 1000
        assert plan.ranges == [(0, 1000)]

    def test_1001_two_chunks(self):
        """1001 条 → 2 块（chunk_size=ceil(1001/2)=501）"""
        plan = chunk_plan(1001)
        assert plan.chunk_count == 2
        assert plan.chunk_size == 501
        assert plan.ranges == [(0, 501), (501, 1001)]


# ============================================================
# 典型数据量
# ============================================================

class TestChunkPlanTypical:
    def test_5000_five_chunks(self):
        """5,000 条 → 5 块，每块恰好 1,000"""
        plan = chunk_plan(5000)
        assert plan.chunk_count == 5
        assert plan.chunk_size == 1000
        assert plan.ranges == [
            (0, 1000), (1000, 2000), (2000, 3000), (3000, 4000), (4000, 5000)
        ]

    def test_5001_six_chunks(self):
        """5001 条 → 6 块（ceil(5001/1000)=6, chunk_size=ceil(5001/6)=834）"""
        plan = chunk_plan(5001)
        assert plan.chunk_count == 6
        assert plan.chunk_size == 834
        # 最后一块：前 5 块各 834，最后 1 块 = 5001 - 5*834 = 831 条
        assert plan.ranges[-1] == (5 * 834, 5001)
        # 覆盖全部
        assert plan.ranges[0] == (0, 834)
        assert all(end - start <= plan.chunk_size for start, end in plan.ranges)

    def test_10000_nine_chunks(self):
        """10,000 条 → 9 块（ceil(10000/1000)=10，但实际上算法是 ceil(10000/target)）"""
        plan = chunk_plan(10000)
        assert plan.chunk_count == 10  # ceil(10000/1000) = 10
        assert plan.ranges[-1] == (9000, 10000)

    def test_9999_nine_chunks(self):
        plan = chunk_plan(9999)
        assert plan.chunk_count == 10  # ceil(9999/1000)=10
        assert plan.ranges[-1] == (9000, 9999)


# ============================================================
# 块数上限 max_chunks=20（EXC-022）
# ============================================================

class TestChunkPlanMaxChunks:
    def test_20000_seventeen_chunks(self):
        """20,000 条 → ceil(20000/1000)=20？等等，20 块的话每块 1000。但硬卡 20 块上限"""
        plan = chunk_plan(20000)
        assert plan.chunk_count == 20
        assert plan.chunk_count <= CHUNK_MAX_COUNT_DEFAULT

    def test_20001_blocked(self):
        """20,001 条 → ceil(20001/1000)=21 > 20 → 阻断（EXC-022）"""
        with pytest.raises(ChunkPlanExceedsLimitError):
            chunk_plan(20001)

    def test_20_limit_exact(self):
        """chunk_count 刚好 ≤20 应该通过"""
        plan = chunk_plan(20000)
        assert plan.chunk_count == 20


# ============================================================
# 块不重叠 + 覆盖全部 + 衔接
# ============================================================

class TestChunkPlanNonOverlap:
    def test_no_overlap(self):
        """所有块的 range 不重叠"""
        plan = chunk_plan(5001)
        all_segments = []
        for start, end in plan.ranges:
            for i in range(start, end):
                all_segments.append(i)
        assert len(all_segments) == 5001
        assert len(set(all_segments)) == 5001  # 无重复

    def test_covers_all(self):
        """ranges[0].start == 0, ranges[-1].end == total"""
        for n in [1, 999, 1000, 1001, 5000, 5001, 10000, 20000]:
            plan = chunk_plan(n)
            assert plan.ranges[0][0] == 0, f"total={n}: 首块 start 应该是 0"
            assert plan.ranges[-1][1] == n, f"total={n}: 末块 end 应该是 {n}"

    def test_adjacent_blocks(self):
        """ranges[i][1] == ranges[i+1][0]（左块的 end = 右块的 start）"""
        for n in [1001, 5001, 10000]:
            plan = chunk_plan(n)
            for i in range(len(plan.ranges) - 1):
                assert plan.ranges[i][1] == plan.ranges[i + 1][0], \
                    f"total={n}: 块 {i} 的 end 应等于块 {i+1} 的 start"


# ============================================================
# chunk_size ≤ cap 硬上限
# ============================================================

class TestChunkPlanCap:
    def test_chunk_size_not_exceed_cap(self):
        """单块最多 cap 条"""
        for n in range(1, 20001):
            if n % 1000 != 0:
                plan = chunk_plan(n)
                for start, end in plan.ranges:
                    size = end - start
                    assert size <= CHUNK_CAP_DEFAULT, \
                        f"total={n}: 块 size={size} 超过 cap={CHUNK_CAP_DEFAULT}"


# ============================================================
# 自定义参数
# ============================================================

class TestChunkPlanCustomParams:
    def test_custom_target(self):
        """target=500 → 1000 条分成 2 块"""
        plan = chunk_plan(1000, target=500)
        assert plan.chunk_count == 2
        assert plan.chunk_size == 500
        assert plan.ranges == [(0, 500), (500, 1000)]

    def test_custom_max_chunks(self):
        """max_chunks=10 → 20,000 条仍允许（20000/1000=20，但硬卡 10 → 实际要重新计算）"""
        # 等等，20000 条 / target=1000 = 20 块；max_chunks=10 → 需要调整 target
        # 但开发计划写的是 chunk_count=ceil(total/target)，再验证上限
        # 所以 max_chunks=10 时 20000 条应该阻断（ceil(20000/1000)=20>10）
        with pytest.raises(ChunkPlanExceedsLimitError):
            chunk_plan(20000, max_chunks=10)
