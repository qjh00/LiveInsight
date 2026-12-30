"""DEV-SHARE-01 最小化分享功能集成测试。

覆盖：分享端点鉴权契约、token 生命周期、分享页面只读安全、错误码不泄露存在性。
"""
import pytest
from fastapi.testclient import TestClient
from httpx import Headers

from tests.conftest import make_settings


@pytest.fixture
def client_and_token(tmp_path):
    from liveinsight.app import create_app
    settings = make_settings(tmp_path)
    app = create_app(settings)
    return TestClient(app, raise_server_exceptions=False), app.state.boot_token


@pytest.fixture
def a_session(client_and_token):
    """创建一个场次，返回 (client, token, session_id)。"""
    c, token = client_and_token
    r = c.post(
        "/api/v1/sessions",
        json={"name": "分享测试场", "platform": "douyin"},
        headers=Headers({"x-session-token": token}),
    )
    assert r.status_code == 201
    return c, token, r.json()["session_id"]


def _headers(token: str | None = None) -> Headers:
    h = Headers()
    if token:
        h["x-session-token"] = token
    return h


# ================================================================
# DEV-SHARE-01：分享 API 端点
# ================================================================

class TestShareStart:
    def test_start_share需要令牌_403(self, a_session):
        c, _, sid = a_session
        r = c.post(f"/api/v1/sessions/{sid}/share/start")
        assert r.status_code == 403
        body = r.json()
        assert body["code"] in ("AUTH_TOKEN_MISSING", "AUTH_TOKEN_INVALID")

    def test_start_share正常_返回token和url(self, a_session):
        c, token, sid = a_session
        r = c.post(f"/api/v1/sessions/{sid}/share/start", headers=_headers(token))
        assert r.status_code == 200
        body = r.json()
        assert body["session_id"] == sid
        assert body["visibility"] == "shared"
        assert len(body["share_token"]) > 20
        assert body["share_url"].endswith(f"/s/share/{body['share_token']}")
        assert "http" in body["share_url"]

    def test_start_share不存在的场次_404(self, client_and_token):
        c, token = client_and_token
        r = c.post(
            "/api/v1/sessions/ses_nonexistent_share001/share/start",
            headers=_headers(token),
        )
        assert r.status_code == 404
        assert r.json()["code"] == "SESSION_NOT_FOUND"

    def test_start_share两次_新token覆盖旧token(self, a_session):
        c, token, sid = a_session
        r1 = c.post(f"/api/v1/sessions/{sid}/share/start", headers=_headers(token))
        r2 = c.post(f"/api/v1/sessions/{sid}/share/start", headers=_headers(token))
        assert r1.json()["share_token"] != r2.json()["share_token"]


class TestShareStop:
    def test_stop_share需要令牌_403(self, a_session):
        c, _, sid = a_session
        r = c.post(f"/api/v1/sessions/{sid}/share/stop")
        assert r.status_code == 403

    def test_stop_share正常_visibility变private(self, a_session):
        c, token, sid = a_session
        # 先开启
        c.post(f"/api/v1/sessions/{sid}/share/start", headers=_headers(token))
        # 再关闭
        r = c.post(f"/api/v1/sessions/{sid}/share/stop", headers=_headers(token))
        assert r.status_code == 200
        assert r.json()["visibility"] == "private"
        # 状态查询确认（现在 GET status 也需要令牌）
        status_r = c.get(f"/api/v1/sessions/{sid}/share/status", headers=_headers(token))
        assert status_r.status_code == 200
        assert status_r.json()["visibility"] == "private"
        assert status_r.json()["has_token"] is False

    def test_stop_share后旧token访问分享页_404(self, a_session):
        c, token, sid = a_session
        start_r = c.post(f"/api/v1/sessions/{sid}/share/start", headers=_headers(token))
        share_token = start_r.json()["share_token"]
        c.post(f"/api/v1/sessions/{sid}/share/stop", headers=_headers(token))
        r = c.get(f"/s/share/{share_token}")
        assert r.status_code == 404


class TestShareStatus:
    def test_share_status无令牌_403(self, a_session):
        """后端权限校验：GET share/status 不应无条件放行——防止枚举 Session 是否在分享。"""
        c, _, sid = a_session
        r = c.get(f"/api/v1/sessions/{sid}/share/status")
        assert r.status_code == 403
        body = r.json()
        assert body["code"] in ("AUTH_TOKEN_MISSING", "AUTH_TOKEN_INVALID")

    def test_share_status带令牌_正常(self, a_session):
        c, token, sid = a_session
        r = c.get(f"/api/v1/sessions/{sid}/share/status", headers=_headers(token))
        assert r.status_code == 200
        body = r.json()
        assert body["session_id"] == sid
        assert body["visibility"] == "private"
        assert body["has_token"] is False

    def test_share_status不存在_404(self, client_and_token):
        c, token = client_and_token
        r = c.get("/api/v1/sessions/ses_nonexistent_status001/share/status", headers=_headers(token))
        assert r.status_code == 404

    def test_share_status开启后_has_token_true(self, a_session):
        c, token, sid = a_session
        c.post(f"/api/v1/sessions/{sid}/share/start", headers=_headers(token))
        r = c.get(f"/api/v1/sessions/{sid}/share/status", headers=_headers(token))
        assert r.status_code == 200
        body = r.json()
        assert body["visibility"] == "shared"
        assert body["has_token"] is True


# ================================================================
# DEV-SHARE-01：分享页面安全边界
# ================================================================

class TestSharePage:
    def test分享页面GET不需要令牌(self, a_session):
        c, token, sid = a_session
        start_r = c.post(f"/api/v1/sessions/{sid}/share/start", headers=_headers(token))
        share_token = start_r.json()["share_token"]
        # GET 分享页面不带 token（不是 _headers(None)，就是根本不带头）
        r = c.get(f"/s/share/{share_token}")
        assert r.status_code == 200
        assert "分享视图" in r.text
        assert sid in r.text

    def test分享页面包含分析证据时正常渲染(self, a_session):
        """回归 BUG-QA-001：citations 必须能按 run 汇总，不能调用不存在的方法。"""
        import time
        import uuid

        from liveinsight.adapters.db.repositories import (
            SqlCitationRepository,
            SqlConclusionRepository,
            SqlRunRepository,
            SqlSnapshotRepository,
        )
        from liveinsight.domain.models import Run, Snapshot, SnapshotComment

        c, token, sid = a_session
        engine = c.app.state.engine
        now = time.time()
        run_id = f"run_{uuid.uuid4().hex[:12]}"
        snapshot_id = f"snap_{uuid.uuid4().hex[:12]}"
        conclusion_id = f"con_{uuid.uuid4().hex[:12]}"
        selection_key = "C0001"

        SqlRunRepository(engine).create(Run(
            run_id=run_id,
            session_id=sid,
            run_type="theme_analysis",
            status="succeeded",
            started_at=now,
            prompt_id="prompt_theme.v1",
            prompt_version="v1",
            prompt_sha256="a" * 64,
            model_id="fake-default",
            snapshot_id=snapshot_id,
            total_in_range=1,
            analyzed_count=1,
        ))
        SqlSnapshotRepository(engine).create(
            Snapshot(
                snapshot_id=snapshot_id,
                session_id=sid,
                run_id=run_id,
                total_in_range=1,
                analyzed_count=1,
                truncated=0,
                sampling_policy="full",
                coverage_json='{"comment_count":1}',
                payload_sha256="b" * 64,
                created_at=now,
            ),
            comments=[SnapshotComment(
                snapshot_id=snapshot_id,
                selection_key=selection_key,
                author_name_masked="匿名用户",
                content="分享页证据评论",
                occurred_at=now,
            )],
        )
        SqlConclusionRepository(engine).create({
            "conclusion_id": conclusion_id,
            "run_id": run_id,
            "snapshot_id": snapshot_id,
            "type": "theme",
            "ordinal": 1,
            "title": "证据主题",
            "summary": "证据摘要",
            "salience": None,
            "evidence_status": "supported",
            "support_status": "supported",
            "created_at": now,
        })
        SqlCitationRepository(engine).create({
            "citation_id": f"cit_{uuid.uuid4().hex[:12]}",
            "conclusion_id": conclusion_id,
            "selection_key": selection_key,
            "status": "supported",
            "reason": None,
            "checked_at": now,
        })

        start_r = c.post(f"/api/v1/sessions/{sid}/share/start", headers=_headers(token))
        share_token = start_r.json()["share_token"]
        r = c.get(f"/s/share/{share_token}")

        assert r.status_code == 200
        assert "证据主题" in r.text
        assert "分享页证据评论" in r.text

    def test分享页面不展示启动令牌(self, a_session):
        c, token, sid = a_session
        start_r = c.post(f"/api/v1/sessions/{sid}/share/start", headers=_headers(token))
        share_token = start_r.json()["share_token"]
        r = c.get(f"/s/share/{share_token}")
        assert token not in r.text

    def test分享页面不展示采集控制相关UI(self, a_session):
        c, token, sid = a_session
        start_r = c.post(f"/api/v1/sessions/{sid}/share/start", headers=_headers(token))
        share_token = start_r.json()["share_token"]
        r = c.get(f"/s/share/{share_token}")
        assert "采集控制台" not in r.text
        assert "开始采集" not in r.text
        assert "X-Session-Token" not in r.text

    def test无效token_404且不泄露(self, client_and_token):
        c, _ = client_and_token
        r = c.get("/s/share/this_token_does_not_exist_abc123xyz")
        assert r.status_code == 404
        body = r.json()
        assert body["code"] == "SHARE_NOT_FOUND"

    def test空token_404(self, client_and_token):
        c, _ = client_and_token
        r = c.get("/s/share/%20")  # URL 编码的空格
        assert r.status_code in (404, 422)

    def test刷新token后旧token失效(self, a_session):
        c, token, sid = a_session
        r1 = c.post(f"/api/v1/sessions/{sid}/share/start", headers=_headers(token))
        old_token = r1.json()["share_token"]
        r2 = c.post(f"/api/v1/sessions/{sid}/share/start", headers=_headers(token))
        new_token = r2.json()["share_token"]
        assert old_token != new_token
        # 旧 token 访问 → 404
        assert c.get(f"/s/share/{old_token}").status_code == 404
        # 新 token 访问 → 200
        assert c.get(f"/s/share/{new_token}").status_code == 200
