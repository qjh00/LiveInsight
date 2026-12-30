"""initial schema: 创建全部 13 张表 + 约束 + 索引。

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-05

schema 单一事实源 = liveinsight.adapters.db.models.metadata；
用 create_all/drop_all 保证迁移与模型定义永远一致，避免手写两遍出错。
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

from liveinsight.adapters.db.models import metadata

revision: str = "0001_initial"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    metadata.create_all(bind=bind)


def downgrade() -> None:
    bind = op.get_bind()
    metadata.drop_all(bind=bind)
