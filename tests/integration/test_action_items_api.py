"""DEV-ACT-01 行动项功能集成测试。

覆盖：4 端点正常路径 + 错误码契约 + 鉴权 + 枚举契约 + Session 存在性校验。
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
    c, token = client_and_token
    r = c.post(
        "/api/v1/sessions",
        json={"name": "行动项测试场", "platform": "douyin"},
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
# 创建行动项
# ================================================================

class TestCreateActionItem:
    def test_create正常(self, a_session):
        c, token, sid = a_session
        r = c.post(
            f"/api/v1/sessions/{sid}/action-items",
            json={"title": "调整开场话术"},
            headers=_headers(token),
        )
        assert r.status_code == 201
        body = r.json()
        assert body["item_id"].startswith("act_")
        assert body["session_id"] == sid
        assert body["title"] == "调整开场话术"
        assert body["status"] == "pending"
        assert body["note"] is None
        assert body["owner"] is None

    def test_create完整字段(self, a_session):
        c, token, sid = a_session
        r = c.post(
            f"/api/v1/sessions/{sid}/action-items",
            json={
                "title": "增加粉丝抽奖",
                "note": "前 10 分钟末尾来一次",
                "owner": "主播小明",
                "status": "in_progress",
            },
            headers=_headers(token),
        )
        assert r.status_code == 201
        b = r.json()
        assert b["owner"] == "主播小明"
        assert b["status"] == "in_progress"
        assert b["note"] == "前 10 分钟末尾来一次"

    def test_create缺令牌_403(self, a_session):
        c, _, sid = a_session
        r = c.post(
            f"/api/v1/sessions/{sid}/action-items",
            json={"title": "无令牌测试"},
        )
        assert r.status_code == 403

    def test_create标题空_422(self, a_session):
        c, token, sid = a_session
        r = c.post(
            f"/api/v1/sessions/{sid}/action-items",
            json={"title": ""},
            headers=_headers(token),
        )
        assert r.status_code in (400, 422)

    def test_create无效状态_422(self, a_session):
        c, token, sid = a_session
        r = c.post(
            f"/api/v1/sessions/{sid}/action-items",
            json={"title": "title", "status": "abandoned"},
            headers=_headers(token),
        )
        assert r.status_code == 422  # Pydantic Literal 拦截

    def test_create非法JSON_422而不是500(self, a_session):
        c, token, sid = a_session
        r = c.post(
            f"/api/v1/sessions/{sid}/action-items",
            content="{not-json",
            headers={**_headers(token), "content-type": "application/json"},
        )
        assert r.status_code == 422

    def test_createSession不存在_404(self, client_and_token):
        c, token = client_and_token
        r = c.post(
            "/api/v1/sessions/ses_nonexistent_act001/action-items",
            json={"title": "孤儿行动项"},
            headers=_headers(token),
        )
        assert r.status_code == 404
        assert r.json()["code"] == "SESSION_NOT_FOUND"


# ================================================================
# 列表查询
# ================================================================

class TestListActionItems:
    def test空列表(self, a_session):
        c, _, sid = a_session
        r = c.get(f"/api/v1/sessions/{sid}/action-items")
        assert r.status_code == 200
        assert r.json() == []

    def test有行动项_返回(self, a_session):
        c, token, sid = a_session
        c.post(
            f"/api/v1/sessions/{sid}/action-items",
            json={"title": "第一条"},
            headers=_headers(token),
        )
        c.post(
            f"/api/v1/sessions/{sid}/action-items",
            json={"title": "第二条"},
            headers=_headers(token),
        )
        r = c.get(f"/api/v1/sessions/{sid}/action-items")
        assert r.status_code == 200
        items = r.json()
        assert len(items) == 2
        # 按 created_at 倒序
        assert items[0]["title"] == "第二条"
        assert items[1]["title"] == "第一条"

    def test列表不需要令牌(self, a_session):
        c, _, sid = a_session
        r = c.get(f"/api/v1/sessions/{sid}/action-items")
        assert r.status_code == 200

    def test列表Session不存在_404(self, client_and_token):
        c, _ = client_and_token
        r = c.get("/api/v1/sessions/ses_nonexistent_act002/action-items")
        assert r.status_code == 404


# ================================================================
# 编辑
# ================================================================

class TestUpdateActionItem:
    def test更新状态(self, a_session):
        c, token, sid = a_session
        cr = c.post(
            f"/api/v1/sessions/{sid}/action-items",
            json={"title": "待改"},
            headers=_headers(token),
        )
        item_id = cr.json()["item_id"]

        r = c.patch(
            f"/api/v1/action-items/{item_id}",
            json={"status": "done"},
            headers=_headers(token),
        )
        assert r.status_code == 200
        assert r.json()["status"] == "done"

    def test更新标题(self, a_session):
        c, token, sid = a_session
        item_id = c.post(
            f"/api/v1/sessions/{sid}/action-items",
            json={"title": "旧标题"},
            headers=_headers(token),
        ).json()["item_id"]
        r = c.patch(
            f"/api/v1/action-items/{item_id}",
            json={"title": "新标题"},
            headers=_headers(token),
        )
        assert r.status_code == 200
        assert r.json()["title"] == "新标题"

    def test清空备注(self, a_session):
        c, token, sid = a_session
        item_id = c.post(
            f"/api/v1/sessions/{sid}/action-items",
            json={"title": "t", "note": "原备注"},
            headers=_headers(token),
        ).json()["item_id"]
        r = c.patch(
            f"/api/v1/action-items/{item_id}",
            json={"note": ""},
            headers=_headers(token),
        )
        assert r.status_code == 200
        assert r.json()["note"] is None

    def test缺令牌_403(self, a_session):
        c, token, sid = a_session
        item_id = c.post(
            f"/api/v1/sessions/{sid}/action-items",
            json={"title": "t"},
            headers=_headers(token),
        ).json()["item_id"]
        r = c.patch(
            f"/api/v1/action-items/{item_id}",
            json={"status": "done"},
        )
        assert r.status_code == 403

    def testitem不存在_404(self, client_and_token):
        c, token = client_and_token
        r = c.patch(
            "/api/v1/action-items/act_nonexistent000000",
            json={"status": "done"},
            headers=_headers(token),
        )
        assert r.status_code == 404


# ================================================================
# 删除
# ================================================================

class TestDeleteActionItem:
    def test删除正常(self, a_session):
        c, token, sid = a_session
        item_id = c.post(
            f"/api/v1/sessions/{sid}/action-items",
            json={"title": "要删的"},
            headers=_headers(token),
        ).json()["item_id"]
        r = c.delete(
            f"/api/v1/action-items/{item_id}",
            headers=_headers(token),
        )
        assert r.status_code == 200
        # 再查列表应为空
        assert c.get(f"/api/v1/sessions/{sid}/action-items").json() == []

    def test缺令牌_403(self, a_session):
        c, token, sid = a_session
        item_id = c.post(
            f"/api/v1/sessions/{sid}/action-items",
            json={"title": "t"},
            headers=_headers(token),
        ).json()["item_id"]
        r = c.delete(f"/api/v1/action-items/{item_id}")
        assert r.status_code == 403

    def testitem不存在_404(self, client_and_token):
        c, token = client_and_token
        r = c.delete(
            "/api/v1/action-items/act_nonexistent000000",
            headers=_headers(token),
        )
        assert r.status_code == 404


class TestActionItemPagePanel:
    """BUG-QA-003：页面上下文、HTMX 目标容器和写操作响应必须形成闭环。"""

    def test首屏包含完整表单上下文且面板目标不被局部响应删除(self, a_session):
        c, token, sid = a_session
        r = c.get(f"/analysis?session_id={sid}")

        assert r.status_code == 200
        assert f'hx-post="/api/v1/sessions/{sid}/action-items"' in r.text
        assert 'name="status"' in r.text
        assert 'value="in_progress"' in r.text
        assert 'value="done"' in r.text
        assert 'id="action-items-panel"' in r.text
        assert 'hx-target="#action-items-panel"' in r.text
        assert 'hx-swap="innerHTML"' in r.text
        assert f'/sessions/{sid}/action-items-panel' in r.text

    def test局部面板包含完整表单上下文(self, a_session):
        c, token, sid = a_session
        r = c.get(f"/sessions/{sid}/action-items-panel", headers=_headers(token))

        assert r.status_code == 200
        assert f'hx-post="/api/v1/sessions/{sid}/action-items"' in r.text
        assert 'value="pending"' in r.text
        assert 'value="in_progress"' in r.text
        assert 'value="done"' in r.text

    def test_htmx表单创建更新删除均返回HTML面板(self, a_session):
        c, token, sid = a_session
        hx_headers = Headers({
            "x-session-token": token,
            "HX-Request": "true",
        })

        created = c.post(
            f"/api/v1/sessions/{sid}/action-items",
            data={"title": "HTMX行动项", "owner": "测试负责人", "status": "pending", "note": "表单备注"},
            headers=hx_headers,
        )
        assert created.status_code == 201
        assert created.headers["content-type"].startswith("text/html")
        assert "HTMX行动项" in created.text
        assert "测试负责人" in created.text
        assert f'hx-patch="/api/v1/action-items/' in created.text

        items = c.get(f"/api/v1/sessions/{sid}/action-items").json()
        item_id = items[0]["item_id"]

        updated = c.patch(
            f"/api/v1/action-items/{item_id}",
            data={"status": "in_progress"},
            headers=hx_headers,
        )
        assert updated.status_code == 200
        assert updated.headers["content-type"].startswith("text/html")
        assert "进行中" in updated.text
        assert f'hx-patch="/api/v1/action-items/{item_id}"' in updated.text
        assert "重置" in updated.text

        deleted = c.delete(
            f"/api/v1/action-items/{item_id}",
            headers=hx_headers,
        )
        assert deleted.status_code == 200
        assert deleted.headers["content-type"].startswith("text/html")
        assert "HTMX行动项" not in deleted.text
        assert "暂无行动项" in deleted.text
