"""0010：sessions 表新增 owner_name / visibility / share_token（最小化分享功能）。

Revision ID: 0010_session_share
Revises: 0009_radar_snapshots
Create Date: 2026-12-13

背景：
  DEV-SHARE-01：给 Session 生成只读分享链接，团队成员点开就能看。
  不引入多用户体系，仅增加轻量分享出口。

变更：
  sessions 表加 3 列：
    owner_name  TEXT NULL DEFAULT 'local'     — 创建者标识
    visibility  TEXT NOT NULL DEFAULT 'private' — private / shared
    share_token TEXT NULL                    — secrets.token_urlsafe(24) 生成

  新增唯一索引（SQLite 部分唯一约束，share_token 非空时唯一）：
    uq_sessions_share_token ON sessions(share_token) WHERE share_token IS NOT NULL

设计说明：
  本脚本必须幂等（同一 SQLite 数据库被多次 upgrade 不报错）。
  原因：0001_initial 使用 metadata.create_all()，当 models.py 同步新增了这 3 列时，
  全新库从 base 升到 head 的过程中，0001 已经把列建好了，0010 再 ADD COLUMN 会 duplicate。
  因此本脚本在 ADD COLUMN 前先用 PRAGMA table_info(sessions) 检查列是否已存在。
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0010_session_share"
down_revision: Union[str, None] = "0009_radar_snapshots"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _columns(conn, table: str) -> set[str]:
    """返回指定表的当前列名集合。"""
    rows = conn.execute(sa.text(f"PRAGMA table_info({table})")).fetchall()
    return {r[1] for r in rows}


def _indexes(conn, table: str) -> set[str]:
    """返回指定表的当前索引名集合。"""
    rows = conn.execute(sa.text(f"PRAGMA index_list({table})")).fetchall()
    return {r[1] for r in rows}


def upgrade():
    conn = op.get_bind()
    cols = _columns(conn, "sessions")

    # ---- 加 owner_name ----
    if "owner_name" not in cols:
        op.add_column(
            "sessions",
            sa.Column("owner_name", sa.Text, nullable=True, server_default="local"),
        )

    # ---- 加 visibility ----
    if "visibility" not in cols:
        op.add_column(
            "sessions",
            sa.Column("visibility", sa.Text, nullable=False, server_default="private"),
        )

    # ---- 加 share_token ----
    if "share_token" not in cols:
        op.add_column(
            "sessions",
            sa.Column("share_token", sa.Text, nullable=True),
        )

    # ---- 唯一索引（幂等：已存在则跳过）----
    indexes = _indexes(conn, "sessions")
    if "uq_sessions_share_token" not in indexes:
        op.execute(
            sa.text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_sessions_share_token "
                "ON sessions(share_token) WHERE share_token IS NOT NULL"
            )
        )


def downgrade():
    conn = op.get_bind()
    cols = _columns(conn, "sessions")

    op.execute("DROP INDEX IF EXISTS uq_sessions_share_token")
    if "share_token" in cols:
        op.drop_column("sessions", "share_token")
    if "visibility" in cols:
        op.drop_column("sessions", "visibility")
    if "owner_name" in cols:
        op.drop_column("sessions", "owner_name")
