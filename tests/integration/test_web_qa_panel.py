"""DEV-31 T7：Web 问答面板集成测试（先红后绿）。

覆盖（specs/dev-31-multi-turn-qa.md §六）：
  - test_web_qa_panel_renders_and_asks：面板渲染 + 带令牌提交问题 → 轮询出
    回答 + 证据引用 + 线程标注；追问历史按轮次展示（A-31-01-1/5 的 Web 口径）
  - test_web_qa_panel_escapes_xss：问题含 <script> → 页面转义输出不执行；
    面板模板禁用 |safe（§四 XSS 边界）

真实 create_app 装配 + FakeModelGateway（会话级强制，离线 fixture）。
"""
from __future__ import annotations

import html
import re
from pathlib import Path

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
        import time; time.sleep(0.2)
    return sid


def _ask(c, token, sid, question):
    return c.post(
        "/qa/ask",
        headers={"X-Session-Token": token},
        data={"question": question, "session_id": sid, "from_at": "", "to_at": ""},
    )


def _run_id_of(fragment: str) -> str:
    m = re.search(r'hx-get="/qa/runs/(run_[0-9a-f]+)"', fragment)
    assert m is not None, f"未终态轮次应带轮询片段地址：{fragment[:300]}"
    return m.group(1)


def _poll_turn(c, run_id) -> str:
    text = ""
    for _ in range(30):
        text = c.get(f"/qa/runs/{run_id}").text
        if "qa-poll" not in text:  # 终态卡片不再带轮询属性
            return text
    return text


class TestWebQaPanel:
    def test_web_qa_panel_renders_and_asks(self, app_client):
        """面板提交问题（带令牌）→ 轮询出回答 + 引用 + 线程标注；追问历史按轮次展示。"""
        app, c = app_client
        token = app.state.boot_token
        sid = _demo_session(app, c)

        # 1. 分析页底部有面板（输入框 + 提交）
        page = c.get(f"/analysis?session_id={sid}").text
        assert 'id="qa-panel"' in page, "分析页应挂问答面板"
        assert 'name="question"' in page, "面板应有问题输入框"
        assert 'hx-post="/qa/ask"' in page

        # 2. 首轮提交（带写令牌）→ 回执碎片含问题与轮次标注
        r1 = _ask(c, token, sid, "观众最关心什么问题？")
        assert r1.status_code == 200, f"面板提交失败：{r1.status_code} {r1.text[:200]}"
        assert "观众最关心什么问题？" in r1.text
        assert "第 1 轮" in r1.text
        assert "本轮为独立问答，不沿用前文" in r1.text

        # 3. 轮询出回答 + 证据引用 + 线程标注
        rid1 = _run_id_of(r1.text)
        turn1 = _poll_turn(c, rid1)
        assert "完成" in turn1, f"假模型应跑通：{turn1[:300]}"
        assert "qa-answer" in turn1, "应展示回答"
        assert re.search(r"c\d{6}", turn1), "应展示证据引用编号"
        assert "引用" in turn1

        # 4. 追问 → 已关联前文（第 2 轮）
        r2 = _ask(c, token, sid, "那价格问题呢？")
        assert r2.status_code == 200, r2.text[:200]
        assert "第 2 轮" in r2.text
        assert "已关联前文" in r2.text
        _poll_turn(c, _run_id_of(r2.text))

        # 5. 追问历史按轮次展示（页面刷新后两轮按序可见）
        page2 = c.get(f"/analysis?session_id={sid}").text
        assert "观众最关心什么问题？" in page2 and "那价格问题呢？" in page2
        assert page2.index("第 1 轮") < page2.index("第 2 轮"), "历史应按轮次升序"

    def test_web_qa_panel_escapes_xss(self, app_client):
        """问题含 <script> → 页面转义输出；面板模板禁用 |safe（§四）。"""
        app, c = app_client
        token = app.state.boot_token
        sid = _demo_session(app, c)
        payload = "<script>alert(1)</script>"

        escaped = html.escape(payload)  # 转义实体形态（lt/gt），运行时计算避免手写实体
        r = _ask(c, token, sid, payload)
        assert r.status_code == 200, r.text[:200]
        assert payload not in r.text, "原始脚本不得出现在响应中"
        assert escaped in r.text, "问题应被转义输出"

        page = c.get(f"/analysis?session_id={sid}").text
        assert payload not in page, "历史中的问题不得以可执行形态出现"
        assert escaped in page

        # 模板禁用 |safe（跳过转义过滤器），锁定转义口径
        tpl_dir = Path(__file__).resolve().parent.parent.parent / "src" / "liveinsight" / "web" / "templates"
        for name in ("analysis/_qa_panel.html", "analysis/_qa_turn.html"):
            src = (tpl_dir / name).read_text(encoding="utf-8")
            assert "|safe" not in src, f"{name} 禁用 |safe"


class TestWebQaPanelErrorFeedback:
    """DEV-40 R-40-2：页面问答提交对前置校验失败应返回可见错误提示，而非 500/无反馈。"""

    def _create_session(self, app, c, name: str) -> str:
        token = app.state.boot_token
        r = c.post(
            "/api/v1/sessions",
            headers={"X-Session-Token": token},
            json={"name": name, "platform": "douyin", "room_id": "ROOM-QA-ERR"},
        )
        assert r.status_code == 201, r.text[:200]
        return r.json()["session_id"]

    def test_submit_without_theme_analysis_shows_error(self, app_client):
        app, c = app_client
        token = app.state.boot_token
        sid = self._create_session(app, c, "无主题分析场")

        r = _ask(c, token, sid, "观众最关心什么问题？")
        assert r.status_code == 200, f"应返回可替换的面板片段而非 500：{r.status_code} {r.text[:200]}"
        assert "qa-error" in r.text
        assert "当前场次尚未完成主题分析" in r.text
        assert "第 1 轮" not in r.text
        assert "qa-answer" not in r.text

    def test_submit_empty_theme_session_shows_error(self, app_client):
        app, c = app_client
        token = app.state.boot_token
        sid = self._create_session(app, c, "空评论场")

        # 空评论场次跑主题分析 → 终态 empty（不视为已完成）
        sub = c.post(
            "/api/v1/analyses/theme",
            headers={"X-Session-Token": token, "Content-Type": "application/json"},
            json={"session_id": sid},
        )
        assert sub.status_code in (200, 201, 202)
        rid = sub.json()["run_id"]
        status = None
        for _ in range(50):
            body = c.get(f"/api/v1/analyses/{rid}").json()
            status = body.get("status")
            if status in ("succeeded", "failed", "empty", "cancelled", "interrupted"):
                break
            import time
            time.sleep(0.1)
        assert status == "empty", f"空评论场次主题分析应为 empty，实际 {status}"

        r = _ask(c, token, sid, "观众最关心什么问题？")
        assert r.status_code == 200, f"应返回可替换的面板片段而非 500：{r.status_code} {r.text[:200]}"
        assert "qa-error" in r.text
        assert "当前场次尚未完成主题分析" in r.text
        assert "范围内没有评论" not in r.text, "不应展示假回答状态"
        assert "qa-answer" not in r.text

    def test_submit_unknown_session_shows_error(self, app_client):
        app, c = app_client
        token = app.state.boot_token

        r = _ask(c, token, "ses_not_exist", "观众最关心什么问题？")
        assert r.status_code == 200, f"未知场次应返回友好面板提示而非 500：{r.status_code} {r.text[:200]}"
        assert "qa-error" in r.text
        assert "场次不存在" in r.text
        assert "qa-answer" not in r.text
