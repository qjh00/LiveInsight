"""DEV-38 REQ-38-05：Alembic 0013 为 runs 增加拼装后 Prompt 指纹列（先红）。"""
from __future__ import annotations

import sqlite3

from tests.conftest import make_settings


def test_migration_0013_adds_prompt_assembled_columns(tmp_path):
    from liveinsight.adapters.db.migrations import upgrade_to_head

    settings = make_settings(tmp_path)
    upgrade_to_head(settings)
    conn = sqlite3.connect(str(settings.db_path))
    try:
        cols = {r[1]: r for r in conn.execute("PRAGMA table_info(runs)").fetchall()}
    finally:
        conn.close()
    assert "prompt_assembled_sha256" in cols
    assert "merge_prompt_assembled_sha256" in cols
    # 可空（nullable=0 表示 NOT NULL，PRAGMA 第 3 列为 notnull）
    assert cols["prompt_assembled_sha256"][3] == 0
    assert cols["merge_prompt_assembled_sha256"][3] == 0


def test_migration_0013_is_idempotent_with_upgrade_head(tmp_path):
    from liveinsight.adapters.db.migrations import upgrade_to_head

    settings = make_settings(tmp_path)
    upgrade_to_head(settings)
    upgrade_to_head(settings)  # 幂等，不应重复 ALTER 报错
