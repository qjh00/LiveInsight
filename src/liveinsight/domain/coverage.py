"""覆盖声明（确定性部分）、空档计算、分块预览、超限阻断的纯函数。

本模块只做**确定性计算**——不依赖模型、不访问数据库、不调 HTTP。
覆盖声明的"来源类型、采样、截断"由上层（application）注入；
这里只负责：空档（BR-026）、分块预览、超 5,000 阻断（BR-022）、
结构化覆盖声明构建（FR-COV-001 / BR-004）。

所有数字**只从传入参数取**——不相信模型输出的任何数字字段。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    # 仅类型提示时 import，避免 chunking.py 反向依赖
    from liveinsight.domain.chunking import ChunkPlan


# ------------------------------------------------------------
# 常量（顶部集中；阈值可配，写死默认值，用户确认前不轻易动）
# ------------------------------------------------------------

DEFAULT_GAP_THRESHOLD_SECONDS = 300   # BR-026：批次内相邻间隔 > 5 分钟算空档
DEFAULT_CHUNK_TARGET = 1000           # 每块目标评论数
DEFAULT_CHUNK_MAX = 20                # 最多分 20 块（架构 §7.5）
DEFAULT_MAX_ALLOWED = 5000            # BR-022：单次分析上限


# ------------------------------------------------------------
# 数据结构（全部 frozen dataclass，不可变；天然适合缓存 / 测试）
# ------------------------------------------------------------

@dataclass(frozen=True)
class BatchBoundary:
    """一个导入批次的时间边界 + 来源类型。"""
    batch_id: str
    source_type: str
    from_at: float
    to_at: float
    accepted_rows: int


@dataclass(frozen=True)
class GapInfo:
    """一个空档。

    kind 取值：
      - "batch_boundary"：不同 batch 之间的空档（批次间默认空档）
      - "within_batch_gap"：同一 batch 内，相邻两条评论间隔超阈值
    """
    from_at: float
    to_at: float
    gap_seconds: float
    kind: str
    batch_id: str | None = None


@dataclass(frozen=True)
class ChunkPreview:
    """分块预览（不真分块，只是估算）。"""
    target_chunk_size: int
    estimated_chunks: int
    within_limit: bool          # count ≤ 5000
    over_chunk_max: bool        # estimated_chunks > 20


@dataclass(frozen=True)
class OverLimitStatus:
    """超 5,000 条阻断状态。"""
    blocked: bool
    max_allowed: int
    reason: str | None = None
    suggestion: str | None = None


# ------------------------------------------------------------
# 核心函数
# ------------------------------------------------------------

def compute_gaps(
    batches: list[BatchBoundary],
    gap_threshold_seconds: float = DEFAULT_GAP_THRESHOLD_SECONDS,
) -> list[GapInfo]:
    """计算空档列表。

    规则：
      1. 相邻两个批次（无论同 batch 还是不同），若前一批 to_at < 后一批 from_at，
         且间隔 > gap_threshold_seconds → 标记空档。
      2. 跨 batch 的空档 kind="batch_boundary"
         同 batch 的空档 kind="within_batch_gap"（批次内相邻间隔）
      3. 按 from_at 升序返回。

    注意：批次按 from_at 排序后再计算。
    """
    if len(batches) < 2:
        return []

    sorted_batches = sorted(batches, key=lambda b: (b.from_at, b.to_at))

    gaps: list[GapInfo] = []
    for prev, curr in zip(sorted_batches, sorted_batches[1:]):
        # 前一批 to_at 到后一批 from_at 的间隔
        gap_start = prev.to_at
        gap_end = curr.from_at
        gap_seconds = gap_end - gap_start

        # 重叠或间隔 ≤ 阈值 → 不算空档
        if gap_seconds <= gap_threshold_seconds:
            continue

        kind = "within_batch_gap" if prev.batch_id == curr.batch_id else "batch_boundary"
        gaps.append(GapInfo(
            from_at=gap_start,
            to_at=gap_end,
            gap_seconds=gap_seconds,
            kind=kind,
            batch_id=curr.batch_id if kind == "within_batch_gap" else None,
        ))

    return gaps


def chunk_preview(
    count: int,
    target: int = DEFAULT_CHUNK_TARGET,
    chunk_max: int = DEFAULT_CHUNK_MAX,
    max_allowed: int = DEFAULT_MAX_ALLOWED,
) -> ChunkPreview:
    """估算分块数（不真分块）。"""
    if count <= 0:
        return ChunkPreview(
            target_chunk_size=target, estimated_chunks=0,
            within_limit=True, over_chunk_max=False,
        )

    estimated = math.ceil(count / target)
    within_limit = count <= max_allowed
    over_chunk_max = estimated > chunk_max

    return ChunkPreview(
        target_chunk_size=target,
        estimated_chunks=estimated,
        within_limit=within_limit,
        over_chunk_max=over_chunk_max,
    )


def evaluate_over_limit(
    count: int,
    max_allowed: int = DEFAULT_MAX_ALLOWED,
) -> OverLimitStatus:
    """判断是否超限。"""
    if count <= max_allowed:
        return OverLimitStatus(
            blocked=False, max_allowed=max_allowed,
            reason=None, suggestion=None,
        )
    return OverLimitStatus(
        blocked=True,
        max_allowed=max_allowed,
        reason=(
            f"范围内共有 {count} 条评论，超过单次分析上限 {max_allowed:,} 条；"
            f"请缩小时间范围或显式选择采样"
        ),
        suggestion="缩小时间范围",
    )


# ------------------------------------------------------------
# CoverageDeclaration（FR-COV-001 / BR-004）
# ------------------------------------------------------------

@dataclass(frozen=True)
class CoverageDeclaration:
    """结构化覆盖声明（只读不可变；单一数据源）。

    所有字段**只从传入的 snapshot_meta、chunk_plan、batch_boundaries 计算**——
    不相信模型输出的任何数字字段。

    字段说明：
      range_from / range_to     分析时间范围（epoch 秒，可能为 None）
      total_in_range            时间范围内的评论总数（快照创建时的真实计数）
      analyzed_count            本次实际参与分析的评论数（≤ total_in_range）
      chunk_count               分块数（来自 ChunkPlan.chunk_count；0 表示空快照或无分块）
      sampling                  是否启用采样（sampling_policy != "none"）
      sampling_policy           采样策略描述（"none" 或具体策略）
      truncated                 截断评论数（= total_in_range - analyzed_count，无截断为 0）
      gap_count                 已知空档数（来自 compute_gaps）
      gap_summary               空档描述（人类可读）
      source_types              参与批次的来源类型（排序后）
      declarations              可读声明行列表（给前端和报告直接渲染）
    """
    range_from: float | None
    range_to: float | None
    total_in_range: int
    analyzed_count: int
    chunk_count: int
    sampling: bool
    sampling_policy: str
    truncated: int
    gap_count: int
    gap_summary: str
    source_types: list[str]
    declarations: list[str]


def build_coverage_declaration(
    snapshot_meta: dict,
    chunk_plan: "ChunkPlan | None",
    batch_boundaries: list[BatchBoundary],
    gap_threshold_seconds: float = DEFAULT_GAP_THRESHOLD_SECONDS,
) -> CoverageDeclaration:
    """构建结构化覆盖声明。

    所有数字只从 snapshot_meta / chunk_plan / batch_boundaries 取。

    参数：
      - snapshot_meta: 快照元数据 dict，预期字段：
          analyzed_count: int
          total_in_range: int
          from_at: float | None
          to_at: float | None
          truncated: int
          sampling_policy: str
      - chunk_plan: ChunkPlan 对象或 None（None → chunk_count=0）
      - batch_boundaries: 批次边界列表（用于计算空档 + 提取来源类型）
      - gap_threshold_seconds: 空档阈值（默认 300 秒）

    返回 CoverageDeclaration frozen dataclass。
    """
    # 1. 从 snapshot_meta 取数字（唯一数据源）
    analyzed_count = int(snapshot_meta.get("analyzed_count", 0))
    total_in_range = int(snapshot_meta.get("total_in_range", analyzed_count))
    range_from = snapshot_meta.get("from_at")
    range_to = snapshot_meta.get("to_at")
    truncated = int(snapshot_meta.get("truncated", 0))
    sampling_policy = str(snapshot_meta.get("sampling_policy", "none"))

    # 2. chunk_count 来自 chunk_plan（不来自 meta，也不来自模型）
    if chunk_plan is not None and analyzed_count > 0:
        chunk_count = chunk_plan.chunk_count
    else:
        chunk_count = 0

    # 3. 采样标记
    sampling = sampling_policy != "none"

    # 4. 空档计算
    gaps = compute_gaps(batch_boundaries, gap_threshold_seconds)
    gap_count = len(gaps)

    # 空档描述（BR-004 / OPEN-018）
    if gap_count == 0:
        gap_summary = "范围内未发现已知空档"
    else:
        gap_summary = f"发现 {gap_count} 个已知空档"

    # 5. 来源类型（排序，去重）
    seen_sources: set[str] = set()
    source_list: list[str] = []
    for b in batch_boundaries:
        if b.source_type not in seen_sources:
            seen_sources.add(b.source_type)
            source_list.append(b.source_type)
    source_types = sorted(source_list)

    # 6. 构建声明行（按固定顺序，前端直接渲染）
    declarations = _build_declarations(
        analyzed_count=analyzed_count,
        total_in_range=total_in_range,
        chunk_count=chunk_count,
        sampling=sampling,
        sampling_policy=sampling_policy,
        truncated=truncated,
        gap_count=gap_count,
        gap_summary=gap_summary,
        source_types=source_types,
    )

    return CoverageDeclaration(
        range_from=range_from,
        range_to=range_to,
        total_in_range=total_in_range,
        analyzed_count=analyzed_count,
        chunk_count=chunk_count,
        sampling=sampling,
        sampling_policy=sampling_policy,
        truncated=truncated,
        gap_count=gap_count,
        gap_summary=gap_summary,
        source_types=source_types,
        declarations=declarations,
    )


def _build_declarations(
    *,
    analyzed_count: int,
    total_in_range: int,
    chunk_count: int,
    sampling: bool,
    sampling_policy: str,
    truncated: int,
    gap_count: int,
    gap_summary: str,
    source_types: list[str],
) -> list[str]:
    """拼装可读声明行列表。

    规则：
      - analyzed_count == 0 → 只说"范围内无评论"
      - chunk_count > 0 → "分 X 块参与分析"
      - chunk_count == 0 且 analyzed_count > 0 → "未分块"（单块也可以归为 1 块，取决于 chunk_plan）
      - truncated > 0 → "已截断 X 条"；否则 "未截断"
      - sampling=True → "已采样" + 采样策略；否则 "未采样"
      - gap_count → 空档描述
      - 来源类型 → "来源：..."
      - 禁止写"完整无遗漏""完整历史"等夸大措辞（BR-016）
    """
    lines: list[str] = []

    # 评论总数 + 参与数
    if analyzed_count == 0:
        lines.append("范围内无评论")
    else:
        if total_in_range == analyzed_count:
            lines.append(f"范围内共 {total_in_range:,} 条评论，全部分块参与分析")
        else:
            lines.append(
                f"范围内共 {total_in_range:,} 条评论，参与分析 {analyzed_count:,} 条"
            )

    # 分块数
    if chunk_count > 0:
        if chunk_count == 1:
            lines.append("未分块（单块）")
        else:
            lines.append(f"分 {chunk_count} 块参与分析")

    # 截断 vs 未截断
    if truncated > 0:
        lines.append(f"已截断 {truncated:,} 条")
    else:
        lines.append("未截断")

    # 采样 vs 未采样
    if sampling:
        lines.append(f"已采样（策略：{sampling_policy}）")
    else:
        lines.append("未采样")

    # 空档
    lines.append(gap_summary)

    # 来源
    if source_types:
        source_label = _label_source_types(source_types)
        lines.append(f"来源：{source_label}")
    else:
        lines.append("来源：未知")

    return lines


def _label_source_types(source_types: list[str]) -> str:
    """把来源类型列表翻译成人类可读中文标签。"""
    mapping: dict[str, str] = {
        "mock": "模拟数据",
        "csv_upload": "CSV 导入",
        "platform_crawl": "真实采集",
    }
    labels = [mapping.get(s, s) for s in source_types]
    return "、".join(labels)
