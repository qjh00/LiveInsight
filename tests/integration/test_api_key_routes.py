"""DEV-35 ENT-T1e：API Key 管理路由 + require_api_key 依赖注入的 API 集成测试。"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from tests.conftest import make_settings


@pytest.fixture(autouse=True)
def _force_fake_model():
    """强制 FakeModel，避免启动真实网关。"""
    import os
    os.environ["LIVEINSIGHT_FORCE_FAKE"] = "1"
    yield


@pytest.fixture
def client_and_token(tmp_path):
    from liveinsight.app import create_app

    settings = make_settings(tmp_path)
    app = create_app(settings)
    return TestClient(app, raise_server_exceptions=False), app.state.boot_token


@pytest.fixture
def client(client_and_token):
    return client_and_token[0]


@pytest.fixture
def boot_token(client_and_token):
    return client_and_token[1]


# ============================================================
# 内部管理路由（启动令牌保护）
# ============================================================

def test_create_api_key_requires_boot_token(client):
    from fastapi.testclient import TestClient
    c: TestClient = client

    # 无启动令牌 → 403（SecurityMiddleware 拦截 POST）
    r = c.post("/api/internal/api-keys", json={"name": "test"})
    assert r.status_code == 403


def test_create_api_key_success(client, boot_token):
    """启动令牌正确 → 创建成功，返回明文 api_key。"""
    from fastapi.testclient import TestClient
    c: TestClient = client

    r = c.post(
        "/api/internal/api-keys",
        json={"name": "my-api-key"},
        headers={"X-Session-Token": boot_token},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["key_id"].startswith("ak_")
    assert body["api_key"].startswith("li_")
    assert "key_salt" not in body  # 安全：不返回 salt
    assert "key_hash" not in body  # 安全：不返回 hash
    assert body["key_prefix"].startswith("li_")


def test_create_api_key_too_many(client, boot_token):
    """BR-ENT-007：最多 5 个有效 key。"""
    from fastapi.testclient import TestClient
    c: TestClient = client

    for i in range(5):
        c.post("/api/internal/api-keys", json={"name": f"k{i}"},
               headers={"X-Session-Token": boot_token})
    # 第 6 个应拒绝
    r = c.post("/api/internal/api-keys", json={"name": "k6"},
               headers={"X-Session-Token": boot_token})
    assert r.status_code == 400


def test_list_api_keys(client, boot_token):
    from fastapi.testclient import TestClient
    c: TestClient = client

    # 先建一个
    c.post("/api/internal/api-keys", json={"name": "k1"},
           headers={"X-Session-Token": boot_token})
    # GET 启动令牌保护
    r = c.get("/api/internal/api-keys", headers={"X-Session-Token": boot_token})
    assert r.status_code == 200
    data = r.json()
    assert isinstance(data, list)
    assert len(data) >= 1
    # 安全字段已擦除
    for item in data:
        assert "key_hash" not in item
        assert "key_salt" not in item
        assert "key_salted_hash" not in item


def test_disable_api_key(client, boot_token):
    from fastapi.testclient import TestClient
    c: TestClient = client

    # 创建
    r = c.post("/api/internal/api-keys", json={"name": "k1"},
               headers={"X-Session-Token": boot_token})
    key_id = r.json()["key_id"]

    # 禁用
    r = c.delete(f"/api/internal/api-keys/{key_id}", headers={"X-Session-Token": boot_token})
    assert r.status_code == 200


# ============================================================
# 对外业务路由叠加 API Key 鉴权
# ============================================================

def _create_api_key(client, boot_token):
    """辅助：创建一个 API Key 并返回 (key_id, plaintext)。"""
    r = client.post("/api/internal/api-keys", json={"name": "for-external"},
                    headers={"X-Session-Token": boot_token})
    return r.json()["key_id"], r.json()["api_key"]


def test_external_api_no_key_rejected(client, boot_token):
    """对外写端点无任何令牌 → 403（SecurityMiddleware 的 AUTH_TOKEN_MISSING）。"""
    from fastapi.testclient import TestClient
    c: TestClient = client

    r = c.post("/api/v1/sessions", json={"name": "test"})
    # 没带 Authorization Bearer 也没带 X-Session-Token → SecurityMiddleware 403
    assert r.status_code == 403


def test_external_api_wrong_key_rejected(client, boot_token):
    """错误 API Key → 401。"""
    from fastapi.testclient import TestClient
    c: TestClient = client

    r = c.post(
        "/api/v1/sessions",
        json={"name": "test"},
        headers={"Authorization": "Bearer li_bad_key_xyz"},
    )
    assert r.status_code == 401


def test_external_api_valid_key_accepted(client, boot_token):
    """有效 API Key → 成功处理（200/201 创建会话）。"""
    from fastapi.testclient import TestClient
    c: TestClient = client

    _, plaintext = _create_api_key(c, boot_token)
    r = c.post(
        "/api/v1/sessions",
        json={"name": "test"},
        headers={"Authorization": f"Bearer {plaintext}"},
    )
    assert r.status_code in (200, 201)


def test_external_api_disabled_key_rejected(client, boot_token):
    """已禁用 API Key → 401。"""
    from fastapi.testclient import TestClient
    c: TestClient = client

    key_id, plaintext = _create_api_key(c, boot_token)
    c.delete(f"/api/internal/api-keys/{key_id}", headers={"X-Session-Token": boot_token})
    r = c.post(
        "/api/v1/sessions",
        json={"name": "test"},
        headers={"Authorization": f"Bearer {plaintext}"},
    )
    assert r.status_code == 401


def test_external_api_expired_key_rejected(client, boot_token):
    """过期 API Key → 401。"""
    from fastapi.testclient import TestClient
    c: TestClient = client

    import time
    r = c.post(
        "/api/internal/api-keys",
        json={"name": "expired", "expires_at": time.time() - 100},
        headers={"X-Session-Token": boot_token},
    )
    plaintext = r.json()["api_key"]
    r = c.post(
        "/api/v1/sessions",
        json={"name": "test"},
        headers={"Authorization": f"Bearer {plaintext}"},
    )
    assert r.status_code == 401
