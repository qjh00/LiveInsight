"""sessions.alias：场次别名列 + 唯一索引（DEV-30 REQ-30-01）。

Revision ID: 0003_session_alias
Revises: 0002_channel_tasks
Create Date: 2026-12-10

schema 单一事实源 = liveinsight.adapters.db.models.metadata（sessions.alias + uq_sessions_alias）；
0001 的 create_all 在新库场景会顺带建出该列与索引，此处按检查结果幂等补齐；
已停留在 0001/0002 的既有库由本迁移加列建索引。downgrade 只删本列与索引，不动其他列。
SQLite 唯一索引允许多个 NULL：未设置别名的场次互不冲突。
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0003_session_alias"
down_revision: Union[str, None] = "0002_channel_tasks"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    cols = {c["name"] for c in insp.get_columns("sessions")}
    if "alias" not in cols:
        op.add_column("sessions", sa.Column("alias", sa.Text(), nullable=True))
    idxs = {i["name"] for i in insp.get_indexes("sessions")}
    if "uq_sessions_alias" not in idxs:
        op.create_index("uq_sessions_alias", "sessions", ["alias"], unique=True)


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    idxs = {i["name"] for i in insp.get_indexes("sessions")}
    if "uq_sessions_alias" in idxs:
        op.drop_index("uq_sessions_alias", table_name="sessions")
    cols = {c["name"] for c in insp.get_columns("sessions")}
    if "alias" in cols:
        op.drop_column("sessions", "alias")
