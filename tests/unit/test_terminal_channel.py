"""终端渠道适配器单元测试（DEV-29 S4 REQ-29-04，先红后绿）。

覆盖：消息归一化固定口径、回复输出、EOF 干净退出、
双入口一致性（同一命令经终端与飞书消息走同一装配产出的网关 → 回复逐字一致）。
"""
from __future__ import annotations

import io
import threading

from liveinsight.adapters.channel.registry import ChannelContext
from liveinsight.adapters.channel.terminal_channel import TerminalChannel


class _StubTaskService:
    """最小任务服务替身：只记录提交，供 /analyze 路径断言。"""

    def __init__(self):
        self.submitted = []

    def submit_theme_task(self, session_id, from_at, to_at, request_id=None, channel=None):
        from liveinsight.application.task_service import TaskAck

        self.submitted.append((session_id, from_at, to_at))
        return TaskAck("run_t1", "theme_analysis", "queued", False)

    def get_task(self, task_id):
        return {"task_id": task_id, "run_type": "theme_analysis", "status": "succeeded",
                "range": {}, "result": {"items": []}, "error": None, "reply": None}

    def execute_task(self, task_id, question=None):
        pass

    def mark_reply(self, task_id, ok, error_masked=None):
        pass


def _terminal_pair(stub=None, spawn=None):
    """构造 (terminal channel, 输出缓冲)：网关/命令层走 registry 统一装配。"""
    out = io.StringIO()
    ch = TerminalChannel(stdin=io.StringIO(""), stdout=out)
    ctx = ChannelContext(
        task_service=stub or _StubTaskService(),
        session_lister=lambda limit: [],
        spawn=spawn or (lambda fn: fn()),
    )
    ch.bind(ctx.build_gateway(ch.send_text, allowed_users={"terminal"}))
    return ch, out


class TestMessageNormalization:
    def test_make_message_fixed_fields(self):
        ch, _ = _terminal_pair()
        msg = ch.make_message("/help")
        assert msg.platform == "terminal"
        assert msg.chat_id == "terminal"
        assert msg.user_id == "terminal"
        assert msg.text == "/help"
        assert msg.event_id.startswith("term:")

    def test_event_ids_are_unique(self):
        ch, _ = _terminal_pair()
        ids = {ch.make_message("x").event_id for _ in range(3)}
        assert len(ids) == 3


class TestSendText:
    def test_send_text_prints_to_stdout(self):
        ch, out = _terminal_pair()
        mid = ch.send_text("terminal", "你好")
        assert "你好" in out.getvalue()
        assert mid.startswith("term_msg_")


class TestLoopLifecycle:
    def test_eof_clean_exit(self):
        """stdin 耗尽（EOF）→ 循环干净退出不挂死。"""
        out = io.StringIO()
        ch = TerminalChannel(stdin=io.StringIO("/help\n"), stdout=out)
        ctx = ChannelContext(
            task_service=_StubTaskService(), session_lister=lambda limit: [],
            spawn=lambda fn: fn(),
        )
        ch.bind(ctx.build_gateway(ch.send_text, allowed_users={"terminal"}))
        ch.start()
        ch._thread.join(timeout=5)
        assert not ch._thread.is_alive(), "EOF 后线程应退出"
        assert "可用命令" in out.getvalue()

    def test_blank_lines_skipped(self):
        out = io.StringIO()
        ch = TerminalChannel(stdin=io.StringIO("   \n\n"), stdout=out)
        ctx = ChannelContext(
            task_service=_StubTaskService(), session_lister=lambda limit: [],
            spawn=lambda fn: fn(),
        )
        ch.bind(ctx.build_gateway(ch.send_text, allowed_users={"terminal"}))
        ch._loop()
        assert out.getvalue() == ""


class TestParityWithLark:
    def test_same_command_same_reply(self):
        """双入口一致性：同一命令经终端消息与飞书消息进同一装配的网关 → 回复逐字一致。"""
        from liveinsight.application.im_gateway import ChannelMessage

        stub_a, stub_b = _StubTaskService(), _StubTaskService()
        out_a, out_b = io.StringIO(), io.StringIO()
        ch_term = TerminalChannel(stdin=io.StringIO(""), stdout=out_a)
        ctx = ChannelContext(task_service=stub_a, session_lister=lambda limit: [], spawn=lambda fn: fn())
        ch_term.bind(ctx.build_gateway(ch_term.send_text, allowed_users={"terminal"}))

        # 飞书侧：同一装配函数 + 飞书风格消息（send_text 用缓冲模拟）
        sent_lark: list[str] = []
        ctx_b = ChannelContext(task_service=stub_b, session_lister=lambda limit: [], spawn=lambda fn: fn())
        gw_lark = ctx_b.build_gateway(lambda c, t: sent_lark.append(t) or "m", allowed_users={"ou_1"})

        for text in ("/help", "/sessions", "普通文本回显"):
            ch_term.run_line(text)
            gw_lark.handle(ChannelMessage(
                platform="feishu", event_id=f"e_{text}", chat_id="oc_1", user_id="ou_1", text=text,
            ))

        expected = "".join(t + "\n" for t in sent_lark)
        assert out_a.getvalue() == expected, "终端与飞书回复应逐字一致"

    def test_terminal_command_reaches_task_service(self):
        stub = _StubTaskService()
        ch, out = _terminal_pair(stub=stub)
        ch.run_line("/analyze demo 2026-12-10T14:00~2026-12-10T15:00")
        assert stub.submitted and stub.submitted[0][0] == "demo"
        assert "已受理" in out.getvalue()
