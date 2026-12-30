"""0012：api_keys（对外 API Key 管理）+ api_audit_logs（调用审计）。

Revision ID: 0012_api_keys
Revises: 0011_action_items
Create Date: 2026-12-14

背景：
  DEV-35 ENT-T1：FR-ENT-001 私有化部署 + 对外 API。
  对外 API 需要独立的 API Key 鉴权机制（区别于内部启动令牌）。
  API Key 本身 + 所有 API 调用审计记录都需要持久化。

表结构：
  api_keys
    key_id               TEXT PRIMARY KEY               -- ak_ + uuid[:12]
    name                 TEXT NOT NULL                  -- 用户备注
    key_hash             TEXT NOT NULL UNIQUE           -- SHA-256(salt+key)，永不存储明文
    key_prefix           TEXT NOT NULL                  -- li_xxxx... 前缀，方便展示
    is_active            INTEGER NOT NULL DEFAULT 1     -- 1=启用 0=禁用
    expires_at           REAL NULL                      -- epoch 秒，NULL=永不过期
    rate_limit_override  INTEGER NULL                   -- NULL=全局默认 100 req/min
    created_at           REAL NOT NULL
    last_used_at         REAL NULL

  api_audit_logs
    audit_id      TEXT PRIMARY KEY                   -- au_ + uuid[:12]
    api_key_id    TEXT NOT NULL                      -- → api_keys.key_id
    method        TEXT NOT NULL                      -- GET/POST/...
    path          TEXT NOT NULL
    status_code   INTEGER NOT NULL
    duration_ms   INTEGER NOT NULL
    model_id      TEXT NULL
    error_code    TEXT NULL
    created_at    REAL NOT NULL

幂等设计：
  用 _table_exists 检查再 create，避免 models.py create_all 已经建好的冲突。
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0012_api_keys"
down_revision: Union[str, None] = "0011_action_items"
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

    # ---- api_keys ----
    if not _table_exists(conn, "api_keys"):
        op.create_table(
            "api_keys",
            sa.Column("key_id", sa.Text, primary_key=True),
            sa.Column("name", sa.Text, nullable=False),
            sa.Column("key_hash", sa.Text, nullable=False),        # lookup_hash (无 salt)
            sa.Column("key_salt", sa.Text, nullable=False),
            sa.Column("key_salted_hash", sa.Text, nullable=False), # 恒定时间验证用
            sa.Column("key_prefix", sa.Text, nullable=False),
            sa.Column("is_active", sa.Integer, nullable=False, server_default="1"),
            sa.Column("expires_at", sa.Float, nullable=True),
            sa.Column("rate_limit_override", sa.Integer, nullable=True),
            sa.Column("created_at", sa.Float, nullable=False),
            sa.Column("last_used_at", sa.Float, nullable=True),
        )
        op.create_index("uq_api_keys_hash", "api_keys", ["key_hash"], unique=True)
        op.create_index("ix_api_keys_active", "api_keys", ["is_active"])

    # ---- api_audit_logs ----
    if not _table_exists(conn, "api_audit_logs"):
        op.create_table(
            "api_audit_logs",
            sa.Column("audit_id", sa.Text, primary_key=True),
            sa.Column("api_key_id", sa.Text, nullable=False),
            sa.Column("method", sa.Text, nullable=False),
            sa.Column("path", sa.Text, nullable=False),
            sa.Column("status_code", sa.Integer, nullable=False),
            sa.Column("duration_ms", sa.Integer, nullable=False),
            sa.Column("model_id", sa.Text, nullable=True),
            sa.Column("error_code", sa.Text, nullable=True),
            sa.Column("created_at", sa.Float, nullable=False),
        )
        op.create_index("ix_api_audit_key_time", "api_audit_logs", ["api_key_id", "created_at"])
        op.create_index("ix_api_audit_status", "api_audit_logs", ["status_code"])


def downgrade():
    op.execute("DROP INDEX IF EXISTS ix_api_audit_status")
    op.execute("DROP INDEX IF EXISTS ix_api_audit_key_time")
    op.drop_table("api_audit_logs")
    op.execute("DROP INDEX IF EXISTS ix_api_keys_active")
    op.drop_table("api_keys")
