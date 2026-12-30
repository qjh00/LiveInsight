"""Alembic 迁移集成测试：空库升级、幂等、可逆、版本校验、目标路径隔离。"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from tests.conftest import make_settings

EXPECTED_TABLES = {
    "sessions",
    "import_batches",
    "import_rejections",
    "comments",
    "runs",
    "run_chunks",
    "snapshots",
    "snapshot_comments",
    "conclusions",
    "citations",
    "reports",
    "deletion_audits",
    "settings",
    "alembic_version",
    # DEV-32 同房间多场对比
    "compare_runs",
    "compare_run_inputs",
    "compare_conclusions",
    "compare_citations",
}


def _tables(db_path: Path) -> set[str]:
    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    finally:
        conn.close()
    return {r[0] for r in rows}


def _unique_indexes_on_comments(db_path: Path) -> list[str]:
    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute("PRAGMA index_list(comments)").fetchall()
        names = []
        for row in rows:
            # (seq, name, unique, origin, partial)
            if row[2]:  # unique
                names.append(row[1])
    finally:
        conn.close()
    return names


def test_upgrade_head_creates_all_tables(tmp_path):
    from liveinsight.adapters.db.migrations import upgrade_to_head

    settings = make_settings(tmp_path)
    upgrade_to_head(settings)
    tables = _tables(settings.db_path)
    assert EXPECTED_TABLES.issubset(tables), f"缺少表: {EXPECTED_TABLES - tables}"


def test_comments_has_unique_session_dedup(tmp_path):
    from liveinsight.adapters.db.migrations import upgrade_to_head

    settings = make_settings(tmp_path)
    upgrade_to_head(settings)
    uniq = _unique_indexes_on_comments(settings.db_path)
    assert uniq, "comments 缺少唯一索引"
    # 验证唯一索引覆盖 session_id, dedup_key
    conn = sqlite3.connect(str(settings.db_path))
    try:
        found = False
        for name in uniq:
            cols = [r[2] for r in conn.execute(f"PRAGMA index_info({name})").fetchall()]
            if cols == ["session_id", "dedup_key"] or cols == ["dedup_key", "session_id"]:
                found = True
        assert found, f"唯一索引未覆盖 (session_id, dedup_key): {uniq}"
    finally:
        conn.close()


def test_upgrade_head_is_idempotent(tmp_path):
    from liveinsight.adapters.db.migrations import upgrade_to_head

    settings = make_settings(tmp_path)
    upgrade_to_head(settings)
    tables_before = _tables(settings.db_path)
    upgrade_to_head(settings)  # 第二次应不报错
    assert _tables(settings.db_path) == tables_before


def test_downgrade_then_upgrade_reversible(tmp_path):
    from liveinsight.adapters.db.migrations import downgrade_to_base, upgrade_to_head

    settings = make_settings(tmp_path)
    upgrade_to_head(settings)
    downgrade_to_base(settings)
    # base 后应只剩 alembic_version（或空）
    tables = _tables(settings.db_path)
    assert not (EXPECTED_TABLES - {"alembic_version"}).issubset(tables), \
        f"downgrade 后业务表未清除: {tables}"
    upgrade_to_head(settings)
    assert EXPECTED_TABLES.issubset(_tables(settings.db_path))


def test_migration_0003_sessions_alias_column_and_unique_index(tmp_path):
    """REQ-30-01 A-30-01-7：sessions.alias 列 + 唯一索引；NULL 多行不冲突；既有表不受影响。"""
    from liveinsight.adapters.db.migrations import upgrade_to_head

    settings = make_settings(tmp_path)
    upgrade_to_head(settings)
    conn = sqlite3.connect(str(settings.db_path))
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(sessions)").fetchall()]
        assert "alias" in cols, f"sessions 缺少 alias 列: {cols}"

        indexes = conn.execute("PRAGMA index_list(sessions)").fetchall()
        uniq = {row[1]: row[2] for row in indexes if row[2]}
        assert "uq_sessions_alias" in uniq, f"缺少别名唯一索引: {uniq}"
        idx_cols = [r[2] for r in conn.execute("PRAGMA index_info(uq_sessions_alias)").fetchall()]
        assert idx_cols == ["alias"]

        # 唯一约束真实生效 + NULL 多行不冲突
        conn.execute(
            "INSERT INTO sessions (session_id, name, platform, created_at, updated_at, alias)"
            " VALUES ('ses_m1','a','douyin',1,1,NULL)"
        )
        conn.execute(
            "INSERT INTO sessions (session_id, name, platform, created_at, updated_at, alias)"
            " VALUES ('ses_m2','b','douyin',1,1,NULL)"
        )
        conn.execute(
            "INSERT INTO sessions (session_id, name, platform, created_at, updated_at, alias)"
            " VALUES ('ses_m3','c','douyin',1,1,'dup')"
        )
        conn.commit()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO sessions (session_id, name, platform, created_at, updated_at, alias)"
                " VALUES ('ses_m4','d','douyin',1,1,'dup')"
            )
        conn.rollback()
    finally:
        conn.close()

    # 既有表集合不受影响（不新增表、不动其他表；channel_tasks 等既有表照常存在）
    assert EXPECTED_TABLES.issubset(_tables(settings.db_path))


def test_migration_check_fails_on_version_mismatch(tmp_path):
    from liveinsight.adapters.db.migrations import upgrade_to_head
    from liveinsight.runtime import AlembicMigrationCheck

    settings = make_settings(tmp_path)
    upgrade_to_head(settings)
    # 篡改版本号模拟不匹配
    conn = sqlite3.connect(str(settings.db_path))
    try:
        conn.execute("UPDATE alembic_version SET version_num = 'deadbeef'")
        conn.commit()
    finally:
        conn.close()
    result = AlembicMigrationCheck(settings).check()
    assert result.ok is False
    assert result.name == "migration"


def test_migration_targets_only_configured_db_path(tmp_path):
    """迁移只操作 settings.db_path，不触碰工作区外或旧项目路径。"""
    from liveinsight.adapters.db.migrations import upgrade_to_head

    settings = make_settings(tmp_path)
    upgrade_to_head(settings)
    assert settings.db_path.exists()
    assert str(settings.db_path).startswith(str(tmp_path))


def test_migration_0004_runs_thread_columns(tmp_path):
    """REQ-31-01 A-31-01-8：runs 新增 thread_id/turn_no/question 三列；既有行完好；可回退。"""
    from alembic import command

    from liveinsight.adapters.db.migrations import _make_config, upgrade_to_head

    settings = make_settings(tmp_path)
    upgrade_to_head(settings)

    # 先回退到 0003，模拟"迁移前"的既有库并插入一条旧 run
    command.downgrade(_make_config(settings), "0003_session_alias")
    conn = sqlite3.connect(str(settings.db_path))
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(runs)").fetchall()]
        assert "thread_id" not in cols, f"0003 不应有 thread_id: {cols}"
        conn.execute(
            "INSERT INTO runs (run_id, session_id, run_type, status, started_at)"
            " VALUES ('run_legacy','ses_l','qa','succeeded',100.0)"
        )
        conn.commit()
    finally:
        conn.close()

    # 升到 head：三列出现 + 既有行数据完好（新列 NULL）
    upgrade_to_head(settings)
    conn = sqlite3.connect(str(settings.db_path))
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(runs)").fetchall()]
        for col in ("thread_id", "turn_no", "question"):
            assert col in cols, f"runs 缺少 {col}: {cols}"
        row = conn.execute(
            "SELECT session_id, run_type, status, thread_id, turn_no, question"
            " FROM runs WHERE run_id='run_legacy'"
        ).fetchone()
        assert row[:3] == ("ses_l", "qa", "succeeded"), f"既有行被破坏: {row}"
        assert row[3] is None and row[4] is None and row[5] is None, f"新列应为 NULL: {row}"

        # 新列真实可写
        conn.execute(
            "INSERT INTO runs (run_id, session_id, run_type, status, started_at,"
            " thread_id, turn_no, question)"
            " VALUES ('run_new','ses_l','qa','queued',200.0,'thr_abc',3,'价格问题')"
        )
        conn.commit()
        row2 = conn.execute(
            "SELECT thread_id, turn_no, question FROM runs WHERE run_id='run_new'"
        ).fetchone()
        assert row2 == ("thr_abc", 3, "价格问题")
    finally:
        conn.close()

    # 幂等：重复 upgrade 不报错、不重复加列
    upgrade_to_head(settings)

    # downgrade 到 0003：三列被移除
    command.downgrade(_make_config(settings), "0003_session_alias")
    conn = sqlite3.connect(str(settings.db_path))
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(runs)").fetchall()]
        assert "thread_id" not in cols and "turn_no" not in cols and "question" not in cols
    finally:
        conn.close()

    # 既有表集合不受影响（此处 DB 处于 0003 修订；0005 引入的 compare_* 表在 0003 不应存在）
    head_only_tables = {
        "compare_runs", "compare_run_inputs", "compare_conclusions", "compare_citations",
    }
    assert (EXPECTED_TABLES - head_only_tables).issubset(_tables(settings.db_path))
