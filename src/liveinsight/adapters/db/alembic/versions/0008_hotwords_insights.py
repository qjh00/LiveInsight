"""0008：新增 hotwords + session_insights 表（FR-COL-002 AI 自动分析）。

Revision ID: 0008_hotwords_insights
Revises: 0007_recording_gaps
Create Date: 2026-12-12

背景：
  FR-COL-002 Session 完整生命周期接入 AI 自动分析——
  采集停止后自动触发热词提取（本地分词，确定性）+ 情绪总结（LLM 单轮）。

表结构：
  hotwords
    hotword_id (TEXT PK)
    session_id (TEXT FK→sessions)
    term (TEXT NOT NULL)
    frequency (INTEGER NOT NULL)
    sentiment (TEXT NULL)      — positive/negative/neutral（预留字段）
    rank (INTEGER NOT NULL)
    created_at (REAL NOT NULL)

  session_insights
    insight_id (TEXT PK)
    session_id (TEXT FK→sessions, UNIQUE)
    sentiment_score (REAL NULL)   — -1.0~1.0
    sentiment_label (TEXT NULL)   — positive/negative/mixed/neutral
    summary (TEXT NULL)           — 2-3 句总结
    highlights (TEXT NULL)        — JSON 数组字符串
    prompt_id / prompt_version / model_id
    created_at / error

索引：
  ix_hotwords_session_rank (session_id, rank) — 场次热词列表
  ix_hotwords_term (term)                     — 词维度跨 session 检索
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0008_hotwords_insights"
down_revision: Union[str, None] = "0007_recording_gaps"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade():
    conn = op.get_bind()
    existing = conn.execute(
        sa.text("SELECT name FROM sqlite_master WHERE type='table' AND name IN ('hotwords','session_insights')")
    ).fetchall()
    existing_names = {r[0] for r in existing}

    if "hotwords" not in existing_names:
        op.create_table(
            "hotwords",
            sa.Column("hotword_id", sa.Text, primary_key=True),
            sa.Column("session_id", sa.Text, sa.ForeignKey("sessions.session_id"), nullable=False),
            sa.Column("term", sa.Text, nullable=False),
            sa.Column("frequency", sa.Integer, nullable=False),
            sa.Column("sentiment", sa.Text, nullable=True),
            sa.Column("rank", sa.Integer, nullable=False),
            sa.Column("created_at", sa.Float, nullable=False),
        )
        op.create_index("ix_hotwords_session_rank", "hotwords", ["session_id", "rank"])
        op.create_index("ix_hotwords_term", "hotwords", ["term"])

    if "session_insights" not in existing_names:
        op.create_table(
            "session_insights",
            sa.Column("insight_id", sa.Text, primary_key=True),
            sa.Column("session_id", sa.Text, sa.ForeignKey("sessions.session_id"), nullable=False, unique=True),
            sa.Column("sentiment_score", sa.Float, nullable=True),
            sa.Column("sentiment_label", sa.Text, nullable=True),
            sa.Column("summary", sa.Text, nullable=True),
            sa.Column("highlights", sa.Text, nullable=True),
            sa.Column("prompt_id", sa.Text, nullable=False),
            sa.Column("prompt_version", sa.Text, nullable=False),
            sa.Column("model_id", sa.Text, nullable=False),
            sa.Column("created_at", sa.Float, nullable=False),
            sa.Column("error", sa.Text, nullable=True),
        )


def downgrade():
    op.drop_table("session_insights")
    op.drop_table("hotwords")
