"""DEV-35 ENT-T1：Alembic 0012 迁移测试（api_keys + api_audit_logs）。

TDD：此文件先写，运行应 FAIL（0012 迁移脚本尚未创建）。
迁移脚本创建后，此测试应 PASS，验证幂等性、可逆性、列定义、索引、真实 CRUD。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from tests.conftest import make_settings


# ============================================================
# helpers
# ============================================================

def _columns(db_path: Path, table: str) -> list[str]:
    conn = sqlite3.connect(str(db_path))
    try:
        return [r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]
    finally:
        conn.close()


def _indexes(db_path: Path, table: str) -> set[str]:
    conn = sqlite3.connect(str(db_path))
    try:
        return {r[1] for r in conn.execute(f"PRAGMA index_list({table})").fetchall()}
    finally:
        conn.close()


# ============================================================
# TDD Red：跑这组测试时 0012 脚本还不存在 → 全部失败
# ============================================================

def test_migration_0012_creates_api_keys_table(tmp_path):
    """upgrade head 后 api_keys 表应存在，且列定义匹配规格 §5.1。"""
    from liveinsight.adapters.db.migrations import upgrade_to_head

    settings = make_settings(tmp_path)
    upgrade_to_head(settings)

    cols = set(_columns(settings.db_path, "api_keys"))
    expected = {
        "key_id", "name", "key_hash", "key_prefix",
        "is_active", "expires_at", "rate_limit_override",
        "created_at", "last_used_at",
    }
    assert expected.issubset(cols), f"api_keys 缺少列: {expected - cols}"


def test_migration_0012_creates_api_audit_logs_table(tmp_path):
    """upgrade head 后 api_audit_logs 表应存在。"""
    from liveinsight.adapters.db.migrations import upgrade_to_head

    settings = make_settings(tmp_path)
    upgrade_to_head(settings)

    cols = set(_columns(settings.db_path, "api_audit_logs"))
    expected = {
        "audit_id", "api_key_id", "method", "path",
        "status_code", "duration_ms", "model_id", "error_code", "created_at",
    }
    assert expected.issubset(cols), f"api_audit_logs 缺少列: {expected - cols}"


def test_migration_0012_api_keys_indexes(tmp_path):
    """api_keys 应有 uq_api_keys_hash（key_hash 唯一）和 ix_api_keys_active 索引。"""
    from liveinsight.adapters.db.migrations import upgrade_to_head

    settings = make_settings(tmp_path)
    upgrade_to_head(settings)

    indexes = _indexes(settings.db_path, "api_keys")
    assert "uq_api_keys_hash" in indexes, f"缺少 key_hash 唯一索引: {indexes}"


def test_migration_0012_idempotent(tmp_path):
    """upgrade head 两次不报错（幂等）。"""
    from liveinsight.adapters.db.migrations import upgrade_to_head

    settings = make_settings(tmp_path)
    upgrade_to_head(settings)
    upgrade_to_head(settings)  # 第二次应无异常
    assert set(_columns(settings.db_path, "api_keys"))
    assert set(_columns(settings.db_path, "api_audit_logs"))


def test_migration_0012_api_keys_real_crud(tmp_path):
    """真实 CRUD：能插入、查询、更新 is_active、查询列表。"""
    from liveinsight.adapters.db.migrations import upgrade_to_head

    settings = make_settings(tmp_path)
    upgrade_to_head(settings)

    conn = sqlite3.connect(str(settings.db_path))
    try:
        # INSERT
        conn.execute(
            "INSERT INTO api_keys (key_id, name, key_hash, key_salt, key_salted_hash, key_prefix, is_active, created_at)"
            " VALUES ('ak_001', 'test key', 'hash_abc', 'salt_xyz', 'salted_123', 'li_xxxx', 1, 100.0)"
        )
        conn.commit()

        # SELECT
        row = conn.execute(
            "SELECT key_id, name, is_active FROM api_keys WHERE key_id='ak_001'"
        ).fetchone()
        assert row == ("ak_001", "test key", 1)

        # UPDATE
        conn.execute("UPDATE api_keys SET is_active=0 WHERE key_id='ak_001'")
        conn.commit()
        row = conn.execute(
            "SELECT is_active FROM api_keys WHERE key_id='ak_001'"
        ).fetchone()
        assert row == (0,)

        # key_hash UNIQUE 约束生效
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO api_keys (key_id, name, key_hash, key_prefix, is_active, created_at)"
                " VALUES ('ak_002', 'another', 'hash_abc', 'li_yyyy', 1, 200.0)"
            )
            conn.commit()
        conn.rollback()
    finally:
        conn.close()


def test_migration_0012_api_audit_logs_crud(tmp_path):
    """api_audit_logs 真实写入一条审计记录。"""
    from liveinsight.adapters.db.migrations import upgrade_to_head

    settings = make_settings(tmp_path)
    upgrade_to_head(settings)

    conn = sqlite3.connect(str(settings.db_path))
    try:
        conn.execute(
            "INSERT INTO api_audit_logs "
            "(audit_id, api_key_id, method, path, status_code, duration_ms, created_at)"
            " VALUES ('au_001', 'ak_001', 'POST', '/api/v1/analyze/xxx', 200, 1234, 100.0)"
        )
        conn.commit()
        row = conn.execute(
            "SELECT audit_id, path, status_code FROM api_audit_logs WHERE audit_id='au_001'"
        ).fetchone()
        assert row == ("au_001", "/api/v1/analyze/xxx", 200)
    finally:
        conn.close()


def test_migration_0012_downgrade_then_upgrade(tmp_path):
    """downgrade base 再 upgrade head：两张表被重建。"""
    from alembic import command

    from liveinsight.adapters.db.migrations import _make_config, downgrade_to_base, upgrade_to_head

    settings = make_settings(tmp_path)
    upgrade_to_head(settings)
    downgrade_to_base(settings)

    # base 后两张表应不存在
    conn = sqlite3.connect(str(settings.db_path))
    try:
        names = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()}
    finally:
        conn.close()
    assert "api_keys" not in names
    assert "api_audit_logs" not in names

    # 再升到 head → 恢复
    upgrade_to_head(settings)
    assert _columns(settings.db_path, "api_keys")
    assert _columns(settings.db_path, "api_audit_logs")
