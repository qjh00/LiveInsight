"""channel_tasks: 渠道事件 ↔ 任务 ↔ 回复位置 关联表（DEV-29 REQ-29-01）。

Revision ID: 0002_channel_tasks
Revises: 0001_initial
Create Date: 2026-12-10

schema 单一事实源 = liveinsight.adapters.db.models.metadata（channel_tasks）；
0001 的 create_all 在新库场景会顺带建出 metadata 中的新表，此处 checkfirst 保证幂等；
已停留在 0001 的既有库由本迁移补建。downgrade 只删本表，不动其他表。
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

from liveinsight.adapters.db import models

revision: str = "0002_channel_tasks"
down_revision: Union[str, None] = "0001_initial"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    models.channel_tasks.create(bind=bind, checkfirst=True)


def downgrade() -> None:
    bind = op.get_bind()
    models.channel_tasks.drop(bind=bind, checkfirst=True)
