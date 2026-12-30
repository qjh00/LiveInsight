"""安全中间件集成测试：令牌校验 + Origin 白名单 + 白名单/读方法放行。"""
import pytest
from httpx import Headers

from tests.conftest import make_settings

AUTH_TOKEN_MISSING = "AUTH_TOKEN_MISSING"
AUTH_TOKEN_INVALID = "AUTH_TOKEN_INVALID"
AUTH_ORIGIN_BLOCKED = "AUTH_ORIGIN_BLOCKED"


@pytest.fixture
def app_and_token(tmp_path):
    """返回 (app, boot_token, settings)。"""
    from liveinsight.app import create_app

    settings = make_settings(tmp_path)
    app = create_app(settings)
    return app, app.state.boot_token, settings


def _client(app):
    from fastapi.testclient import TestClient

    return TestClient(app, raise_server_exceptions=False)


class TestWriteEndpointRequiresToken:
    """所有写端点（POST/PUT/PATCH/DELETE）必须带 X-Session-Token。"""

    def test_post无令牌返回403_缺令牌(self, app_and_token):
        app, _, _ = app_and_token
        with _client(app) as c:
            r = c.post("/api/v1/sessions", json={"name": "test"})
            assert r.status_code == 403
            body = r.json()
            assert body["code"] == AUTH_TOKEN_MISSING
            assert body["stage"] == "security"
            assert body["message"]  # 非空可读

    def test_post错令牌返回403_无效(self, app_and_token):
        app, _, _ = app_and_token
        with _client(app) as c:
            r = c.post(
                "/api/v1/sessions",
                json={"name": "test"},
                headers=Headers({"x-session-token": "wrong-token"}),
            )
            assert r.status_code == 403
            body = r.json()
            assert body["code"] == AUTH_TOKEN_INVALID

    def test_post正确令牌通过(self, app_and_token):
        app, token, _ = app_and_token
        with _client(app) as c:
            # 当前没有真实 sessions 路由 → 中间件放行后 FastAPI 返回 404（资源不存在）
            # 404 不是 403 → 说明令牌校验已通过，进入了路由层
            r = c.post(
                "/api/v1/sessions",
                json={"name": "test"},
                headers=Headers({"x-session-token": token}),
            )
            assert r.status_code != 403  # 不再被中间件拦截

    def test_delete无令牌也被拦(self, app_and_token):
        app, _, _ = app_and_token
        with _client(app) as c:
            r = c.delete("/api/v1/sessions/foo")
            assert r.status_code == 403
            assert r.json()["code"] == AUTH_TOKEN_MISSING


class TestOriginWhiteList:
    """跨源 Origin 被拦截，本机回环 Origin 放行。"""

    def test_恶意Origin被拦(self, app_and_token):
        app, token, _ = app_and_token
        with _client(app) as c:
            r = c.post(
                "/api/v1/sessions",
                json={"name": "test"},
                headers=Headers({
                    "x-session-token": token,
                    "origin": "http://evil.com",
                }),
            )
            assert r.status_code == 403
            assert r.json()["code"] == AUTH_ORIGIN_BLOCKED

    def test_本机回环Origin放行(self, app_and_token):
        app, token, _ = app_and_token
        with _client(app) as c:
            r = c.post(
                "/api/v1/sessions",
                json={"name": "test"},
                headers=Headers({
                    "x-session-token": token,
                    "origin": "http://127.0.0.1:8765",
                }),
            )
            assert r.status_code != 403

    def test_无Origin头放行(self, app_and_token):
        """curl/API 客户端通常不带 Origin，放行。"""
        app, token, _ = app_and_token
        with _client(app) as c:
            r = c.post(
                "/api/v1/sessions",
                json={"name": "test"},
                headers=Headers({"x-session-token": token}),
            )
            assert r.status_code != 403

    def test_referer跨源也被拦(self, app_and_token):
        app, token, _ = app_and_token
        with _client(app) as c:
            r = c.post(
                "/api/v1/sessions",
                json={"name": "test"},
                headers=Headers({
                    "x-session-token": token,
                    "referer": "http://evil.com/steal",
                }),
            )
            assert r.status_code == 403
            assert r.json()["code"] == AUTH_ORIGIN_BLOCKED


class TestReadMethodsPass:
    """GET/HEAD/OPTIONS 不需要令牌。"""

    def test_health无令牌仍200(self, app_and_token):
        app, _, _ = app_and_token
        with _client(app) as c:
            r = c.get("/health")
            assert r.status_code == 200

    def test_openapi无令牌仍可访问(self, app_and_token):
        app, _, _ = app_and_token
        with _client(app) as c:
            r = c.get("/openapi.json")
            assert r.status_code == 200


class TestTokenRestartInvalidatesOld:
    """重启应用后旧令牌失效——两次 create_app 生成不同令牌。"""

    def test_两次启动的令牌不相同(self, tmp_path):
        from liveinsight.app import create_app

        s = make_settings(tmp_path)
        a = create_app(s)
        b = create_app(s)
        assert a.state.boot_token != b.state.boot_token

    def test_旧令牌在新应用上无效(self, tmp_path):
        from httpx import Headers

        from liveinsight.app import create_app
        from fastapi.testclient import TestClient

        s = make_settings(tmp_path)
        a = create_app(s)
        old_token = a.state.boot_token
        b = create_app(s)  # 新启动
        # b 拦截用了新令牌，old_token 应该被拒绝
        with TestClient(b, raise_server_exceptions=False) as c:
            r = c.post(
                "/api/v1/sessions",
                json={"name": "test"},
                headers=Headers({"x-session-token": old_token}),
            )
            assert r.status_code == 403
            assert r.json()["code"] == AUTH_TOKEN_INVALID


class TestTokenNotInLogs:
    """启动令牌打印到 stdout，但不进入日志文件。"""

    def test_boot_token_not_in_log_file(self, tmp_path):
        from liveinsight.app import create_app

        s = make_settings(tmp_path)
        app = create_app(s)
        token = app.state.boot_token
        # 让应用运行一下产生日志
        import logging

        logging.getLogger("liveinsight.security").warning("测试日志")
        log_path = s.log_dir / "liveinsight.log"
        if log_path.exists():
            content = log_path.read_text(encoding="utf-8", errors="replace")
            assert token not in content, "启动令牌不应出现在日志文件"
