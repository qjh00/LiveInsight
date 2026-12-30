"""场次管理 API 集成测试（DEV-04）。

覆盖：POST/GET/PATCH/DELETE 端到端、错误码契约、跨场隔离（不存在 → 404 不泄露）、
DEV-03 安全中间件回归（写端点要令牌、GET 放行）、DEV-01/02 全量回归。
"""
import pytest
from fastapi.testclient import TestClient
from httpx import Headers

from tests.conftest import make_settings


@pytest.fixture
def client_and_token(tmp_path):
    """返回 (client, token)。"""
    from liveinsight.app import create_app

    settings = make_settings(tmp_path)
    app = create_app(settings)
    return TestClient(app, raise_server_exceptions=False), app.state.boot_token


def _headers(token: str | None = None) -> Headers:
    h = Headers()
    if token:
        h["x-session-token"] = token
    return h


# ================================================================
# POST /api/v1/sessions（创建）
# ================================================================

class TestPostSession:
    def test_最小合法创建_201(self, client_and_token):
        c, token = client_and_token
        r = c.post(
            "/api/v1/sessions",
            json={"name": "场次1", "platform": "douyin"},
            headers=_headers(token),
        )
        assert r.status_code == 201
        body = r.json()
        assert body["session_id"].startswith("ses_")
        assert body["name"] == "场次1"
        assert body["platform"] == "douyin"
        assert "created_at" in body and "updated_at" in body

    def test_完整字段创建(self, client_and_token):
        c, token = client_and_token
        r = c.post(
            "/api/v1/sessions",
            json={
                "name": "直播测试",
                "platform": "bilibili",
                "room_id": "ROOM-888",
                "started_at": 1733300000.0,
                "ended_at": 1733303600.0,
                "note": "首秀",
            },
            headers=_headers(token),
        )
        assert r.status_code == 201
        b = r.json()
        assert b["room_id"] == "ROOM-888"
        assert b["platform"] == "bilibili"

    def test_名称空_400(self, client_and_token):
        c, token = client_and_token
        r = c.post("/api/v1/sessions", json={"name": "   ", "platform": "douyin"}, headers=_headers(token))
        assert r.status_code == 400
        b = r.json()
        assert b["code"] == "SESSION_NAME_EMPTY"
        assert "next_action" in b and "message" in b  # DEV-01 统一错误结构

    def test_名称超长_被Pydantic输入层拦截_422(self, client_and_token):
        """Pydantic 的 max_length=120 在输入层就拦下，返回 422（结构化 detail），
        不经过领域层校验。这是合理分层：Pydantic 高效拦基础约束，领域层处理业务规则。"""
        c, token = client_and_token
        r = c.post(
            "/api/v1/sessions",
            json={"name": "x" * 121, "platform": "douyin"},
            headers=_headers(token),
        )
        assert r.status_code == 422
        body = r.json()
        # FastAPI 422 的 detail 里有 type="string_too_long"
        assert any(
            (isinstance(d, dict) and d.get("type") in ("string_too_long", "max_length"))
            for d in body.get("detail", [])
        )

    def test_平台非法_经领域层拦截_400(self, client_and_token):
        c, token = client_and_token
        r = c.post("/api/v1/sessions", json={"name": "ok", "platform": "tiktok"}, headers=_headers(token))
        assert r.status_code == 400
        assert r.json()["code"] == "SESSION_PLATFORM_INVALID"

    def test_ended早于started_400(self, client_and_token):
        c, token = client_and_token
        r = c.post(
            "/api/v1/sessions",
            json={"name": "ok", "platform": "douyin", "started_at": 200.0, "ended_at": 100.0},
            headers=_headers(token),
        )
        assert r.status_code == 400
        assert r.json()["code"] == "SESSION_TIME_INVALID"

    def test_缺令牌_403(self, client_and_token):
        c, _ = client_and_token
        r = c.post("/api/v1/sessions", json={"name": "ok", "platform": "douyin"})
        assert r.status_code == 403
        assert r.json()["code"] == "AUTH_TOKEN_MISSING"


# ================================================================
# GET /api/v1/sessions（列表）
# ================================================================

class TestSessionAlias:
    """REQ-30-01 场次别名：创建/归一/校验/唯一冲突 409/改名/清空。"""

    def test_创建带别名_归一化(self, client_and_token):
        c, token = client_and_token
        r = c.post(
            "/api/v1/sessions",
            json={"name": "场次", "platform": "douyin", "alias": "  D12 "},
            headers=_headers(token),
        )
        assert r.status_code == 201, r.text[:200]
        assert r.json()["alias"] == "d12", "别名应 strip 并归一为小写"

    def test_非法别名_400(self, client_and_token):
        c, token = client_and_token
        for bad in ("d 12", "d12!", "ses_abc", "x" * 33):
            r = c.post(
                "/api/v1/sessions",
                json={"name": "a", "platform": "douyin", "alias": bad},
                headers=_headers(token),
            )
            assert r.status_code == 400, f"{bad!r} 应被拒: {r.text[:200]}"
            assert r.json()["code"] == "SESSION_ALIAS_INVALID"

    def test_重复别名_409(self, client_and_token):
        c, token = client_and_token
        h = _headers(token)
        r = c.post("/api/v1/sessions", json={"name": "a", "platform": "douyin", "alias": "dup"}, headers=h)
        assert r.status_code == 201, r.text[:200]
        r = c.post("/api/v1/sessions", json={"name": "b", "platform": "douyin", "alias": "DUP"}, headers=h)
        assert r.status_code == 409, r.text[:200]
        assert r.json()["code"] == "SESSION_ALIAS_TAKEN"

    def test_patch_改名与清空_清空后可复用(self, client_and_token):
        c, token = client_and_token
        h = _headers(token)
        sid = c.post(
            "/api/v1/sessions",
            json={"name": "a", "platform": "douyin", "alias": "old"},
            headers=h,
        ).json()["session_id"]

        r = c.patch(f"/api/v1/sessions/{sid}", json={"alias": "new"}, headers=h)
        assert r.status_code == 200, r.text[:200]
        assert r.json()["alias"] == "new"

        r = c.patch(f"/api/v1/sessions/{sid}", json={"alias": None}, headers=h)
        assert r.status_code == 200, r.text[:200]
        assert r.json()["alias"] is None

        r = c.post("/api/v1/sessions", json={"name": "b", "platform": "douyin", "alias": "old"}, headers=h)
        assert r.status_code == 201, "清空后旧别名应可复用"


class TestGetSessions:
    def test_空库返回空列表(self, client_and_token):
        c, _ = client_and_token
        r = c.get("/api/v1/sessions")
        assert r.status_code == 200
        assert r.json() == []

    def test_创建后能列表返回(self, client_and_token):
        c, token = client_and_token
        c.post("/api/v1/sessions", json={"name": "A", "platform": "douyin"}, headers=_headers(token))
        c.post("/api/v1/sessions", json={"name": "B", "platform": "douyin"}, headers=_headers(token))
        r = c.get("/api/v1/sessions")
        assert r.status_code == 200
        body = r.json()
        assert len(body) == 2
        names = {s["name"] for s in body}
        assert names == {"A", "B"}

    def test_列表不需要令牌_200(self, client_and_token):
        c, _ = client_and_token
        r = c.get("/api/v1/sessions")  # 不带 token
        assert r.status_code == 200

    def test_limit限制(self, client_and_token):
        c, token = client_and_token
        for i in range(5):
            c.post("/api/v1/sessions", json={"name": f"n{i}", "platform": "douyin"}, headers=_headers(token))
        r = c.get("/api/v1/sessions?limit=2")
        assert len(r.json()) == 2


# ================================================================
# GET /api/v1/sessions/{id}（单条）
# ================================================================

class TestGetSession:
    def test_存在时返回完整(self, client_and_token):
        c, token = client_and_token
        created = c.post(
            "/api/v1/sessions",
            json={"name": "A", "platform": "douyin", "room_id": "R1"},
            headers=_headers(token),
        ).json()
        sid = created["session_id"]
        r = c.get(f"/api/v1/sessions/{sid}")
        assert r.status_code == 200
        assert r.json()["session_id"] == sid
        assert r.json()["room_id"] == "R1"

    def test_不存在返回404_不泄露存在性(self, client_and_token):
        """SEC-004：跨场/不存在都返回 404，不返回 403，防止枚举。"""
        c, _ = client_and_token
        r = c.get("/api/v1/sessions/ses_nonexistent12345")
        assert r.status_code == 404
        assert r.json()["code"] == "SESSION_NOT_FOUND"


# ================================================================
# PATCH /api/v1/sessions/{id}（编辑）
# ================================================================

class TestPatchSession:
    def test_编辑名称(self, client_and_token):
        c, token = client_and_token
        sid = c.post(
            "/api/v1/sessions",
            json={"name": "old", "platform": "douyin"},
            headers=_headers(token),
        ).json()["session_id"]
        r = c.patch(
            f"/api/v1/sessions/{sid}",
            json={"name": "new"},
            headers=_headers(token),
        )
        assert r.status_code == 200
        assert r.json()["name"] == "new"

    def test_编辑不存在_404(self, client_and_token):
        c, token = client_and_token
        r = c.patch(
            "/api/v1/sessions/ses_nope12345",
            json={"name": "x"},
            headers=_headers(token),
        )
        assert r.status_code == 404

    def test_编辑非法输入_先过Pydantic层再进领域层(self, client_and_token):
        c, token = client_and_token
        sid = c.post(
            "/api/v1/sessions",
            json={"name": "ok", "platform": "douyin"},
            headers=_headers(token),
        ).json()["session_id"]
        # 场景1：Pydantic max_length 拦截超长名 → 422
        r1 = c.patch(f"/api/v1/sessions/{sid}", json={"name": "x" * 121}, headers=_headers(token))
        assert r1.status_code == 422
        # 场景2：Pydantic 放行但领域层拒绝（平台非法、时间先后）→ 400
        r2 = c.patch(f"/api/v1/sessions/{sid}", json={"platform": "tiktok"}, headers=_headers(token))
        assert r2.status_code == 400
        assert r2.json()["code"] == "SESSION_PLATFORM_INVALID"

    def test_空patch返回原session(self, client_and_token):
        c, token = client_and_token
        sid = c.post(
            "/api/v1/sessions",
            json={"name": "A", "platform": "douyin"},
            headers=_headers(token),
        ).json()["session_id"]
        r = c.patch(f"/api/v1/sessions/{sid}", json={}, headers=_headers(token))
        assert r.status_code == 200
        assert r.json()["name"] == "A"

    def test_编辑需要令牌(self, client_and_token):
        c, token = client_and_token
        sid = c.post(
            "/api/v1/sessions",
            json={"name": "A", "platform": "douyin"},
            headers=_headers(token),
        ).json()["session_id"]
        r = c.patch(f"/api/v1/sessions/{sid}", json={"name": "B"})  # 不带 token
        assert r.status_code == 403


# ================================================================
# DELETE /api/v1/sessions/{id}（删除）
# ================================================================

class TestDeleteSession:
    def test_无依赖时删除成功(self, client_and_token):
        c, token = client_and_token
        sid = c.post(
            "/api/v1/sessions",
            json={"name": "A", "platform": "douyin"},
            headers=_headers(token),
        ).json()["session_id"]
        r = c.delete(f"/api/v1/sessions/{sid}", headers=_headers(token))
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True
        assert body["deleted"] == 1
        # 验证真没了
        r2 = c.get(f"/api/v1/sessions/{sid}")
        assert r2.status_code == 404

    def test_删除不存在_404(self, client_and_token):
        c, token = client_and_token
        r = c.delete("/api/v1/sessions/ses_nope12345", headers=_headers(token))
        assert r.status_code == 404

    def test_删除需要令牌(self, client_and_token):
        c, token = client_and_token
        sid = c.post(
            "/api/v1/sessions",
            json={"name": "A", "platform": "douyin"},
            headers=_headers(token),
        ).json()["session_id"]
        r = c.delete(f"/api/v1/sessions/{sid}")  # 不带 token
        assert r.status_code == 403


# ================================================================
# 跨场隔离与 SEC-004
# ================================================================

class TestCrossSessionIsolation:
    def test_session_id格式与生成(self, client_and_token):
        c, token = client_and_token
        r = c.post(
            "/api/v1/sessions",
            json={"name": "A", "platform": "douyin"},
            headers=_headers(token),
        )
        sid = r.json()["session_id"]
        assert sid.startswith("ses_")
        assert len(sid) == len("ses_") + 12  # 前缀 + uuid[:12]

    def test_两次创建session_id不重复(self, client_and_token):
        c, token = client_and_token
        ids = set()
        for _ in range(5):
            r = c.post(
                "/api/v1/sessions",
                json={"name": "x", "platform": "douyin"},
                headers=_headers(token),
            )
            ids.add(r.json()["session_id"])
        assert len(ids) == 5


# ================================================================
# DEV-32 T4：GET /api/v1/sessions 支持 ?room_id= 过滤
# ================================================================

class TestListSessionsRoomFilter:
    def _create(self, c, token, name, room_id):
        r = c.post(
            "/api/v1/sessions",
            json={"name": name, "platform": "douyin", "room_id": room_id},
            headers=_headers(token),
        )
        assert r.status_code == 201
        return r.json()["session_id"]

    def test_带room_id只返回匹配场次(self, client_and_token):
        c, token = client_and_token
        self._create(c, token, "场1", "ROOM-A")
        self._create(c, token, "场2", "ROOM-A")
        self._create(c, token, "场3", "ROOM-B")
        r = c.get("/api/v1/sessions?room_id=ROOM-A")
        assert r.status_code == 200
        body = r.json()
        assert len(body) == 2
        assert {s["room_id"] for s in body} == {"ROOM-A"}

    def test_未知room_id返回空列表(self, client_and_token):
        c, token = client_and_token
        self._create(c, token, "场1", "ROOM-A")
        r = c.get("/api/v1/sessions?room_id=NOPE")
        assert r.status_code == 200
        assert r.json() == []

    def test_不带room_id返回全部_回归(self, client_and_token):
        c, token = client_and_token
        self._create(c, token, "场1", "ROOM-A")
        self._create(c, token, "场2", "ROOM-B")
        r = c.get("/api/v1/sessions")
        assert r.status_code == 200
        assert len(r.json()) == 2
