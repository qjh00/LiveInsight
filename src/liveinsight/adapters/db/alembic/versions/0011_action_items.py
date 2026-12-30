"""0011：action_items 行动项表（纯手动追踪）。

Revision ID: 0011_action_items
Revises: 0010_session_share
Create Date: 2026-12-13

背景：
  DEV-ACT-01：在 Session 详情页手动记录"这场直播应该改进什么"。
  纯手动追踪，不调用 AI，不跨场追踪。

表结构：
  item_id     TEXT PRIMARY KEY               -- act_ + uuid[:12]
  session_id  TEXT NOT NULL FK → sessions    -- 关联场次
  title       TEXT NOT NULL                  -- 标题 ≤200 字
  note        TEXT NULL                      -- 备注 ≤500 字
  owner       TEXT NULL                      -- 负责人 ≤50 字
  status      TEXT NOT NULL default 'pending' -- pending / in_progress / done
  created_at  REAL NOT NULL
  updated_at  REAL NOT NULL

幂等设计：
  同 0010，但方向相反——0011 是 CREATE TABLE，
  而 0001_initial 目前尚未包含 action_items（models.py 会同步新增）。
  全新库从 base 升到 head 时，0001 会 create_all 包含 action_items，
  0011 幂等跳过即可。
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0011_action_items"
down_revision: Union[str, None] = "0010_session_share"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _table_exists(conn, table: str) -> bool:
    rows = conn.execute(
        sa.text("SELECT name FROM sqlite_master WHERE type='table' AND name=:t"),
        {"t": table},
    ).fetchall()
    return bool(rows)


def upgrade():
    conn = op.get_bind()
    if _table_exists(conn, "action_items"):
        return  # 幂等：全新库已由 0001_initial 的 create_all 建好

    op.create_table(
        "action_items",
        sa.Column("item_id", sa.Text, primary_key=True),
        sa.Column("session_id", sa.Text, sa.ForeignKey("sessions.session_id"), nullable=False),
        sa.Column("title", sa.Text, nullable=False),
        sa.Column("note", sa.Text, nullable=True),
        sa.Column("owner", sa.Text, nullable=True),
        sa.Column("status", sa.Text, nullable=False, server_default="pending"),
        sa.Column("created_at", sa.Float, nullable=False),
        sa.Column("updated_at", sa.Float, nullable=False),
    )
    op.create_index("ix_action_items_session", "action_items", ["session_id"])
    op.create_index("ix_action_items_status", "action_items", ["status"])


def downgrade():
    op.execute("DROP INDEX IF EXISTS ix_action_items_status")
    op.execute("DROP INDEX IF EXISTS ix_action_items_session")
    op.drop_table("action_items")
