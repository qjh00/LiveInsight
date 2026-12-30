"""DEV-35 ENT-T1d：API Key 应用服务单元测试。

覆盖：
  - create_api_key：生成明文 + 哈希入库 + 返回一次性明文
  - verify_api_key：哈希查表 + 恒定时间比较 + touch last_used
  - list_api_keys：列表返回（不返回 hash/salt）
  - disable_api_key：禁用
  - 业务规则：最多 5 个有效 key（BR-ENT-007）
"""
from __future__ import annotations

import time

import pytest

from liveinsight.adapters.db.engine import create_engine
from liveinsight.adapters.db.migrations import upgrade_to_head
from tests.conftest import make_settings


@pytest.fixture
def app_svc(tmp_path):
    from liveinsight.adapters.db.repositories_api_keys import (
        SqlApiKeyRepository, SqlApiAuditLogRepository,
    )
    from liveinsight.application.api_keys import ApiKeyAppService

    settings = make_settings(tmp_path)
    upgrade_to_head(settings)
    engine = create_engine(settings)
    return ApiKeyAppService(
        key_repo=SqlApiKeyRepository(engine),
        audit_repo=SqlApiAuditLogRepository(engine),
    )


def test_create_returns_plaintext_once(app_svc):
    """create_api_key 返回 dict 含明文 api_key（只这一次）+ 存储的是 hash。"""
    result = app_svc.create_api_key("my test key")
    assert "api_key" in result
    assert result["api_key"].startswith("li_")
    # key_hash 不应返回给调用方（安全）
    assert "key_hash" not in result
    assert result["key_prefix"].startswith("li_")


def test_create_persists_hash_not_plaintext(app_svc):
    """Repo 存的是 hash 不是明文。"""
    result = app_svc.create_api_key("secret key")
    plaintext = result["api_key"]
    key_id = result["key_id"]

    # 通过内部方法验证（真实场景不该调用内部方法）
    stored = app_svc._repo.get_by_key_id(key_id)
    assert stored is not None
    assert stored["key_hash"] != plaintext  # 存的是 hash
    assert stored["key_prefix"] != plaintext  # 展示前缀也不是完整 key


def test_verify_success(app_svc):
    result = app_svc.create_api_key("k1")
    ok = app_svc.verify_api_key(result["api_key"])
    assert ok is not None
    assert ok["key_id"] == result["key_id"]
    assert ok["is_active"] == 1


def test_verify_wrong_key_returns_none(app_svc):
    app_svc.create_api_key("k1")
    assert app_svc.verify_api_key("li_bad_key_xyz") is None


def test_verify_disabled_key_returns_none(app_svc):
    result = app_svc.create_api_key("k1")
    app_svc.disable_api_key(result["key_id"])
    assert app_svc.verify_api_key(result["api_key"]) is None


def test_verify_expired_key_returns_none(app_svc):
    """expires_at 过去的 key 验证失败。"""
    result = app_svc.create_api_key("k1", expires_at=time.time() - 100)
    assert app_svc.verify_api_key(result["api_key"]) is None


def test_verify_touches_last_used(app_svc):
    result = app_svc.create_api_key("k1")
    app_svc.verify_api_key(result["api_key"])
    # 第二次 verify 应该更新 last_used_at
    stored = app_svc._repo.get_by_key_id(result["key_id"])
    assert stored["last_used_at"] is not None


def test_list_does_not_expose_hash(app_svc):
    app_svc.create_api_key("k1")
    app_svc.create_api_key("k2")
    rows = app_svc.list_api_keys()
    assert len(rows) == 2
    for r in rows:
        assert "key_hash" not in r
        assert "key_prefix" in r  # 只暴露前缀


def test_max_5_active_keys(app_svc):
    """BR-ENT-007：超过 5 个有效 key 拒绝创建。"""
    for i in range(5):
        app_svc.create_api_key(f"k{i}")
    with pytest.raises(ValueError, match="上限"):
        app_svc.create_api_key("k6")

    # 禁用一个后可以再建
    rows = app_svc.list_api_keys()
    app_svc.disable_api_key(rows[0]["key_id"])
    app_svc.create_api_key("k_new")  # 现在 active 还是 5
    # 再建还是不行
    with pytest.raises(ValueError, match="上限"):
        app_svc.create_api_key("k_extra")


def test_disable_nonexistent_key(app_svc):
    """禁用不存在的 key 静默忽略（不报错）。"""
    app_svc.disable_api_key("ak_nonexistent_xyz")  # 不抛异常
