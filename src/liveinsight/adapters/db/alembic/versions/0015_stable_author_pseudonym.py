"""DEV-47 R-47-02（数据迁移）：历史有 author_id 的评论回填按 author_id 生成的稳定脱敏用户号。

- 有 author_id：`用户` + sha256("author_id:" + author_id.strip()) 前 8 位大写十六进制
- 无 author_id：保持原值（上传/旧兼容）
- 降级：按 author_name 的 4 位昵称哈希恢复旧口径
"""
from __future__ import annotations

import hashlib

import sqlalchemy as sa
from alembic import op

revision = "0015_stable_author_pseudonym"
down_revision = "0014_comments_session_source_index"
branch_labels = None
depends_on = None


def _stable_mask(author_id: str) -> str:
    suffix = hashlib.sha256(f"author_id:{author_id.strip()}".encode("utf-8")).hexdigest()[:8].upper()
    return f"用户{suffix}"


def _legacy_mask(name: str | None) -> str:
    if not name:
        return "用户0000"
    suffix = hashlib.sha256(name.encode("utf-8")).hexdigest()[:4].upper()
    return f"用户{suffix}"


def upgrade() -> None:
    conn = op.get_bind()
    rows = conn.execute(sa.text(
        "SELECT comment_id, author_id FROM comments "
        "WHERE author_id IS NOT NULL AND TRIM(author_id) <> ''"
    )).fetchall()
    for comment_id, author_id in rows:
        conn.execute(
            sa.text("UPDATE comments SET author_name_masked = :masked WHERE comment_id = :cid"),
            {"masked": _stable_mask(str(author_id)), "cid": comment_id},
        )


def downgrade() -> None:
    conn = op.get_bind()
    rows = conn.execute(sa.text(
        "SELECT comment_id, author_name FROM comments "
        "WHERE author_id IS NOT NULL AND TRIM(author_id) <> ''"
    )).fetchall()
    for comment_id, author_name in rows:
        conn.execute(
            sa.text("UPDATE comments SET author_name_masked = :masked WHERE comment_id = :cid"),
            {"masked": _legacy_mask(author_name), "cid": comment_id},
        )
