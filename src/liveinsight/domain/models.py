"""领域对象（纯 Python 值对象，frozen 不可变，不依赖任何框架）。

CommentEvent 是分析核心唯一认识的评论结构（架构 §5.1）；平台字段（room_id 等）
只在 CSV 适配器映射，不进入领域核心。其余为持久化值对象，供仓储输入输出。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class CommentEvent:
    """统一评论模型（Canonical Model）：跨来源的统一字段。"""

    source: str
    source_type: str
    channel_id: str
    author_name: str
    content: str
    occurred_at: float
    message_id: str | None = None
    author_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Session:
    session_id: str
    name: str
    platform: str
    created_at: float
    updated_at: float
    room_id: str | None = None
    started_at: float | None = None
    ended_at: float | None = None
    note: str | None = None
    alias: str | None = None
    # DEV-SHARE-01：最小化分享功能
    owner_name: str | None = None         # 创建者标识；缺省由仓储层填 'local'
    visibility: str = "private"           # private / shared
    share_token: str | None = None        # 分享令牌；NULL = 未分享


@dataclass(frozen=True)
class ActionItem:
    """DEV-ACT-01：纯手动追踪的行动项。每条只属于一个 Session。"""
    item_id: str
    session_id: str
    title: str
    status: str            # pending / in_progress / done
    note: str | None = None
    owner: str | None = None
    created_at: float = 0.0
    updated_at: float = 0.0


@dataclass(frozen=True)
class ImportBatch:
    batch_id: str
    session_id: str
    source_type: str
    status: str
    imported_at: float
    total_rows: int = 0
    accepted_rows: int = 0
    rejected_rows: int = 0
    dedup_rows: int = 0
    file_name: str | None = None
    file_sha256: str | None = None
    error_summary: str | None = None
    operator: str | None = None


@dataclass(frozen=True)
class Run:
    run_id: str
    session_id: str
    run_type: str
    status: str
    started_at: float
    from_at: float | None = None
    to_at: float | None = None
    total_in_range: int | None = None
    analyzed_count: int | None = None
    truncated: int = 0
    sampling_policy: str | None = None
    chunk_count: int | None = None
    prompt_id: str | None = None
    prompt_version: str | None = None
    prompt_sha256: str | None = None
    prompt_assembled_sha256: str | None = None
    merge_prompt_id: str | None = None
    merge_prompt_version: str | None = None
    merge_prompt_sha256: str | None = None
    merge_prompt_assembled_sha256: str | None = None
    model_id: str | None = None
    model_params: str | None = None
    finished_at: float | None = None
    duration_ms: int | None = None
    error_kind: str | None = None
    error_stage: str | None = None
    error_detail_masked: str | None = None
    request_id: str | None = None
    snapshot_id: str | None = None
    # DEV-31 多轮追问：线程归属 + 轮次 + 问题原文（追问指代解析用；日志不记）
    thread_id: str | None = None
    turn_no: int | None = None
    question: str | None = None


@dataclass(frozen=True)
class Snapshot:
    snapshot_id: str
    session_id: str
    run_id: str
    total_in_range: int
    analyzed_count: int
    truncated: int
    sampling_policy: str
    coverage_json: str
    payload_sha256: str
    created_at: float
    from_at: float | None = None
    to_at: float | None = None


@dataclass(frozen=True)
class SnapshotComment:
    """快照内评论投影：模型可见短键 + 冻结内容（不复制原始昵称）。"""

    snapshot_id: str
    selection_key: str
    author_name_masked: str
    content: str
    occurred_at: float
    comment_id: str | None = None
    message_id: str | None = None


@dataclass(frozen=True)
class InsertStats:
    accepted: int
    inserted: int
    dedup: int
