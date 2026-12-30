"""DEV-31 T6：QA API 线程字段 + 线程超限 400 集成测试（先红后绿）。

覆盖（specs/dev-31-multi-turn-qa.md §六）：
  - test_api_qa_response_thread_fields：POST /api/v1/qa/ask 与 GET /api/v1/qa/{run_id}
    响应同构携带 thread_id / turn_no / context_turns_used / thread_continued
  - test_api_qa_thread_depth_rejects_400：线程第 11 轮 → HTTP 400，
    文案含"请开新线程"（§四 异常文案，A-31-01-7 的 HTTP 口径）

真实 create_app 装配 + FakeModelGateway（会话级强制，离线 fixture）。
"""
from __future__ import annotations

import time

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


def _demo_session(app, c) -> str:
    """DEV-33 BUG-2 修复前：只建 session+评论，不跑 theme analysis。
    BUG-2 预校验（QA 依赖主题快照）要求 session 有 theme run 才能提问。
    """
    sid = c.post(
        "/api/v1/demo/load", headers={"X-Session-Token": app.state.boot_token}
    ).json()["session_id"]

    # DEV-33 BUG-2：先跑 theme analysis，QA 才能提问
    r = c.post(
        "/api/v1/analyses/theme",
        headers={"X-Session-Token": app.state.boot_token, "Content-Type": "application/json"},
        json={"session_id": sid, "from_at": 0, "to_at": 9999999999},
    )
    run_id = r.json()["run_id"]
    for _ in range(30):
        body = c.get(f"/api/v1/analyses/{run_id}").json()
        if body.get("status") in ("succeeded", "failed", "empty"):
            break
        time.sleep(0.2)
    return sid


def _ask(c, token, sid, question):
    return c.post(
        "/api/v1/qa/ask",
        headers={"X-Session-Token": token, "Content-Type": "application/json"},
        json={"session_id": sid, "question": question},
    )


def _poll(c, run_id) -> dict:
    body = {}
    for _ in range(30):
        body = c.get(f"/api/v1/qa/{run_id}").json()
        if body.get("status") in ("succeeded", "failed", "empty", "cancelled", "interrupted"):
            return body
        time.sleep(0.2)
    return body


THREAD_FIELDS = ("thread_id", "turn_no", "context_turns_used", "thread_continued")


class TestApiQaThreadFields:
    def test_api_qa_response_thread_fields(self, app_client):
        """POST /ask 与 GET /{run_id} 同构携带线程四字段（§二）。"""
        app, c = app_client
        token = app.state.boot_token
        sid = _demo_session(app, c)

        # 第 1 轮：无历史 → 新线程
        r1 = _ask(c, token, sid, "观众最关心什么问题？")
        assert r1.status_code in (200, 202), f"qa/ask 提交失败：{r1.status_code} {r1.text[:200]}"
        body1 = r1.json()
        for key in THREAD_FIELDS:
            assert key in body1, f"POST 响应缺字段 {key}"
        assert body1["thread_id"].startswith("thr_")
        assert body1["turn_no"] == 1
        assert body1["context_turns_used"] == 0
        assert body1["thread_continued"] is False

        done1 = _poll(c, body1["run_id"])
        assert done1["status"] == "succeeded", f"首轮应成功：{done1.get('error')}"

        # 第 2 轮：同场次同范围 → 延续线程，带上 1 轮上下文
        r2 = _ask(c, token, sid, "那价格问题呢？")
        assert r2.status_code in (200, 202), f"追问提交失败：{r2.status_code} {r2.text[:200]}"
        body2 = r2.json()
        assert body2["thread_id"] == body1["thread_id"], "同场次同范围应延续线程"
        assert body2["turn_no"] == 2
        assert body2["context_turns_used"] == 1
        assert body2["thread_continued"] is True

        # 查询与提交响应同构
        g = c.get(f"/api/v1/qa/{body2['run_id']}")
        assert g.status_code == 200
        got = g.json()
        for key in THREAD_FIELDS:
            assert got[key] == body2[key], f"GET 与 POST 字段 {key} 不一致"

    def test_api_qa_thread_depth_rejects_400(self, app_client):
        """线程第 11 轮 → HTTP 400，文案含"请开新线程"（§四 异常文案）。"""
        app, c = app_client
        token = app.state.boot_token
        sid = _demo_session(app, c)

        # 直接提交 10 轮（不执行）快速建满线程；不同问题避开同问题幂等短路
        for i in range(10):
            rid = app.state.qa_service.submit_qa(
                session_id=sid, from_at=None, to_at=None,
                question=f"第 {i} 个互不相同的问题",
            )
            assert rid

        r = _ask(c, token, sid, "第 11 个新问题")
        assert r.status_code == 400, f"超限应 400：{r.status_code} {r.text[:200]}"
        assert "请开新线程" in r.json()["detail"]
