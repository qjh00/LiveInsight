"""0014：comments 表新增 (session_id, source_type) 覆盖索引（DEV-43 R-43-02，D-43-2 门禁获批）。

Revision ID: 0014_comments_session_source_index
Revises: 0013_prompt_assembled_fingerprint
Create Date: 2026-12-20

背景：
  零 schema 优化后 /analysis 在固定数据集 A 上中位仍 >31.7ms 目标；主来源统计
  `GROUP BY session_id, source_type` 需回表读取 source_type。新增仅索引迁移，
  不改表字段与数据；downgrade 只删除该索引。
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op


revision: str = "0014_comments_session_source_index"
down_revision: Union[str, None] = "0013_prompt_assembled_fingerprint"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade():
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_comments_session_source "
        "ON comments (session_id, source_type)"
    )


def downgrade():
    op.execute("DROP INDEX IF EXISTS ix_comments_session_source")
