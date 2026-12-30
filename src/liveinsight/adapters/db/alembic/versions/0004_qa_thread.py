"""runs.thread_id/turn_no/question：多轮追问线程字段（DEV-31 REQ-31-01）。

Revision ID: 0004_qa_thread
Revises: 0003_session_alias
Create Date: 2026-12-10

schema 单一事实源 = liveinsight.adapters.db.models.metadata（runs.thread_id/turn_no/question
+ ix_runs_thread_id）；0001 的 create_all 在新库场景会顺带建出这些列与索引，
此处按检查结果幂等补齐；已停留在 0001~0003 的既有库由本迁移加列建索引。

三列均 nullable：旧 run（含主题分析）保持 NULL；仅 QA run 写入线程字段。
downgrade 只删本列与索引，不动其他列。
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0004_qa_thread"
down_revision: Union[str, None] = "0003_session_alias"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    cols = {c["name"] for c in insp.get_columns("runs")}
    if "thread_id" not in cols:
        op.add_column("runs", sa.Column("thread_id", sa.Text(), nullable=True))
    if "turn_no" not in cols:
        op.add_column("runs", sa.Column("turn_no", sa.Integer(), nullable=True))
    if "question" not in cols:
        op.add_column("runs", sa.Column("question", sa.Text(), nullable=True))
    idxs = {i["name"] for i in insp.get_indexes("runs")}
    if "ix_runs_thread_id" not in idxs:
        op.create_index("ix_runs_thread_id", "runs", ["thread_id"])


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    idxs = {i["name"] for i in insp.get_indexes("runs")}
    if "ix_runs_thread_id" in idxs:
        op.drop_index("ix_runs_thread_id", table_name="runs")
    cols = {c["name"] for c in insp.get_columns("runs")}
    if "question" in cols:
        op.drop_column("runs", "question")
    if "turn_no" in cols:
        op.drop_column("runs", "turn_no")
    if "thread_id" in cols:
        op.drop_column("runs", "thread_id")
