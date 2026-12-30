"""DEV-43 R-43-02（D-43-2 门禁获批）：Alembic 0014 仅新增 comments(session_id, source_type) 覆盖索引。"""
from __future__ import annotations

import sqlite3

from alembic import command

from tests.conftest import make_settings


def _indexes(db_path) -> dict[str, list[str]]:
    conn = sqlite3.connect(str(db_path))
    try:
        out = {}
        for row in conn.execute("PRAGMA index_list(comments)").fetchall():
            name = row[1]
            cols = [r[2] for r in conn.execute(f"PRAGMA index_info({name})").fetchall()]
            out[name] = cols
    finally:
        conn.close()
    return out


def _seed_minimal(db_path) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "insert into sessions (session_id, name, platform, created_at, updated_at) "
            "values ('ses_idx', '索引测试', 'douyin', 1, 1)"
        )
        conn.execute(
            "insert into import_batches (batch_id, session_id, source_type, status, imported_at, "
            "total_rows, accepted_rows, rejected_rows, dedup_rows) "
            "values ('bat_idx', 'ses_idx', 'csv_upload', 'done', 1, 2, 2, 0, 0)"
        )
        for i in range(2):
            conn.execute(
                "insert into comments (comment_id, session_id, batch_id, source, source_type, "
                "channel_id, author_name, author_name_masked, content, content_norm, occurred_at, "
                "dedup_key, created_at) values (?, 'ses_idx', 'bat_idx', 'upload', 'csv_upload', "
                "'ch', 'u', 'u*', 'c', 'c', ?, ?, 1)",
                (f"cm_{i}", 100 + i, f"dk_{i}"),
            )
        conn.commit()
    finally:
        conn.close()


def test_migration_0014_index_upgrade_downgrade_and_data_preserved(tmp_path):
    from liveinsight.adapters.db import migrations

    settings = make_settings(tmp_path)
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    cfg = migrations._make_config(settings)
    command.upgrade(cfg, "0013_prompt_assembled_fingerprint")
    # 0001 的 create_all 会用最新 models 建索引；这里手工删除以模拟 0014 之前的历史库
    conn = sqlite3.connect(str(settings.db_path))
    try:
        conn.execute("DROP INDEX IF EXISTS ix_comments_session_source")
        conn.commit()
    finally:
        conn.close()
    _seed_minimal(settings.db_path)
    assert "ix_comments_session_source" not in _indexes(settings.db_path)

    command.upgrade(cfg, "head")
    idx = _indexes(settings.db_path)
    assert idx.get("ix_comments_session_source") == ["session_id", "source_type"]
    # 重复 upgrade 幂等
    command.upgrade(cfg, "head")
    idx = _indexes(settings.db_path)
    assert idx.get("ix_comments_session_source") == ["session_id", "source_type"]

    conn = sqlite3.connect(str(settings.db_path))
    try:
        assert conn.execute("select count(*) from comments").fetchone()[0] == 2
        # 查询计划使用覆盖索引（不要求排序方向，仅检查使用了该索引）
        plan = " ".join(
            str(r) for r in conn.execute(
                "EXPLAIN QUERY PLAN SELECT session_id, source_type, count(*) FROM comments "
                "WHERE session_id IN ('ses_idx') GROUP BY session_id, source_type"
            ).fetchall()
        )
        assert "ix_comments_session_source" in plan, plan
    finally:
        conn.close()

    command.downgrade(cfg, "0013_prompt_assembled_fingerprint")
    idx = _indexes(settings.db_path)
    assert "ix_comments_session_source" not in idx
    conn = sqlite3.connect(str(settings.db_path))
    try:
        assert conn.execute("select count(*) from comments").fetchone()[0] == 2
    finally:
        conn.close()
    # 再次 upgrade 可恢复
    command.upgrade(cfg, "head")
    assert "ix_comments_session_source" in _indexes(settings.db_path)
