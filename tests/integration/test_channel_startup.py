"""渠道启动选择与终端端到端集成测试（DEV-29 S4 REQ-29-04，先红后绿）。

覆盖验收：
- A-29-04-2：IM_CHANNELS 配置选择——关一方另一方可用（未列渠道完全不装配）；
- A-29-04-3：未注册渠道名告警跳过；
- A-29-04-4：终端 /analyze <别名> 走完整任务链路（假模型），结果回发终端输出 + mark_reply 记账。
"""
from __future__ import annotations

import io
import logging
import re
import sqlite3
from types import SimpleNamespace

import pytest

from tests.conftest import make_settings


# ================================================================
# A-29-04-2 / A-29-04-3：配置选择（关一方另一方可用）
# ================================================================


class TestChannelSelection:
    def _run_selection(self, tmp_path, monkeypatch, im_channels: str, force_fake: bool = False):
        from liveinsight.adapters.channel import registry
        from liveinsight.app import _start_im_channels, create_app

        called: list[str] = []

        def fake_starter(name):
            def _starter(ctx):
                called.append(name)
                return SimpleNamespace(start=lambda: None, stop=lambda: None)
            return _starter

        monkeypatch.setitem(registry.CHANNEL_REGISTRY, "lark", fake_starter("lark"))
        monkeypatch.setitem(registry.CHANNEL_REGISTRY, "terminal", fake_starter("terminal"))

        settings = make_settings(tmp_path, im_channels=im_channels)
        app = create_app(settings)
        _start_im_channels(app, settings, force_fake=force_fake, logger=logging.getLogger("test"))
        return called, app

    def test_only_terminal_configured_lark_never_assembled(self, tmp_path, monkeypatch):
        """关飞书开终端：lark 启动器零调用（不读凭证、不起线程）。"""
        called, app = self._run_selection(tmp_path, monkeypatch, "terminal")
        assert called == ["terminal"]
        assert [n for n, _ in app.state.im_channels] == ["terminal"]

    def test_only_lark_configured_terminal_not_assembled(self, tmp_path, monkeypatch):
        called, _ = self._run_selection(tmp_path, monkeypatch, "lark")
        assert called == ["lark"]

    def test_none_starts_nothing(self, tmp_path, monkeypatch):
        called, app = self._run_selection(tmp_path, monkeypatch, "none")
        assert called == []
        assert app.state.im_channels == []

    def test_unknown_name_warns_and_others_start(self, tmp_path, monkeypatch, caplog):
        with caplog.at_level(logging.WARNING):
            called, _ = self._run_selection(tmp_path, monkeypatch, "terminal,foo")
        assert called == ["terminal"]
        assert any("foo" in r.message for r in caplog.records)


# ================================================================
# A-29-04-4：终端端到端（别名引用 + 假模型 + 回发记账）
# ================================================================


class TestTerminalEndToEnd:
    def test_terminal_analyze_alias_end_to_end(self, tmp_path):
        """终端输入 /analyze <别名>：任务成功、结果打印终端、mark_reply 记账、落库真实 session_id。"""
        from fastapi.testclient import TestClient

        from liveinsight.adapters.channel.registry import ChannelContext
        from liveinsight.adapters.channel.terminal_channel import TerminalChannel
        from liveinsight.adapters.db.repositories import SqlSessionRepository
        from liveinsight.app import create_app

        settings = make_settings(tmp_path)
        app = create_app(settings)
        c = TestClient(app, raise_server_exceptions=False)
        tok = {"X-Session-Token": app.state.boot_token}
        sid = c.post("/api/v1/demo/load", headers=tok).json()["session_id"]
        assert c.patch(f"/api/v1/sessions/{sid}", json={"alias": "term-demo"}, headers=tok).status_code == 200

        out = io.StringIO()
        ch = TerminalChannel(stdin=io.StringIO("/analyze term-demo\n"), stdout=out)
        ctx = ChannelContext(
            task_service=app.state.task_service,
            session_lister=lambda limit: SqlSessionRepository(app.state.engine).list(limit=limit),
            spawn=lambda fn: fn(),  # 测试内联执行后台任务
        )
        ch.bind(ctx.build_gateway(ch.send_text, allowed_users={"terminal"}))
        ch._loop()  # 同步跑到 EOF

        text = out.getvalue()
        assert "已受理" in text, text[:300]
        assert "完成（主题分析）" in text, text[:300]

        m = re.search(r"任务 (run_\w+)", text)
        assert m, f"输出中未找到任务号：{text[:300]}"
        run_id = m.group(1)

        conn = sqlite3.connect(str(settings.db_path))
        try:
            run = conn.execute(
                "SELECT session_id, status FROM runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            reply = conn.execute(
                "SELECT reply_status FROM channel_tasks WHERE run_id = ?", (run_id,)
            ).fetchone()
        finally:
            conn.close()
        assert run and run[0] == sid and run[1] == "succeeded", f"落库应为真实 session_id: {run}"
        assert reply and reply[0] == "replied", f"mark_reply 应记账 replied: {reply}"
