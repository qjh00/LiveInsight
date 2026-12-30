"""0009：新增 radar_snapshots 表（FR-RT-001 实时雷达快照）。

Revision ID: 0009_radar_snapshots
Revises: 0008_hotwords_insights
Create Date: 2026-12-13

背景：
  FR-RT-001 实时雷达准实时滑动窗口热词/情绪快照持久化。
  每次滑动窗口刷新落一条，Session 删除时级联清理。

表结构：
  radar_snapshots
    snapshot_id   TEXT PK              — rdr_ + uuid[:12]
    session_id    TEXT FK→sessions     — 关联场次
    window_start  REAL NOT NULL         — 滑动窗口起点（epoch 秒）
    window_end    REAL NOT NULL         — 滑动窗口终点（= 当前时间）
    comment_count INTEGER NOT NULL      — 窗口内评论数
    hotwords_json TEXT NOT NULL         — [{term, frequency}] JSON
    sentiment_score REAL NULL           — -1.0~1.0（可选，LLM 开启时有值）
    sentiment_label TEXT NULL           — positive/negative/mixed/neutral
    sentiment_summary TEXT NULL         — 2-3 句总结（可选）
    llm_error     TEXT NULL             — LLM 失败原因（可选，降级标记）
    created_at    REAL NOT NULL

约束：
  UNIQUE(session_id, window_start)     — 同一滑动窗口不重复落库
  FK(session_id) → sessions(session_id) ON DELETE CASCADE

索引：
  ix_radar_session_time (session_id, window_end) — 场次历史快照列表
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0009_radar_snapshots"
down_revision: Union[str, None] = "0008_hotwords_insights"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade():
    conn = op.get_bind()
    existing = conn.execute(
        sa.text("SELECT name FROM sqlite_master WHERE type='table' AND name='radar_snapshots'")
    ).fetchall()
    existing_names = {r[0] for r in existing}

    if "radar_snapshots" not in existing_names:
        op.create_table(
            "radar_snapshots",
            sa.Column("snapshot_id", sa.Text, primary_key=True),
            sa.Column("session_id", sa.Text, sa.ForeignKey("sessions.session_id"), nullable=False),
            sa.Column("window_start", sa.Float, nullable=False),
            sa.Column("window_end", sa.Float, nullable=False),
            sa.Column("comment_count", sa.Integer, nullable=False),
            sa.Column("hotwords_json", sa.Text, nullable=False),
            sa.Column("sentiment_score", sa.Float, nullable=True),
            sa.Column("sentiment_label", sa.Text, nullable=True),
            sa.Column("sentiment_summary", sa.Text, nullable=True),
            sa.Column("llm_error", sa.Text, nullable=True),
            sa.Column("created_at", sa.Float, nullable=False),
            sa.UniqueConstraint("session_id", "window_start", name="uq_radar_session_window"),
        )
        op.create_index("ix_radar_session_time", "radar_snapshots", ["session_id", "window_end"])


def downgrade():
    op.drop_table("radar_snapshots")
