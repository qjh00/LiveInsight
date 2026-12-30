"""DEV-35 ENT-T1c：API Key 仓储单元测试（SQLAlchemy Core）。"""
from __future__ import annotations

import time

import pytest

from liveinsight.adapters.db.engine import create_engine
from liveinsight.adapters.db.migrations import upgrade_to_head
from tests.conftest import make_settings


_FAKE_SALT = "a" * 32
_FAKE_SALTED = "b" * 64


@pytest.fixture
def api_key_repo(tmp_path):
    from liveinsight.adapters.db.repositories_api_keys import (
        SqlApiKeyRepository, SqlApiAuditLogRepository,
    )

    settings = make_settings(tmp_path)
    upgrade_to_head(settings)
    engine = create_engine(settings)
    return SqlApiKeyRepository(engine), SqlApiAuditLogRepository(engine)


def _insert_key(repo, key_id, name, is_active=1, expires_at=None):
    repo.create(
        key_id=key_id, name=name,
        key_hash=f"hash_{key_id}", key_salt=_FAKE_SALT,
        key_salted_hash=_FAKE_SALTED,
        key_prefix="li_xxxx",
        created_at=time.time(),
        is_active=is_active, expires_at=expires_at,
    )


# ============================================================
# api_keys CRUD
# ============================================================

def test_create_and_get(api_key_repo):
    repo, _ = api_key_repo
    _insert_key(repo, "ak_001", "test key")
    row = repo.get_by_key_id("ak_001")
    assert row is not None
    assert row["name"] == "test key"
    assert row["is_active"] == 1


def test_get_by_lookup_hash(api_key_repo):
    repo, _ = api_key_repo
    _insert_key(repo, "ak_001", "k")
    row = repo.get_by_lookup_hash("hash_ak_001")
    assert row is not None
    assert row["key_id"] == "ak_001"


def test_get_by_lookup_hash_not_found(api_key_repo):
    repo, _ = api_key_repo
    assert repo.get_by_lookup_hash("nonexistent") is None


def test_list_all(api_key_repo):
    repo, _ = api_key_repo
    _insert_key(repo, "ak_1", "n1")
    _insert_key(repo, "ak_2", "n2")
    rows = repo.list_all()
    assert len(rows) == 2


def test_list_active_only(api_key_repo):
    repo, _ = api_key_repo
    _insert_key(repo, "ak_1", "active", is_active=1)
    _insert_key(repo, "ak_2", "disabled", is_active=0)
    rows = repo.list_active()
    assert len(rows) == 1
    assert rows[0]["key_id"] == "ak_1"


def test_disable_key(api_key_repo):
    repo, _ = api_key_repo
    _insert_key(repo, "ak_1", "n", is_active=1)
    repo.disable("ak_1")
    row = repo.get_by_key_id("ak_1")
    assert row["is_active"] == 0


def test_update_last_used(api_key_repo):
    repo, _ = api_key_repo
    _insert_key(repo, "ak_1", "n")
    repo.touch_last_used("ak_1", 999.0)
    row = repo.get_by_key_id("ak_1")
    assert row["last_used_at"] == 999.0


def test_count_active(api_key_repo):
    repo, _ = api_key_repo
    assert repo.count_active() == 0
    _insert_key(repo, "ak_1", "a", is_active=1)
    _insert_key(repo, "ak_2", "d", is_active=0)
    assert repo.count_active() == 1


# ============================================================
# api_audit_logs CRUD
# ============================================================

def test_insert_audit_and_list(api_key_repo):
    _, audit = api_key_repo
    audit.create(
        audit_id="au_1", api_key_id="ak_1", method="POST",
        path="/api/v1/analyze/x", status_code=200, duration_ms=500,
        created_at=100.0,
    )
    rows = audit.list_by_key("ak_1", limit=10)
    assert len(rows) == 1
    assert rows[0]["status_code"] == 200
    assert rows[0]["path"] == "/api/v1/analyze/x"


def test_list_by_key_limit(api_key_repo):
    _, audit = api_key_repo
    for i in range(5):
        audit.create(
            audit_id=f"au_{i}", api_key_id="ak_1", method="GET",
            path="/api/v1/sessions", status_code=200, duration_ms=10,
            created_at=float(i),
        )
    rows = audit.list_by_key("ak_1", limit=3)
    assert len(rows) == 3


def test_list_by_time_range(api_key_repo):
    _, audit = api_key_repo
    audit.create(audit_id="au_1", api_key_id="ak_1", method="GET",
                 path="/a", status_code=200, duration_ms=1, created_at=100.0)
    audit.create(audit_id="au_2", api_key_id="ak_1", method="GET",
                 path="/b", status_code=200, duration_ms=1, created_at=200.0)
    audit.create(audit_id="au_3", api_key_id="ak_1", method="GET",
                 path="/c", status_code=200, duration_ms=1, created_at=300.0)
    rows = audit.list_by_range(from_at=150.0, to_at=250.0)
    paths = {r["path"] for r in rows}
    assert paths == {"/b"}
