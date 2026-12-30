"""Mock 演示数据端到端测试（DEV-06）。"""
import pytest
from fastapi.testclient import TestClient
from httpx import Headers

from tests.conftest import make_settings


@pytest.fixture
def client_and_token(tmp_path):
    from liveinsight.app import create_app

    settings = make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app, raise_server_exceptions=False)
    token = app.state.boot_token
    return client, token


def _headers(token=None):
    h = Headers()
    if token:
        h["x-session-token"] = token
    return h


# ================================================================
# 基本加载
# ================================================================

class TestDemoLoad_Basic:
    def test_空库加载_201(self, client_and_token):
        c, token = client_and_token
        r = c.post("/api/v1/demo/load", headers=_headers(token))
        assert r.status_code == 201
        body = r.json()
        assert body["ok"] is True
        assert body["session_id"].startswith("ses_")
        assert body["batch_id"].startswith("imp_")
        assert body["already_loaded"] is False
        assert body["source_type"] == "mock"
        assert body["accepted_rows"] >= 50
        assert body["inserted_rows"] >= 50
        assert body["status"] == "done"

    def test_加载后GET_status可查(self, client_and_token):
        c, token = client_and_token
        c.post("/api/v1/demo/load", headers=_headers(token))
        r = c.get("/api/v1/demo/status")
        assert r.status_code == 200
        body = r.json()
        assert body["loaded"] is True
        assert body["session_id"].startswith("ses_")
        assert body["room_id"] == "room_mock_demo"
        assert len(body["batches"]) >= 1
        assert body["batches"][0]["source_type"] == "mock"
        assert body["batches"][0]["status"] == "done"

    def test_status_加载前loaded_false(self, client_and_token):
        c, _ = client_and_token
        r = c.get("/api/v1/demo/status")
        assert r.status_code == 200
        assert r.json()["loaded"] is False


# ================================================================
# 幂等与跨批去重
# ================================================================

class TestDemoLoad_Idempotent:
    def test_重复加载幂等_session_id不变(self, client_and_token):
        c, token = client_and_token
        r1 = c.post("/api/v1/demo/load", headers=_headers(token)).json()
        r2 = c.post("/api/v1/demo/load", headers=_headers(token)).json()
        # session_id 相同（按固定 room_id 查）
        assert r1["session_id"] == r2["session_id"]
        assert r2["already_loaded"] is True

    def test_重复加载跨批dedup_插入为0(self, client_and_token):
        c, token = client_and_token
        r1 = c.post("/api/v1/demo/load", headers=_headers(token)).json()
        r2 = c.post("/api/v1/demo/load", headers=_headers(token)).json()
        assert r1["inserted_rows"] >= 50
        # 第二次：全部被 OR IGNORE 跳过 → inserted=0, dedup=accepted
        assert r2["inserted_rows"] == 0
        assert r2["dedup_rows"] == r2["accepted_rows"]

    def test_重复加载跨秒仍dedup_插入为0(self, client_and_token, monkeypatch):
        """DEV-26 T8：幂等承诺不得依赖"两次请求落在同一秒"（时间秒桶回归用例）。"""
        import time as _time
        c, token = client_and_token
        clock = {"t": 2_000_000.0}
        monkeypatch.setattr(_time, "time", lambda: clock["t"])
        r1 = c.post("/api/v1/demo/load", headers=_headers(token)).json()
        clock["t"] += 10.0  # 两次加载相隔 10 秒（跨时间秒桶）
        r2 = c.post("/api/v1/demo/load", headers=_headers(token)).json()
        assert r1["inserted_rows"] >= 50
        assert r2["inserted_rows"] == 0
        assert r2["dedup_rows"] == r2["accepted_rows"]


# ================================================================
# 安全：mock 加载是写操作，需令牌
# ================================================================

class TestDemoLoad_Security:
    def test_load需要令牌(self, client_and_token):
        c, _ = client_and_token
        r = c.post("/api/v1/demo/load")  # 不带 token
        assert r.status_code == 403
        assert r.json()["code"] == "AUTH_TOKEN_MISSING"

    def test_status_不需要令牌(self, client_and_token):
        c, _ = client_and_token
        r = c.get("/api/v1/demo/status")  # 不带 token
        assert r.status_code == 200


# ================================================================
# 数据完整性
# ================================================================

class TestDemoLoad_DataIntegrity:
    def test_session_可读且source_type_可查(self, client_and_token):
        c, token = client_and_token
        body = c.post("/api/v1/demo/load", headers=_headers(token)).json()
        sid = body["session_id"]
        # session 可查
        r = c.get(f"/api/v1/sessions/{sid}")
        assert r.status_code == 200
        s = r.json()
        assert s["room_id"] == "room_mock_demo"
        assert s["platform"] == "douyin"

    def test_batch_source_type是mock(self, client_and_token):
        c, token = client_and_token
        body = c.post("/api/v1/demo/load", headers=_headers(token)).json()
        bid = body["batch_id"]
        r = c.get(f"/api/v1/imports/{bid}")
        assert r.status_code == 200
        b = r.json()
        assert b["source_type"] == "mock"
        assert b["status"] == "done"

    def test_mock_批次记录的file_name正确(self, client_and_token):
        c, token = client_and_token
        body = c.post("/api/v1/demo/load", headers=_headers(token)).json()
        bid = body["batch_id"]
        r = c.get(f"/api/v1/imports/{bid}")
        assert r.json()["file_name"] == "mock_demo_comments.csv"
