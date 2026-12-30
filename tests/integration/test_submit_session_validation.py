"""DEV-28 REQ-28-01：提交主题分析的会话预校验（P4 错误语义）集成测试。

覆盖规格 §六 TDD 用例：
  test_submit_unknown_session_404     —— session_id 不存在 → 404 + SESSION_NOT_FOUND 信封（修复前 500 → 先红）
  test_submit_empty_session_400       —— session_id 空串 → 400 + INVALID_SESSION_ID
  test_submit_valid_session_unchanged —— 合法提交回归不变（202 + run_id + queued，防回归）

用完整 create_app（真实 SQLite 引擎带 foreign_keys=ON，忠实复现生产环境的
外键报错 → 500 路径），不用最小化 app，保证红阶段复现的是真实缺陷。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from tests.conftest import make_settings


@pytest.fixture
def app_client(tmp_path):
    from liveinsight.app import create_app

    settings = make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app, raise_server_exceptions=False)
    return app, client


class TestSubmitSessionValidation:
    def test_submit_unknown_session_404(self, app_client):
        app, c = app_client
        r = c.post(
            "/api/v1/analyses/theme",
            headers={"X-Session-Token": app.state.boot_token},
            json={"session_id": "ses_not_exist_000"},
        )
        assert r.status_code == 404, (
            f"未知 session 提交应 404，实际 {r.status_code}: {r.text[:200]}"
        )
        body = r.json()
        assert body["code"] == "SESSION_NOT_FOUND"
        # 错误信封完整（与全局异常处理器一致）
        for key in ("code", "message", "stage", "run_id", "next_action"):
            assert key in body
        # 不泄露内部堆栈
        assert "Traceback" not in r.text
        assert "IntegrityError" not in r.text

    def test_submit_empty_session_400(self, app_client):
        app, c = app_client
        r = c.post(
            "/api/v1/analyses/theme",
            headers={"X-Session-Token": app.state.boot_token},
            json={"session_id": ""},
        )
        assert r.status_code == 400, (
            f"空 session_id 提交应 400，实际 {r.status_code}: {r.text[:200]}"
        )
        assert r.json()["code"] == "INVALID_SESSION_ID"

    def test_submit_valid_session_unchanged(self, app_client):
        """合法提交回归不变：202 + run_id + queued。"""
        app, c = app_client
        body = c.post(
            "/api/v1/demo/load", headers={"X-Session-Token": app.state.boot_token}
        ).json()
        sid = body["session_id"]
        r = c.post(
            "/api/v1/analyses/theme",
            headers={"X-Session-Token": app.state.boot_token},
            json={"session_id": sid},
        )
        assert r.status_code == 202, (
            f"合法提交应 202，实际 {r.status_code}: {r.text[:200]}"
        )
        view = r.json()
        assert view["run_id"]
        assert view["session_id"] == sid
        assert view["status"] == "queued"
