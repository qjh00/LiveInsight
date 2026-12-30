"""0013：runs 表新增拼装后 Prompt 指纹两列（DEV-38 REQ-38-05）。

Revision ID: 0013_prompt_assembled_fingerprint
Revises: 0012_api_keys
Create Date: 2026-12-19

背景：
  模板 SHA-256 无法区分输入数据格式/内容变化；评估与审计需要记录拼装后完整提示词指纹。
  方案 A（用户确认）：runs 表新增可空列，历史运行保持 NULL。

列：
  prompt_assembled_sha256         TEXT NULL  -- Map 各块拼装后指纹的组合 SHA-256
  merge_prompt_assembled_sha256   TEXT NULL  -- Reduce 拼装后完整提示词 SHA-256

幂等：SQLite 已存在列时跳过（兼容 create_all 或重复 upgrade）。
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0013_prompt_assembled_fingerprint"
down_revision: Union[str, None] = "0012_api_keys"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _column_exists(conn, table: str, column: str) -> bool:
    rows = conn.execute(sa.text(f"PRAGMA table_info({table})")).fetchall()
    return any(r[1] == column for r in rows)


def upgrade():
    conn = op.get_bind()
    if not _column_exists(conn, "runs", "prompt_assembled_sha256"):
        op.add_column("runs", sa.Column("prompt_assembled_sha256", sa.Text(), nullable=True))
    if not _column_exists(conn, "runs", "merge_prompt_assembled_sha256"):
        op.add_column("runs", sa.Column("merge_prompt_assembled_sha256", sa.Text(), nullable=True))


def downgrade():
    conn = op.get_bind()
    if _column_exists(conn, "runs", "merge_prompt_assembled_sha256"):
        op.drop_column("runs", "merge_prompt_assembled_sha256")
    if _column_exists(conn, "runs", "prompt_assembled_sha256"):
        op.drop_column("runs", "prompt_assembled_sha256")
