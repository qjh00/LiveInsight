"""DEV-29 REQ-29-01：任务 API（POST /api/v1/tasks、GET /api/v1/tasks/{id}）集成测试。

覆盖规格 §五 验收 A-29-01-1~7 与 §六 用例：
真实 create_app 装配 + FakeModelGateway（会话级强制，离线 fixture），
含任务提交/查询/结果 items/幂等/错误语义/写令牌/迁移表结构/回复状态账本。
"""
from __future__ import annotations

import sqlite3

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


def _demo_session(app, c, also_run_theme: bool = False) -> str:
    body = c.post(
        "/api/v1/demo/load", headers={"X-Session-Token": app.state.boot_token}
    ).json()
    sid = body["session_id"]

    # DEV-33 BUG-2：QA 任务需要 theme analysis 前置
    if also_run_theme:
        import time as _t
        r = c.post(
            "/api/v1/analyses/theme",
            headers={"X-Session-Token": app.state.boot_token, "Content-Type": "application/json"},
            json={"session_id": sid, "from_at": 0, "to_at": 9999999999},
        )
        rid = r.json()["run_id"]
        for _ in range(30):
            if c.get(f"/api/v1/analyses/{rid}").json().get("status") in ("succeeded", "failed", "empty"):
                break
            _t.sleep(0.2)
    return sid


class TestTasksApi:
    def test_post_tasks_theme_202_and_get_items(self, app_client):
        """A-29-01-1/3：提交 theme → 202 + queued；查询返回终态与结果 items（含证据引用）。"""
        app, c = app_client
        sid = _demo_session(app, c)
        r = c.post(
            "/api/v1/tasks",
            headers={"X-Session-Token": app.state.boot_token},
            json={"kind": "theme", "session_id": sid},
        )
        assert r.status_code == 202, f"提交应 202，实际 {r.status_code}: {r.text[:200]}"
        ack = r.json()
        assert ack["task_id"]
        assert ack["status"] == "queued"
        assert ack["deduplicated"] is False

        g = c.get(f"/api/v1/tasks/{ack['task_id']}")
        assert g.status_code == 200
        view = g.json()
        assert view["status"] == "succeeded", f"假模型应跑通，实际 {view['status']}: {view.get('error')}"
        assert view["result"]["items"], "succeeded 应有主题 items"
        item = view["result"]["items"][0]
        for key in ("conclusion_id", "type", "title", "summary", "evidence_status", "citations"):
            assert key in item, f"结果 item 缺字段 {key}"
        assert item["type"] == "theme"
        assert view["range"]["analyzed_count"] >= 1

    def test_post_tasks_qa_then_get(self, app_client):
        """提交 qa → 202；查询返回 answer 类型结果。"""
        app, c = app_client
        sid = _demo_session(app, c, also_run_theme=True)
        r = c.post(
            "/api/v1/tasks",
            headers={"X-Session-Token": app.state.boot_token},
            json={"kind": "qa", "session_id": sid, "question": "观众对物流的意见主要是什么？"},
        )
        assert r.status_code == 202, f"qa 提交应 202，实际 {r.status_code}: {r.text[:200]}"
        ack = r.json()
        g = c.get(f"/api/v1/tasks/{ack['task_id']}")
        assert g.status_code == 200
        view = g.json()
        assert view["status"] == "succeeded", f"假模型 QA 应跑通，实际 {view['status']}: {view.get('error')}"
        assert view["result"]["items"], "succeeded 应有回答 items"
        assert view["result"]["items"][0]["type"] == "answer"

    def test_post_tasks_accepts_alias(self, app_client):
        """REQ-30-01 A-30-01-6：任务提交统一解析——别名与场次编号等价，落库为真实 session_id。"""
        app, c = app_client
        sid = _demo_session(app, c)
        tok = {"X-Session-Token": app.state.boot_token}
        r = c.patch(f"/api/v1/sessions/{sid}", json={"alias": "demo-alias"}, headers=tok)
        assert r.status_code == 200, r.text[:200]

        r = c.post("/api/v1/tasks", headers=tok, json={"kind": "theme", "session_id": "DEMO-Alias"})
        assert r.status_code == 202, r.text[:200]
        task_id = r.json()["task_id"]
        g = c.get(f"/api/v1/tasks/{task_id}")
        assert g.status_code == 200

        conn = sqlite3.connect(str(app.state.settings.db_path))
        try:
            rows = conn.execute(
                "SELECT session_id FROM runs WHERE run_id = ?", (task_id,)
            ).fetchall()
        finally:
            conn.close()
        assert rows and rows[0][0] == sid, "别名解析后落库必须是真实 session_id"

    def test_post_tasks_unknown_alias_404(self, app_client):
        app, c = app_client
        tok = {"X-Session-Token": app.state.boot_token}
        r = c.post("/api/v1/tasks", headers=tok, json={"kind": "theme", "session_id": "没有这个别名"})
        assert r.status_code == 404, r.text[:200]
        assert r.json()["code"] == "SESSION_NOT_FOUND"

    def test_post_tasks_invalid_inputs(self, app_client):
        """A-29-01-4：空 session_id → 400；不存在场次 → 404；qa 缺/空问题 → 400；非法 kind → 422。"""
        app, c = app_client
        tok = {"X-Session-Token": app.state.boot_token}

        r = c.post("/api/v1/tasks", headers=tok, json={"kind": "theme", "session_id": ""})
        assert r.status_code == 400, r.text[:200]
        assert r.json()["code"] == "INVALID_SESSION_ID"

        r = c.post("/api/v1/tasks", headers=tok, json={"kind": "theme", "session_id": "ses_not_exist_000"})
        assert r.status_code == 404, r.text[:200]
        assert r.json()["code"] == "SESSION_NOT_FOUND"

        sid = _demo_session(app, c, also_run_theme=True)
        r = c.post("/api/v1/tasks", headers=tok, json={"kind": "qa", "session_id": sid})
        assert r.status_code == 400, r.text[:200]
        assert r.json()["code"] == "QA_QUESTION_INVALID"

        r = c.post("/api/v1/tasks", headers=tok, json={"kind": "qa", "session_id": sid, "question": ""})
        assert r.status_code == 400, r.text[:200]
        assert r.json()["code"] == "QA_QUESTION_INVALID"

        r = c.post("/api/v1/tasks", headers=tok, json={"kind": "bogus", "session_id": sid})
        assert r.status_code == 422, r.text[:200]

        # 错误信封不泄露堆栈
        assert "Traceback" not in r.text

    def test_post_tasks_channel_event_idempotent(self, app_client):
        """A-29-01-2：同 (platform, event_id) 重复 POST → 同 task_id + deduplicated=true。"""
        app, c = app_client
        sid = _demo_session(app, c)
        tok = {"X-Session-Token": app.state.boot_token}
        payload = {
            "kind": "theme",
            "session_id": sid,
            "channel": {
                "platform": "lark", "event_id": "evt_api_1",
                "chat_id": "oc_api", "user_id": "ou_api",
            },
        }
        r1 = c.post("/api/v1/tasks", headers=tok, json=payload)
        r2 = c.post("/api/v1/tasks", headers=tok, json=payload)
        assert r1.status_code == 202 and r2.status_code == 202
        a1, a2 = r1.json(), r2.json()
        assert a2["task_id"] == a1["task_id"]
        assert a1["deduplicated"] is False
        assert a2["deduplicated"] is True

    def test_post_tasks_requires_token_get_passes(self, app_client):
        """A-29-01-5：写端点无令牌 → 403；只读查询免令牌。"""
        app, c = app_client
        sid = _demo_session(app, c)
        r = c.post("/api/v1/tasks", json={"kind": "theme", "session_id": sid})
        assert r.status_code == 403, f"无令牌写应 403，实际 {r.status_code}"

        tok = {"X-Session-Token": app.state.boot_token}
        r = c.post("/api/v1/tasks", headers=tok, json={"kind": "theme", "session_id": sid})
        assert r.status_code == 202
        g = c.get(f"/api/v1/tasks/{r.json()['task_id']}")  # 不带令牌
        assert g.status_code == 200, f"GET 查询应免令牌，实际 {g.status_code}"

    def test_get_task_reply_status_via_mark_reply(self, app_client):
        """回复状态账本：mark_reply 失败/成功 → 查询可见，结果保留不重复分析。"""
        app, c = app_client
        sid = _demo_session(app, c)
        tok = {"X-Session-Token": app.state.boot_token}
        r = c.post(
            "/api/v1/tasks", headers=tok,
            json={"kind": "theme", "session_id": sid,
                  "channel": {"platform": "lark", "event_id": "evt_reply",
                              "chat_id": "oc", "user_id": "ou"}},
        )
        task_id = r.json()["task_id"]

        app.state.task_service.mark_reply(task_id, ok=False, error_masked="发送失败: TIMEOUT")
        view = c.get(f"/api/v1/tasks/{task_id}").json()
        assert view["reply"]["status"] == "failed"
        assert view["reply"]["error_masked"] == "发送失败: TIMEOUT"
        assert view["status"] == "succeeded", "回复失败不得影响已保存的分析结果"

        app.state.task_service.mark_reply(task_id, ok=True)
        view = c.get(f"/api/v1/tasks/{task_id}").json()
        assert view["reply"]["status"] == "replied"

    def test_pipeline_failure_marks_classified_error(self, app_client, monkeypatch):
        """失败处理分支回归：管线失败 → 分类错误落库，不得被失败处理器自身缺陷盖成 UNKNOWN。

        背景：真实模型冒烟暴露 analysis.py 失败分支误访问 AnalysisResult.attempts
        （字段不存在）→ AttributeError 掩盖真实失败原因。假模型恒成功走不到该分支。
        """
        from liveinsight.application.analysis_pipeline import AnalysisResult

        app, c = app_client
        sid = _demo_session(app, c)

        def fake_fail(*args, **kwargs):
            return AnalysisResult(
                success=False, snapshot_id="snap_stub", chunk_plan=None,
                map_outputs=None, reduce_output=None, model_id="stub",
                failed_stage="map", error_kind=None,
                error_detail="模型调用失败: TIMEOUT",
            )

        monkeypatch.setattr(
            app.state.analysis_service._pipeline, "run_theme_analysis", fake_fail
        )
        r = c.post(
            "/api/v1/tasks",
            headers={"X-Session-Token": app.state.boot_token},
            json={"kind": "theme", "session_id": sid},
        )
        assert r.status_code == 202
        view = c.get(f"/api/v1/tasks/{r.json()['task_id']}").json()
        assert view["status"] == "failed"
        assert view["error"]["kind"] == "MAP_CHUNK_FAILED", (
            f"应分类为 MAP_CHUNK_FAILED，实际 {view['error']}"
        )
        assert "TIMEOUT" in (view["error"]["detail_masked"] or ""), (
            f"真实失败原因必须保留，实际 {view['error']}"
        )
        assert "AttributeError" not in str(view["error"]), "失败处理器不得再抛 AttributeError"

    def test_channel_tasks_table_and_unique_index(self, app_client):
        """A-29-01-6：迁移 0002 建 channel_tasks 表 + (platform, event_id) 唯一索引。"""
        app, c = app_client
        db_path = app.state.settings.db_path
        conn = sqlite3.connect(str(db_path))
        try:
            tables = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()}
            assert "channel_tasks" in tables, f"缺 channel_tasks 表: {sorted(tables)}"

            found = False
            for row in conn.execute("PRAGMA index_list(channel_tasks)").fetchall():
                if row[2]:  # unique
                    cols = [r[2] for r in conn.execute(
                        f"PRAGMA index_info({row[1]})"
                    ).fetchall()]
                    if cols == ["platform", "event_id"]:
                        found = True
            assert found, "channel_tasks 缺 (platform, event_id) 唯一索引"
        finally:
            conn.close()
