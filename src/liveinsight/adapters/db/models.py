"""数据库 schema 单一事实源（SQLAlchemy Core Table 定义）。

Alembic env.py 从此处取 metadata 做 autogenerate 对照；表结构以架构 §5.5 为准。
所有时间字段为 REAL（epoch 秒）；occurred_at 按整数秒语义使用（架构 §5.2）。
"""
from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy import CheckConstraint, Column, ForeignKey, Index, MetaData, Table, Text, text

metadata = MetaData()

# ---------- sessions ----------
sessions = Table(
    "sessions",
    metadata,
    Column("session_id", Text, primary_key=True),
    Column("name", Text, nullable=False),
    Column("platform", Text, nullable=False, server_default="douyin"),
    Column("room_id", Text, nullable=True),
    Column("started_at", sa.Float, nullable=True),
    Column("ended_at", sa.Float, nullable=True),
    Column("note", Text, nullable=True),
    Column("created_at", sa.Float, nullable=False),
    Column("updated_at", sa.Float, nullable=False),
    Column("alias", Text, nullable=True),
    # DEV-SHARE-01：最小化分享功能
    Column("owner_name", Text, nullable=True, server_default="local"),
    Column("visibility", Text, nullable=False, server_default="private"),
    Column("share_token", Text, nullable=True),
    Index("ix_sessions_updated_at", "updated_at"),
    Index("uq_sessions_alias", "alias", unique=True),
    # SQLite 部分唯一索引：share_token 非空时全局唯一（NULL 不参与唯一性）
    Index(
        "uq_sessions_share_token",
        "share_token",
        unique=True,
        sqlite_where=text("share_token IS NOT NULL"),
    ),
)

# ---------- import_batches ----------
import_batches = Table(
    "import_batches",
    metadata,
    Column("batch_id", Text, primary_key=True),
    Column("session_id", Text, ForeignKey("sessions.session_id"), nullable=False),
    Column("source_type", Text, nullable=False),
    Column("file_name", Text, nullable=True),
    Column("file_sha256", Text, nullable=True),
    Column("total_rows", sa.Integer, nullable=False, server_default="0"),
    Column("accepted_rows", sa.Integer, nullable=False, server_default="0"),
    Column("rejected_rows", sa.Integer, nullable=False, server_default="0"),
    Column("dedup_rows", sa.Integer, nullable=False, server_default="0"),
    Column("status", Text, nullable=False),
    Column("error_summary", Text, nullable=True),
    Column("imported_at", sa.Float, nullable=False),
    Column("operator", Text, nullable=True),
    Index("ix_import_batches_session", "session_id"),
)

# ---------- import_rejections ----------
import_rejections = Table(
    "import_rejections",
    metadata,
    Column("rejection_id", sa.Integer, primary_key=True, autoincrement=True),
    Column("batch_id", Text, ForeignKey("import_batches.batch_id"), nullable=False),
    Column("row_no", sa.Integer, nullable=False),
    Column("reason_code", Text, nullable=False),
    Column("field", Text, nullable=True),
    Column("raw_excerpt_masked", Text, nullable=True),
    Index("ix_import_rejections_batch", "batch_id"),
)

# ---------- comments ----------
comments = Table(
    "comments",
    metadata,
    Column("comment_id", Text, primary_key=True),
    Column("session_id", Text, ForeignKey("sessions.session_id"), nullable=False),
    Column("batch_id", Text, ForeignKey("import_batches.batch_id"), nullable=False),
    Column("source", Text, nullable=False),
    Column("source_type", Text, nullable=False, server_default="live_comment"),
    Column("channel_id", Text, nullable=False),
    Column("message_id", Text, nullable=True),
    Column("author_id", Text, nullable=True),
    Column("author_name", Text, nullable=False),
    Column("author_name_masked", Text, nullable=False),
    Column("content", Text, nullable=False),
    Column("content_norm", Text, nullable=False),
    Column("occurred_at", sa.Float, nullable=False),
    Column("server_ts", sa.Float, nullable=True),
    Column("pii_flags", Text, nullable=True),
    Column("dedup_key", Text, nullable=False),
    Column("created_at", sa.Float, nullable=False),
    CheckConstraint("occurred_at >= 0", name="ck_comments_occurred_at_nonneg"),
    Index("uq_comments_session_dedup", "session_id", "dedup_key", unique=True),
    Index("ix_comments_range", "session_id", "occurred_at", "comment_id"),
    Index("ix_comments_batch", "session_id", "batch_id"),
    # DEV-43 R-43-02：主来源统计覆盖索引（与 Alembic 0014 保持一致）
    Index("ix_comments_session_source", "session_id", "source_type"),
)

# ---------- runs ----------
runs = Table(
    "runs",
    metadata,
    Column("run_id", Text, primary_key=True),
    Column("session_id", Text, ForeignKey("sessions.session_id"), nullable=False),
    Column("run_type", Text, nullable=False),
    Column("status", Text, nullable=False),
    Column("from_at", sa.Float, nullable=True),
    Column("to_at", sa.Float, nullable=True),
    Column("total_in_range", sa.Integer, nullable=True),
    Column("analyzed_count", sa.Integer, nullable=True),
    Column("truncated", sa.Integer, nullable=False, server_default="0"),
    Column("sampling_policy", Text, nullable=True),
    Column("chunk_count", sa.Integer, nullable=True),
    Column("prompt_id", Text, nullable=True),
    Column("prompt_version", Text, nullable=True),
    Column("prompt_sha256", Text, nullable=True),
    Column("prompt_assembled_sha256", Text, nullable=True),
    Column("merge_prompt_id", Text, nullable=True),
    Column("merge_prompt_version", Text, nullable=True),
    Column("merge_prompt_sha256", Text, nullable=True),
    Column("merge_prompt_assembled_sha256", Text, nullable=True),
    Column("model_id", Text, nullable=True),
    Column("model_params", Text, nullable=True),
    Column("started_at", sa.Float, nullable=False),
    Column("finished_at", sa.Float, nullable=True),
    Column("duration_ms", sa.Integer, nullable=True),
    Column("error_kind", Text, nullable=True),
    Column("error_stage", Text, nullable=True),
    Column("error_detail_masked", Text, nullable=True),
    Column("snapshot_id", Text, nullable=True),
    Column("request_id", Text, nullable=True),
    # DEV-31 多轮追问：线程归属 + 轮次 + 问题原文（仅 QA run 写入；日志不记问题原文）
    Column("thread_id", Text, nullable=True),
    Column("turn_no", sa.Integer, nullable=True),
    Column("question", Text, nullable=True),
    Index("ix_runs_session_started", "session_id", "started_at"),
    Index("ix_runs_status", "status"),
    # DEV-17：列表筛选索引（run_type + status + started_at 联合）
    Index("ix_runs_type_status_started", "run_type", "status", "started_at"),
    # DEV-17：全量列表按时间倒序（无 session_id 过滤）
    Index("ix_runs_started_at", "started_at"),
    # DEV-31：线程内轮次查询（list_by_thread）
    Index("ix_runs_thread_id", "thread_id"),
    # request_id 非空时唯一（幂等键）：SQLite 部分唯一索引
    Index(
        "uq_runs_request_id",
        "request_id",
        unique=True,
        sqlite_where=text("request_id IS NOT NULL"),
    ),
)

# ---------- run_chunks ----------
run_chunks = Table(
    "run_chunks",
    metadata,
    Column("run_chunk_id", Text, primary_key=True),
    Column("run_id", Text, ForeignKey("runs.run_id"), nullable=False),
    Column("chunk_no", sa.Integer, nullable=False),
    Column("from_at", sa.Float, nullable=False),
    Column("to_at", sa.Float, nullable=False),
    Column("comment_count", sa.Integer, nullable=False),
    Column("token_estimate", sa.Integer, nullable=True),
    Column("status", Text, nullable=False),
    Column("attempts", sa.Integer, nullable=False, server_default="0"),
    Column("error_kind", Text, nullable=True),
    Column("started_at", sa.Float, nullable=True),
    Column("finished_at", sa.Float, nullable=True),
    Index("uq_run_chunks_run_chunk", "run_id", "chunk_no", unique=True),
    Index("ix_run_chunks_run_status", "run_id", "status"),
)

# ---------- snapshots ----------
snapshots = Table(
    "snapshots",
    metadata,
    Column("snapshot_id", Text, primary_key=True),
    Column("session_id", Text, ForeignKey("sessions.session_id"), nullable=False),
    Column("run_id", Text, ForeignKey("runs.run_id"), nullable=False, unique=True),
    Column("from_at", sa.Float, nullable=True),
    Column("to_at", sa.Float, nullable=True),
    Column("total_in_range", sa.Integer, nullable=False),
    Column("analyzed_count", sa.Integer, nullable=False),
    Column("truncated", sa.Integer, nullable=False),
    Column("sampling_policy", Text, nullable=False),
    Column("coverage_json", Text, nullable=False),
    Column("payload_sha256", Text, nullable=False),
    Column("created_at", sa.Float, nullable=False),
    Index("ix_snapshots_session", "session_id"),
)

# ---------- snapshot_comments ----------
snapshot_comments = Table(
    "snapshot_comments",
    metadata,
    Column("snapshot_id", Text, ForeignKey("snapshots.snapshot_id"), nullable=False),
    Column("selection_key", Text, nullable=False),
    Column("comment_id", Text, nullable=True),
    Column("author_name_masked", Text, nullable=False),
    Column("content", Text, nullable=False),
    Column("occurred_at", sa.Float, nullable=False),
    Column("message_id", Text, nullable=True),
    sa.PrimaryKeyConstraint("snapshot_id", "selection_key"),
    Index("ix_snapshot_comments_message", "snapshot_id", "message_id"),
)

# ---------- conclusions ----------
conclusions = Table(
    "conclusions",
    metadata,
    Column("conclusion_id", Text, primary_key=True),
    Column("run_id", Text, ForeignKey("runs.run_id"), nullable=False),
    Column("snapshot_id", Text, ForeignKey("snapshots.snapshot_id"), nullable=False),
    Column("type", Text, nullable=False),
    Column("ordinal", sa.Integer, nullable=False),
    Column("title", Text, nullable=False),
    Column("summary", Text, nullable=False),
    Column("salience", Text, nullable=True),
    Column("evidence_status", Text, nullable=False),
    Column("support_status", Text, nullable=False, server_default="unchecked"),
    Column("created_at", sa.Float, nullable=False),
    Index("uq_conclusions_run_type_ordinal", "run_id", "type", "ordinal", unique=True),
)

# ---------- citations ----------
citations = Table(
    "citations",
    metadata,
    Column("citation_id", Text, primary_key=True),
    Column("conclusion_id", Text, ForeignKey("conclusions.conclusion_id"), nullable=False),
    Column("selection_key", Text, nullable=False),
    Column("status", Text, nullable=False),
    Column("reason", Text, nullable=True),
    Column("checked_at", sa.Float, nullable=False),
    Index("uq_citations_conclusion_key", "conclusion_id", "selection_key", unique=True),
)

# ---------- reports ----------
reports = Table(
    "reports",
    metadata,
    Column("report_id", Text, primary_key=True),
    Column("run_id", Text, ForeignKey("runs.run_id"), nullable=False),
    Column("snapshot_id", Text, ForeignKey("snapshots.snapshot_id"), nullable=False),
    Column("format", Text, nullable=False),
    Column("file_path", Text, nullable=False),
    Column("file_sha256", Text, nullable=False),
    Column("data_source_type", Text, nullable=False),
    Column("contains_masked_pii", sa.Integer, nullable=False, server_default="0"),
    Column("created_at", sa.Float, nullable=False),
    Index("ix_reports_run", "run_id"),
)

# ---------- deletion_audits ----------
deletion_audits = Table(
    "deletion_audits",
    metadata,
    Column("delete_id", Text, primary_key=True),
    Column("scope", Text, nullable=False),
    Column("session_id", Text, nullable=True),
    Column("counts_json", Text, nullable=False),
    Column("status", Text, nullable=False),
    Column("artifact_paths_left", Text, nullable=True),
    Column("requested_at", sa.Float, nullable=False),
    Column("finished_at", sa.Float, nullable=True),
    Column("error_detail_masked", Text, nullable=True),
)

# ---------- settings ----------
settings = Table(
    "settings",
    metadata,
    Column("key", Text, primary_key=True),
    Column("value_json", Text, nullable=True),
    Column("updated_at", sa.Float, nullable=False),
)

# ---------- action_items（DEV-ACT-01 行动项纯手动追踪）----------
action_items = Table(
    "action_items",
    metadata,
    Column("item_id", Text, primary_key=True),
    Column("session_id", Text, ForeignKey("sessions.session_id"), nullable=False),
    Column("title", Text, nullable=False),
    Column("note", Text, nullable=True),
    Column("owner", Text, nullable=True),
    Column("status", Text, nullable=False, server_default="pending"),
    Column("created_at", sa.Float, nullable=False),
    Column("updated_at", sa.Float, nullable=False),
    Index("ix_action_items_session", "session_id"),
    Index("ix_action_items_status", "status"),
)

# ---------- channel_tasks（DEV-29 REQ-29-01）----------
# 渠道事件 ↔ 业务任务 ↔ 回复位置 的关联与去重账本。
# 只存关联与回复状态，不复制分析结果（结果单一事实源在 runs/conclusions，ADR-05 唯一写者）。
channel_tasks = Table(
    "channel_tasks",
    metadata,
    Column("channel_task_id", Text, primary_key=True),
    Column("platform", Text, nullable=False),
    Column("org_id", Text, nullable=True),
    Column("chat_id", Text, nullable=False),
    Column("user_id", Text, nullable=False),
    Column("event_id", Text, nullable=False),
    Column("run_id", Text, nullable=False),  # DEV-32：去掉 FK 约束（任务号可能是 run_id 或 compare_run_id）
    Column("reply_status", Text, nullable=False, server_default="pending"),
    Column("reply_error_masked", Text, nullable=True),
    Column("created_at", sa.Float, nullable=False),
    Column("updated_at", sa.Float, nullable=False),
    CheckConstraint(
        "reply_status IN ('pending','replied','failed')",
        name="ck_channel_tasks_reply_status",
    ),
    # 事件幂等去重键：同 (platform, event_id) 只允许一条
    Index("uq_channel_tasks_platform_event", "platform", "event_id", unique=True),
    Index("ix_channel_tasks_run", "run_id"),
)

# ---------- compare_runs（DEV-32 同房间多场对比）----------
compare_runs = Table(
    "compare_runs",
    metadata,
    Column("compare_run_id", Text, primary_key=True),
    Column("room_id", Text, nullable=False),
    Column("status", Text, nullable=False),
    Column("compare_question", Text, nullable=True),
    Column("request_id", Text, nullable=True),
    Column("summary", Text, nullable=True),
    Column("item_count", sa.Integer, nullable=True),
    Column("model_id", Text, nullable=True),
    Column("prompt_id", Text, nullable=True),
    Column("prompt_version", Text, nullable=True),
    Column("prompt_sha256", Text, nullable=True),
    Column("stage_ms_json", Text, nullable=True),
    Column("started_at", sa.Float, nullable=False),
    Column("finished_at", sa.Float, nullable=True),
    Column("duration_ms", sa.Integer, nullable=True),
    Column("error_kind", Text, nullable=True),
    Column("error_stage", Text, nullable=True),
    Column("error_detail_masked", Text, nullable=True),
    # T11 报告导出产物路径（不列额外表，直接挂在 run 上）
    Column("report_html_path", Text, nullable=True),
    Column("report_md_path", Text, nullable=True),
    Column("report_sha256", Text, nullable=True),
    Column("created_at", sa.Float, nullable=False),
    Index("ix_compare_runs_room_started", "room_id", "started_at"),
    Index("ix_compare_runs_status", "status"),
    # request_id 非空时唯一（幂等键）：SQLite 部分唯一索引
    Index(
        "uq_compare_runs_request_id",
        "request_id",
        unique=True,
        sqlite_where=text("request_id IS NOT NULL"),
    ),
)

# ---------- compare_run_inputs（对比时实际使用的每场分析快照，固化可复现）----------
compare_run_inputs = Table(
    "compare_run_inputs",
    metadata,
    Column("compare_run_id", Text, ForeignKey("compare_runs.compare_run_id"), nullable=False),
    Column("ordinal", sa.Integer, nullable=False),
    Column("session_id", Text, ForeignKey("sessions.session_id"), nullable=False),
    Column("session_name", Text, nullable=False),
    Column("theme_run_id", Text, nullable=True),
    Column("snapshot_id", Text, nullable=True),
    Column("coverage_json", Text, nullable=True),
    Column("comment_count", sa.Integer, nullable=True),
    sa.PrimaryKeyConstraint("compare_run_id", "ordinal"),
    Index("ix_compare_inputs_run", "compare_run_id"),
)

# ---------- compare_conclusions（对比结论）----------
compare_conclusions = Table(
    "compare_conclusions",
    metadata,
    Column("compare_conclusion_id", Text, primary_key=True),
    Column("compare_run_id", Text, ForeignKey("compare_runs.compare_run_id"), nullable=False),
    Column("ordinal", sa.Integer, nullable=False),
    Column("category", Text, nullable=False),
    Column("label", Text, nullable=False),
    Column("summary", Text, nullable=False),
    Column("evidence_status", Text, nullable=False),
    Column("created_at", sa.Float, nullable=False),
    Index("uq_compare_conclusions_run_ordinal", "compare_run_id", "ordinal", unique=True),
    Index("ix_compare_conclusions_run", "compare_run_id"),
)

# ---------- compare_citations（对比结论的证据引用，带来源场次）----------
compare_citations = Table(
    "compare_citations",
    metadata,
    Column("compare_citation_id", Text, primary_key=True),
    Column("compare_conclusion_id", Text, ForeignKey("compare_conclusions.compare_conclusion_id"), nullable=False),
    Column("source_session_id", Text, nullable=False),
    Column("selection_key", Text, nullable=False),
    Column("status", Text, nullable=False),
    Column("reason", Text, nullable=True),
    Column("comment_excerpt", Text, nullable=True),
    Column("checked_at", sa.Float, nullable=False),
    Index(
        "uq_compare_citations_conclusion_session_key",
        "compare_conclusion_id", "source_session_id", "selection_key",
        unique=True,
    ),
    Index("ix_compare_citations_conclusion", "compare_conclusion_id"),
)

# ---------- recording_gaps（P1 真实采集空档记录表 FR-COL-001）----------
recording_gaps = Table(
    "recording_gaps",
    metadata,
    Column("gap_id", Text, primary_key=True),
    Column("collector_id", Text, nullable=False),
    Column("session_id", Text, ForeignKey("sessions.session_id"), nullable=False),
    Column("gap_type", Text, nullable=False),
    Column("started_at", sa.Float, nullable=False),
    Column("ended_at", sa.Float, nullable=True),
    Column("reason_detail", Text, nullable=True),
    Index("ix_gaps_session_started", "session_id", "started_at"),
    Index("ix_gaps_collector", "collector_id"),
)

# ---------- hotwords ----------
# 会话级热词（本地分词 + LLM 情绪标签）
hotwords = Table(
    "hotwords",
    metadata,
    Column("hotword_id", Text, primary_key=True),
    Column("session_id", Text, ForeignKey("sessions.session_id"), nullable=False),
    Column("term", Text, nullable=False),
    Column("frequency", sa.Integer, nullable=False),
    Column("sentiment", Text, nullable=True),   # positive / negative / neutral（LLM 标签）
    Column("rank", sa.Integer, nullable=False),
    Column("created_at", sa.Float, nullable=False),
    Index("ix_hotwords_session_rank", "session_id", "rank"),
    Index("ix_hotwords_term", "term"),
)

# ---------- session_insights ----------
# LLM 对整个 session 的总结（情绪/摘要/亮点）
session_insights = Table(
    "session_insights",
    metadata,
    Column("insight_id", Text, primary_key=True),
    Column("session_id", Text, ForeignKey("sessions.session_id"), nullable=False, unique=True),
    Column("sentiment_score", sa.Float, nullable=True),     # -1.0 ~ 1.0，正数积极
    Column("sentiment_label", Text, nullable=True),        # positive / negative / mixed / neutral
    Column("summary", Text, nullable=True),                # 2-3 句总结
    Column("highlights", Text, nullable=True),             # 亮点要点（JSON 数组字符串）
    Column("prompt_id", Text, nullable=False),
    Column("prompt_version", Text, nullable=False),
    Column("model_id", Text, nullable=False),
    Column("created_at", sa.Float, nullable=False),
    Column("error", Text, nullable=True),
)

# ---------- radar_snapshots（FR-RT-001 实时雷达快照）----------
# 每次滑动窗口刷新落一条；同一 session + window_start 幂等（UNIQUE）
radar_snapshots = Table(
    "radar_snapshots",
    metadata,
    Column("snapshot_id", Text, primary_key=True),
    Column("session_id", Text, ForeignKey("sessions.session_id"), nullable=False),
    Column("window_start", sa.Float, nullable=False),
    Column("window_end", sa.Float, nullable=False),
    Column("comment_count", sa.Integer, nullable=False),
    Column("hotwords_json", Text, nullable=False),
    Column("sentiment_score", sa.Float, nullable=True),
    Column("sentiment_label", Text, nullable=True),
    Column("sentiment_summary", Text, nullable=True),
    Column("llm_error", Text, nullable=True),
    Column("created_at", sa.Float, nullable=False),
    sa.UniqueConstraint("session_id", "window_start", name="uq_radar_session_window"),
    Index("ix_radar_session_time", "session_id", "window_end"),
)

# ---------- api_keys（FR-ENT-001 对外 API Key）----------
api_keys = Table(
    "api_keys",
    metadata,
    Column("key_id", Text, primary_key=True),
    Column("name", Text, nullable=False),
    Column("key_hash", Text, nullable=False),         # lookup_hash（无 salt），唯一索引
    Column("key_salt", Text, nullable=False),
    Column("key_salted_hash", Text, nullable=False),  # SHA-256(salt + plaintext)，恒定时间验证
    Column("key_prefix", Text, nullable=False),
    Column("is_active", sa.Integer, nullable=False, server_default="1"),
    Column("expires_at", sa.Float, nullable=True),
    Column("rate_limit_override", sa.Integer, nullable=True),
    Column("created_at", sa.Float, nullable=False),
    Column("last_used_at", sa.Float, nullable=True),
    Index("uq_api_keys_hash", "key_hash", unique=True),
    Index("ix_api_keys_active", "is_active"),
)

# ---------- api_audit_logs（FR-ENT-001 API 调用审计）----------
api_audit_logs = Table(
    "api_audit_logs",
    metadata,
    Column("audit_id", Text, primary_key=True),
    Column("api_key_id", Text, nullable=False),
    Column("method", Text, nullable=False),
    Column("path", Text, nullable=False),
    Column("status_code", sa.Integer, nullable=False),
    Column("duration_ms", sa.Integer, nullable=False),
    Column("model_id", Text, nullable=True),
    Column("error_code", Text, nullable=True),
    Column("created_at", sa.Float, nullable=False),
    Index("ix_api_audit_key_time", "api_key_id", "created_at"),
    Index("ix_api_audit_status", "status_code"),
)

# 建表顺序（按外键依赖），供迁移/测试 create_all 使用
TABLE_CREATE_ORDER = [
    sessions,
    import_batches,
    import_rejections,
    comments,
    runs,
    run_chunks,
    snapshots,
    snapshot_comments,
    conclusions,
    citations,
    reports,
    deletion_audits,
    settings,
    channel_tasks,
    compare_runs,
    compare_run_inputs,
    compare_conclusions,
    compare_citations,
    recording_gaps,
    hotwords,
    session_insights,
    radar_snapshots,
    api_keys,
    api_audit_logs,
]
