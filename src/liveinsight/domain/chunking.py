"""分块规划（domain 层纯函数）。

确定性分块算法：
  1. 输入：total_comments + target + cap + max_chunks
  2. chunk_count = max(1, ceil(total / target))
  3. chunk_size = ceil(total / chunk_count)
  4. 验证：chunk_count ≤ max_chunks；chunk_size ≤ cap
  5. ranges：连续 [start, end)，不重叠，覆盖全部

stable sort 约定：上游（SnapshotRepository.get_comments_dicts）返回数据必须先按
occurred_at ASC，再按 selection_key ASC 稳定排序；本模块**假设**这已满足，不额外排序。
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import List, Tuple


# 默认参数（与 config.py 一致，但 chunking 是 domain 纯函数，不依赖 Settings）
CHUNK_TARGET_DEFAULT = 1000       # 每块目标容量
CHUNK_CAP_DEFAULT = 1200          # 单块硬上限
CHUNK_MAX_COUNT_DEFAULT = 20       # 块数上限（EXC-022）


# ============================================================
# 异常
# ============================================================

class ChunkPlanError(Exception):
    """分块规划异常基类。"""


class ChunkPlanExceedsLimitError(ChunkPlanError):
    """chunk_count > max_chunks（EXC-022）。"""

    def __init__(self, total: int, chunk_count: int, max_chunks: int) -> None:
        self.total = total
        self.chunk_count = chunk_count
        self.max_chunks = max_chunks
        super().__init__(
            f"评论共 {total} 条 → 需要 {chunk_count} 块，但块数上限 {max_chunks}。"
            f"请缩小时间范围或显式采样。"
        )


class ChunkPlanTooLargeError(ChunkPlanError):
    """单块 chunk_size > cap。"""

    def __init__(self, total: int, chunk_size: int, cap: int) -> None:
        self.total = total
        self.chunk_size = chunk_size
        self.cap = cap
        super().__init__(
            f"total={total} 条评论 → chunk_size={chunk_size} 超过单块 cap={cap}。"
            f"请增大 target 或检查数据是否异常。"
        )


# ============================================================
# ChunkPlan frozen dataclass
# ============================================================

@dataclass(frozen=True)
class ChunkPlan:
    """分块规划结果（只读，不被修改）。"""
    total: int
    target: int
    cap: int
    max_chunks: int
    chunk_count: int
    chunk_size: int
    ranges: List[Tuple[int, int]]  # [(start, end), ...] 左闭右开

    # 便捷属性
    def chunk_no(self, index: int) -> Tuple[int, int]:
        """第 index 块的 (start, end)（0-based）。"""
        return self.ranges[index]


# ============================================================
# 核心函数
# ============================================================

def chunk_plan(
    total_comments: int,
    target: int = CHUNK_TARGET_DEFAULT,
    cap: int = CHUNK_CAP_DEFAULT,
    max_chunks: int = CHUNK_MAX_COUNT_DEFAULT,
) -> ChunkPlan:
    """确定性分块规划。

    边界处理：
      - total ≤ 0 → 1 块，ranges=[(0,0)]
      - chunk_count > max_chunks → 阻断（EXC-022）
      - chunk_size > cap → 阻断（不自动调整 target，因为开发计划明确写"超过 20 块返回 CHUNK_PLAN_EXCEEDS_LIMIT"，cap 是硬上限）
    """
    # 空数据
    if total_comments <= 0:
        return ChunkPlan(
            total=0,
            target=target,
            cap=cap,
            max_chunks=max_chunks,
            chunk_count=1,
            chunk_size=0,
            ranges=[(0, 0)],
        )

    # 1. 计算 chunk_count
    chunk_count = max(1, math.ceil(total_comments / target))

    # 2. 块数上限
    if chunk_count > max_chunks:
        raise ChunkPlanExceedsLimitError(total_comments, chunk_count, max_chunks)

    # 3. 计算 chunk_size
    chunk_size = math.ceil(total_comments / chunk_count)

    # 4. 单块硬上限
    if chunk_size > cap:
        raise ChunkPlanTooLargeError(total_comments, chunk_size, cap)

    # 5. 生成 ranges（左闭右开 [start, end)）
    ranges: List[Tuple[int, int]] = []
    for i in range(chunk_count):
        start = i * chunk_size
        end = min(start + chunk_size, total_comments)
        ranges.append((start, end))

    return ChunkPlan(
        total=total_comments,
        target=target,
        cap=cap,
        max_chunks=max_chunks,
        chunk_count=chunk_count,
        chunk_size=chunk_size,
        ranges=ranges,
    )
