"""DEV-33 BUG-2 session 预校验错误语义 — 独立验收测试。

覆盖场景：
1. QA 存在 session 但无 theme analysis → 400
2. QA 不存在 ses_ ID → 404
3. QA 不存在 alias → 404
4. theme 不存在 session → 404
"""
import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def _app_client(tmp_path):
    """复用 integration test 同模式：tmp_path 隔离数据库。"""
    from liveinsight.app import create_app
    from tests.conftest import make_settings

    settings = make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app, raise_server_exceptions=False)
    yield app, client


class TestBug2SessionPrevalidation:
    """DEV-33 BUG-2：session 预校验错误语义。"""

    def test_qa_no_theme_returns_400(self, _app_client):
        """QA 提交时 session 存在但无 theme analysis → HTTP 400（非 500）。"""
        app, c = _app_client
        tok = {"X-Session-Token": app.state.boot_token}

        # 只 load demo（不跑 theme）
        sid = c.post("/api/v1/demo/load", headers=tok).json()["session_id"]

        # 直接提交 QA
        r = c.post(
            "/api/v1/qa/ask",
            headers={**tok, "Content-Type": "application/json"},
            json={"session_id": sid, "question": "观众最关注什么？"},
        )
        assert r.status_code == 400, f"预期 400，实际 {r.status_code}: {r.text[:200]}"
        # 错误信息应清晰指向 theme analysis 前置要求
        body = r.text.lower()
        assert "theme" in body or "主题" in body or "分析" in body, (
            f"错误信息应提示 theme analysis 前置，实际: {r.text[:200]}"
        )

    def test_qa_nonexistent_session_returns_404(self, _app_client):
        """QA 提交不存在的 ses_ ID → HTTP 404（非 500）。"""
        app, c = _app_client
        tok = {"X-Session-Token": app.state.boot_token}

        r = c.post(
            "/api/v1/qa/ask",
            headers={**tok, "Content-Type": "application/json"},
            json={"session_id": "ses_fake_abc123", "question": "test"},
        )
        assert r.status_code == 404, f"预期 404，实际 {r.status_code}: {r.text[:200]}"

    def test_qa_nonexistent_alias_returns_404(self, _app_client):
        """QA 提交不存在的 alias → HTTP 404。"""
        app, c = _app_client
        tok = {"X-Session-Token": app.state.boot_token}

        r = c.post(
            "/api/v1/qa/ask",
            headers={**tok, "Content-Type": "application/json"},
            json={"session_id": "this-alias-does-not-exist-xyz", "question": "test"},
        )
        assert r.status_code == 404, f"预期 404，实际 {r.status_code}: {r.text[:200]}"

    def test_theme_nonexistent_session_returns_404(self, _app_client):
        """theme analysis 提交不存在的 session → HTTP 404。"""
        app, c = _app_client
        tok = {"X-Session-Token": app.state.boot_token}

        r = c.post(
            "/api/v1/analyses/theme",
            headers={**tok, "Content-Type": "application/json"},
            json={"session_id": "ses_fake_xyz789", "from_at": 0, "to_at": 9999999999},
        )
        assert r.status_code == 404, f"预期 404，实际 {r.status_code}: {r.text[:200]}"

    def test_no_traceback_leak(self, _app_client):
        """BUG-2 错误信封不泄露堆栈信息（安全要求）。"""
        app, c = _app_client
        tok = {"X-Session-Token": app.state.boot_token}

        # 触发 session_not_found
        r = c.post(
            "/api/v1/qa/ask",
            headers={**tok, "Content-Type": "application/json"},
            json={"session_id": "ses_fake_123", "question": "test"},
        )
        assert "Traceback" not in r.text
        assert "File" not in r.text  # Python traceback 关键词
