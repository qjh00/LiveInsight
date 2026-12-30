"""真实采集 API 路由集成测试（FR-COL-001 合规占位版）。

覆盖：
  合规开关 off → 写端点 403 COLLECTION_DISABLED（令牌中间件放行后被路由拦截）
  合规开关 on → start/stop/status 正常流转
  session 不存在 → start 404 SESSION_NOT_FOUND
  GET 只读端点（status + session 列表）即使开关 off 也放行
"""
from __future__ import annotations

import time
import uuid

import pytest
from fastapi.testclient import TestClient

from liveinsight.adapters.db.repositories import SqlSessionRepository
from liveinsight.app import create_app
from liveinsight.domain.models import Session
from tests.conftest import make_settings


# ======================================================================== fixtures

@pytest.fixture()
def gate_off_app(tmp_path):
    settings = make_settings(tmp_path, allow_real_collection=False)
    return create_app(settings=settings)


@pytest.fixture()
def gate_on_app(tmp_path):
    settings = make_settings(tmp_path, allow_real_collection=True)
    return create_app(settings=settings)


@pytest.fixture()
def token(gate_off_app):
    return {"X-Session-Token": gate_off_app.state.boot_token}


@pytest.fixture()
def token_on(gate_on_app):
    return {"X-Session-Token": gate_on_app.state.boot_token}


@pytest.fixture()
def session_id(gate_on_app):
    repo = SqlSessionRepository(gate_on_app.state.engine)
    sid = f"ses_{uuid.uuid4().hex[:12]}"
    repo.create(Session(
        session_id=sid, name="API 测试场", platform="web",
        created_at=time.time(), updated_at=time.time(),
    ))
    return sid


# ======================================================================== 合规拦截

class TestCollectionGate:

    def test_start_rejected_when_gate_off(self, gate_off_app, token):
        client = TestClient(gate_off_app)
        r = client.post("/api/v1/collections/session_dummy/start", headers=token)
        assert r.status_code == 403
        assert r.json()["code"] == "COLLECTION_DISABLED"

    def test_stop_rejected_when_gate_off(self, gate_off_app, token):
        client = TestClient(gate_off_app)
        r = client.post("/api/v1/collections/session_dummy/collector_dummy/stop", headers=token)
        assert r.status_code == 403
        assert r.json()["code"] == "COLLECTION_DISABLED"

    def test_get_status_not_blocked_by_gate(self, gate_off_app):
        """路由层只拦截 start/stop，只读 GET 端点放行。"""
        client = TestClient(gate_off_app)
        r = client.get("/api/v1/collections/col_unknown")
        if r.status_code == 403:
            assert r.json().get("code") != "COLLECTION_DISABLED"


# ======================================================================== 端到端流转

class TestCollectionE2E:

    def test_start_then_stop_flow(self, gate_on_app, token_on, session_id):
        client = TestClient(gate_on_app)
        sid = session_id

        r1 = client.post(f"/api/v1/collections/{sid}/start", headers=token_on)
        assert r1.status_code == 201
        collector_id = r1.json()["collector_id"]

        time.sleep(0.8)

        r2 = client.get(f"/api/v1/collections/{collector_id}")
        assert r2.status_code == 200
        status = r2.json()
        assert status["collector_status"] in ("running", "gapped")

        r3 = client.post(f"/api/v1/collections/{sid}/{collector_id}/stop", headers=token_on)
        assert r3.status_code == 200
        assert r3.json()["collector_id"] == collector_id

    def test_start_session_not_found(self, gate_on_app, token_on):
        client = TestClient(gate_on_app)
        r = client.post("/api/v1/collections/does_not_exist/start", headers=token_on)
        assert r.status_code == 404
        assert r.json()["code"] == "SESSION_NOT_FOUND"

    def test_session_collections_list(self, gate_on_app, token_on, session_id):
        client = TestClient(gate_on_app)
        sid = session_id

        r1 = client.post(f"/api/v1/collections/{sid}/start", headers=token_on)
        cid = r1.json()["collector_id"]
        time.sleep(0.6)
        client.post(f"/api/v1/collections/{sid}/{cid}/stop", headers=token_on)

        r2 = client.get(f"/api/v1/collections/session/{sid}")
        assert r2.status_code == 200
        data = r2.json()
        assert data["session_id"] == sid
        assert len(data["batches"]) >= 1
        assert data["batches"][0]["batch_id"]

    def test_gate_on_off_switch(self, tmp_path):
        """同一个 DB：gate on 能启动、gate off 拒绝。"""
        settings_on = make_settings(tmp_path, allow_real_collection=True)
        app_on = create_app(settings=settings_on)
        token_on = {"X-Session-Token": app_on.state.boot_token}
        repo = SqlSessionRepository(app_on.state.engine)
        sid = f"ses_{uuid.uuid4().hex[:12]}"
        repo.create(Session(
            session_id=sid, name="开关测试", platform="web",
            created_at=time.time(), updated_at=time.time(),
        ))

        client_on = TestClient(app_on)
        r1 = client_on.post(f"/api/v1/collections/{sid}/start", headers=token_on)
        assert r1.status_code == 201

        settings_off = make_settings(tmp_path, allow_real_collection=False)
        app_off = create_app(settings=settings_off)
        token_off = {"X-Session-Token": app_off.state.boot_token}
        client_off = TestClient(app_off)
        r2 = client_off.post(f"/api/v1/collections/{sid}/start", headers=token_off)
        assert r2.status_code == 403
        assert r2.json()["code"] == "COLLECTION_DISABLED"
