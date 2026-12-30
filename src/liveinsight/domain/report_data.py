"""DEV-16 报告单一数据源组装（domain 层纯函数，零框架依赖）。

职责：把分散的 DB 记录（run + snapshot + conclusions + citations + coverage_json
+ run_chunks + snapshot_comments）组装成**单一** ReportData dict——HTML 和 Markdown
渲染器都只消费这份 dict，避免两套模板漂移。

设计约束：
  1. 纯函数（从传入的 dict 对象取字段；不依赖任何 SQLAlchemy / FastAPI / 模型）
  2. 缺字段不 crash——所有关键字段都有 .get("xxx", default) 兜底
  3. 不调任何模型 API
  4. 返回的 dict 可以直接 Jinja2 渲染 / Markdown 格式化

报告 5 章节固定：
  §1 场次与范围信息     ← run + snapshot 基础字段
  §2 主题/问答结论      ← conclusions 列表
  §3 证据详情          ← citations + snapshot.resolve 原文
  §4 覆盖声明          ← snapshot.coverage_json 反序列化
  §5 运行元数据          ← run.prompt_id/version/sha256 + model_id + fake + chunk_count
"""
from __future__ import annotations

import json
import time
from typing import Any

from liveinsight.domain.coverage import _label_source_types


REPORT_DATA_VERSION = "v1"


# ============================================================
# 组装函数
# ============================================================

def build_report_data(
    run: Any,
    snapshot: Any,
    conclusions: list[dict],
    citations_by_conclusion: dict[str, list[dict]],
    coverage_json_str: str | None,
    run_chunks: list[dict] | None = None,
    snapshot_comments_by_key: dict[str, dict] | None = None,
    keywords: list[dict] | None = None,
) -> dict:
    """从多个来源组装单一报告数据源。

    参数：
      - run: Run dataclass（来自 RunRepository.get）
      - snapshot: Snapshot dataclass（来自 SnapshotRepository.get）
      - conclusions: conclusions 表行 dict 列表（来自 ConclusionRepository.list_by_run）
      - citations_by_conclusion: conclusion_id → citation dict 列表（来自 CitationRepository.list_by_conclusion）
      - coverage_json_str: snapshots.coverage_json 字段的原始 JSON 字符串（可能为 None）
      - run_chunks: 块级状态列表（来自 RunChunkRepository.list_by_run，可选）
      - snapshot_comments_by_key: selection_key → comment dict（来自 SnapshotRepository.resolve，可选）

    返回：ReportData dict。所有字段都有默认值，不会因为输入缺字段 crash。
    """
    # 基础信息
    run_dict = _to_dict_or_empty(run)
    snap_dict = _to_dict_or_empty(snapshot)

    # 覆盖声明
    coverage = _parse_coverage(coverage_json_str)

    # conclusion 增强：附加 citations + 原文内容
    enriched_conclusions = []
    for conc in conclusions:
        conc_id = conc.get("conclusion_id", "")
        cits = citations_by_conclusion.get(conc_id, [])
        enriched_cits = _enrich_citations(cits, snapshot_comments_by_key or {})
        enriched = {
            **conc,
            "citations": enriched_cits,
            "citation_count": len(enriched_cits),
            "valid_citation_count": sum(1 for c in enriched_cits if c.get("status") == "valid"),
        }
        enriched_conclusions.append(enriched)

    # 按 type 分组（theme / answer）
    theme_conclusions = [c for c in enriched_conclusions if c.get("type") == "theme"]
    answer_conclusions = [c for c in enriched_conclusions if c.get("type") == "answer"]

    # run_chunks 摘要（失败块、状态分布）
    chunks_summary = _summarize_chunks(run_chunks or [])

    # 运行元数据
    meta = _build_run_meta(run_dict, run_chunks or [])

    # 构造时间戳友好格式化（epoch → "YYYY-MM-DD HH:MM:SS UTC"）
    run_from_at = run_dict.get("from_at")
    run_to_at = run_dict.get("to_at")

    return {
        # --- 数据版本 ---
        "templates_version": REPORT_DATA_VERSION,
        "generated_at": time.time(),
        "generated_at_iso": _epoch_to_iso(time.time()),

        # --- §1 场次与范围信息 ---
        "session_id": run_dict.get("session_id", ""),
        "run_type": run_dict.get("run_type", "unknown"),
        "run_id": run_dict.get("run_id", ""),
        "status": run_dict.get("status", ""),
        "from_at": run_from_at,
        "to_at": run_to_at,
        "from_at_str": _epoch_to_iso(run_from_at) if run_from_at else "N/A",
        "to_at_str": _epoch_to_iso(run_to_at) if run_to_at else "N/A",
        "snapshot_id": snap_dict.get("snapshot_id", ""),
        "total_in_range": snap_dict.get("total_in_range", run_dict.get("total_in_range", 0)),
        "analyzed_count": snap_dict.get("analyzed_count", run_dict.get("analyzed_count", 0)),
        "truncated": snap_dict.get("truncated", run_dict.get("truncated", 0)),
        "sampling_policy": snap_dict.get("sampling_policy", run_dict.get("sampling_policy", "none")),

        # --- §2 主题/问答结论 ---
        "conclusions": enriched_conclusions,
        "conclusion_count": len(enriched_conclusions),
        "theme_conclusions": theme_conclusions,
        "answer_conclusions": answer_conclusions,
        "theme_count": len(theme_conclusions),
        "answer_count": len(answer_conclusions),

        # --- §3 证据详情 ---
        "total_citations": sum(c["citation_count"] for c in enriched_conclusions),
        "valid_citations": sum(c["valid_citation_count"] for c in enriched_conclusions),

        # --- §4 覆盖声明 ---
        "coverage": coverage,

        # --- §5 运行元数据 ---
        "meta": meta,
        "run_chunks_summary": chunks_summary,
        "run_chunks": run_chunks or [],

        # --- 关键词（可选：None 表示未计算，空列表表示计算过但没有数据）---
        "keywords": keywords,
    }


# ============================================================
# 内部辅助
# ============================================================

def _to_dict_or_empty(obj: Any) -> dict:
    """Run/Snapshot dataclass 可能是 Pydantic / dataclass / 手写对象 → 都转 dict。"""
    if obj is None:
        return {}
    if isinstance(obj, dict):
        return obj
    # Pydantic v2
    if hasattr(obj, "model_dump"):
        return obj.model_dump()
    # dataclass
    if hasattr(obj, "__dataclass_fields__"):
        import dataclasses
        return dataclasses.asdict(obj)
    # 兜底
    return {k: getattr(obj, k) for k in dir(obj) if not k.startswith("_")}


def _parse_coverage(coverage_json_str: str | None) -> dict:
    """coverage_json → dict；JSON 损坏时返回空结构（不 crash）。"""
    default = {
        "range_from": None, "range_to": None,
        "total_in_range": 0, "analyzed_count": 0,
        "chunk_count": 0, "sampling": False, "sampling_policy": "none",
        "truncated": 0, "gap_count": 0, "gap_summary": "",
        "source_types": [], "source_labels": "", "declarations": [],
        "evidence_violations": 0, "items_insufficient": 0,
    }
    if not coverage_json_str:
        return default
    try:
        data = json.loads(coverage_json_str)
        # 只取已知字段，未知字段忽略（向前兼容）
        result = {k: data.get(k, v) for k, v in default.items()}
        # 翻译 source_types → source_labels（中文可读）
        raw_source_types = result.get("source_types") or []
        if isinstance(raw_source_types, list):
            result["source_labels"] = _label_source_types(raw_source_types)
        return result
    except (json.JSONDecodeError, TypeError):
        return default


def _enrich_citations(citations: list[dict], comments_by_key: dict[str, object]) -> list[dict]:
    """每条 citation 附加原始评论文本（如果快照里能查到）。

    comment 可能是 dict 或 SnapshotComment dataclass——两种都兼容。
    """
    def _pick(comment: object | None, key: str, default: object = "") -> object:
        if comment is None:
            return default
        if isinstance(comment, dict):
            return comment.get(key, default)
        return getattr(comment, key, default)

    enriched = []
    for cit in citations:
        key = cit.get("selection_key", "")
        comment = comments_by_key.get(key) if key else None
        c = {
            **cit,
            "comment_content": _pick(comment, "content", ""),
            "comment_author": _pick(comment, "author_name_masked", ""),
            "comment_occurred_at": _pick(comment, "occurred_at"),
            "comment_occurred_at_str": _epoch_to_iso(_pick(comment, "occurred_at")),
        }
        enriched.append(c)
    return enriched


def _summarize_chunks(run_chunks: list[dict]) -> dict:
    """块级状态摘要。"""
    if not run_chunks:
        return {
            "chunk_count": 0,
            "failed_count": 0,
            "failed_chunk_numbers": [],
            "status_distribution": {},
        }
    status_counts: dict[str, int] = {}
    failed_numbers = []
    for c in run_chunks:
        st = c.get("status", "unknown")
        status_counts[st] = status_counts.get(st, 0) + 1
        if st == "failed":
            failed_numbers.append(c.get("chunk_no"))
    return {
        "chunk_count": len(run_chunks),
        "failed_count": len(failed_numbers),
        "failed_chunk_numbers": failed_numbers,
        "status_distribution": status_counts,
    }


def _build_run_meta(run_dict: dict, run_chunks: list[dict]) -> dict:
    """运行元数据（§5）。"""
    return {
        "prompt_id": run_dict.get("prompt_id"),
        "prompt_version": run_dict.get("prompt_version"),
        "prompt_sha256": run_dict.get("prompt_sha256"),
        "merge_prompt_id": run_dict.get("merge_prompt_id"),
        "merge_prompt_version": run_dict.get("merge_prompt_version"),
        "merge_prompt_sha256": run_dict.get("merge_prompt_sha256"),
        "model_id": run_dict.get("model_id"),
        "fake": bool(run_dict.get("fake", False)),
        "chunk_count": run_dict.get("chunk_count", len(run_chunks)),
        "duration_ms": run_dict.get("duration_ms"),
        "error_kind": run_dict.get("error_kind"),
        "error_stage": run_dict.get("error_stage"),
        "templates_version": REPORT_DATA_VERSION,
    }


def _epoch_to_iso(ts: float | int | None) -> str:
    """epoch 秒 → 可读时间字符串。None → N/A。"""
    if ts is None:
        return "N/A"
    try:
        from datetime import datetime, timezone
        dt = datetime.fromtimestamp(float(ts), tz=timezone.utc)
        return dt.strftime("%Y-%m-%d %H:%M:%S UTC")
    except (ValueError, OSError, OverflowError):
        return "N/A"
