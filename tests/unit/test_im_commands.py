"""IM 命令层单元测试（DEV-29 S3 第③步 REQ-29-03，先红后绿）。

覆盖：命令解析（五命令 + 非命令 + 未知命令）、/help /sessions /analyze /ask /task、
长任务"先回执后后台执行"（analyze/ask → ack → 线程执行 → 结果回发 + mark_reply 记账）、
时间范围解析、错误路径（缺参/场次不存在/非法问题/任务不存在）、
网关路由（命令分发 / 非命令仍 echo / 命令异常不炸长连接）。
"""
from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import pytest

from liveinsight.application.im_commands import (
    HELP_TEXT,
    CommandRouter,
    format_task_result,
    parse_command,
)
from liveinsight.application.im_gateway import ChannelMessage, IMGateway
from liveinsight.application.sessions import SessionNotFoundError
from liveinsight.application.task_service import TaskAck


# ---------------------------------------------------------- 替身


def _msg(
    text: str = "/help",
    user_id: str = "ou_alice",
    event_id: str = "evt_1",
    chat_id: str = "oc_1",
    platform: str = "feishu",
) -> ChannelMessage:
    return ChannelMessage(
        platform=platform,
        event_id=event_id,
        chat_id=chat_id,
        user_id=user_id,
        text=text,
    )


def _task_dict(task_id: str = "run_1", **overrides) -> dict:
    """get_task 返回结构的最小样本（对齐 TaskService.get_task）。"""
    task = {
        "task_id": task_id,
        "run_type": "theme_analysis",
        "status": "succeeded",
        "started_at": 1700000000.0,
        "finished_at": 1700000100.0,
        "duration_ms": 100000,
        "range": {"total_in_range": 100, "analyzed_count": 90},
        "result": {
            "items": [
                {
                    "conclusion_id": "con_1",
                    "type": "theme",
                    "title": "价格讨论",
                    "summary": "观众集中在讨论优惠力度",
                    "evidence_status": "valid",
                    "citations": [
                        {"selection_key": "c000001", "status": "valid"},
                        {"selection_key": "c000002", "status": "invalid"},
                    ],
                }
            ]
        },
        "error": None,
        "reply": {"status": "pending", "error_masked": None},
    }
    task.update(overrides)
    return task


class FakeTaskService:
    """记录调用的任务服务替身（可注入提交/执行异常与查询结果）。"""

    def __init__(self) -> None:
        self.submitted: list[tuple] = []
        self.executed: list[tuple] = []
        self.replies: list[tuple] = []
        self.task = _task_dict()
        self.get_missing = False
        self.submit_error: Exception | None = None
        self.execute_error: Exception | None = None
        self.dedup = False
        # DEV-31 T6：线程归属信息（回执文案标注用；None = 不标注）
        self.turn_no: int | None = None
        self.thread_continued: bool | None = None

    def submit_theme_task(self, session_id, from_at, to_at, request_id=None, channel=None):
        if self.submit_error is not None:
            raise self.submit_error
        self.submitted.append(("theme", session_id, from_at, to_at, request_id, channel))
        return TaskAck("run_1", "theme_analysis", "queued", self.dedup)

    def submit_qa_task(self, session_id, from_at, to_at, question, request_id=None, channel=None):
        if self.submit_error is not None:
            raise self.submit_error
        self.submitted.append(("qa", session_id, from_at, to_at, question, channel))
        return TaskAck(
            "run_1", "qa", "queued", self.dedup,
            turn_no=self.turn_no, thread_continued=self.thread_continued,
        )

    def execute_task(self, task_id, question=None):
        if self.execute_error is not None:
            raise self.execute_error
        self.executed.append((task_id, question))

    def get_task(self, task_id):
        if self.get_missing:
            return None
        return self.task

    def mark_reply(self, task_id, ok, error_masked=None):
        self.replies.append((task_id, ok, error_masked))


class FakeSender:
    def __init__(self, fail: bool = False) -> None:
        self.sent: list[tuple[str, str]] = []
        self.fail = fail

    def __call__(self, chat_id: str, text: str) -> str:
        if self.fail:
            raise RuntimeError("send failed")
        self.sent.append((chat_id, text))
        return "om_1"


def _sessions() -> list:
    return [
        SimpleNamespace(
            session_id="s1", name="双十二专场",
            started_at=1700000000.0, ended_at=1700003600.0,
        ),
        SimpleNamespace(
            session_id="s2", name="年货节",
            started_at=1700100000.0, ended_at=None,
        ),
    ]


def _router(service=None, sender=None, sessions=None, spawn=None):
    sender = sender if sender is not None else FakeSender()
    service = service if service is not None else FakeTaskService()
    router = CommandRouter(
        task_service=service,
        session_lister=lambda limit: (sessions if sessions is not None else _sessions())[:limit],
        send_text=sender,
        spawn=spawn or (lambda fn: fn()),  # 测试内联执行后台任务
    )
    return router, service, sender


# ---------------------------------------------------------- 解析


class TestParseCommand:
    def test_plain_text_is_not_command(self):
        assert parse_command("你好") == ("text", "你好")

    def test_known_commands_case_insensitive(self):
        assert parse_command("/help") == ("help", "")
        assert parse_command("/SESSIONS") == ("sessions", "")
        assert parse_command("/analyze s1 看负面") == ("analyze", "s1 看负面")
        assert parse_command("/ask s1 观众在聊什么") == ("ask", "s1 观众在聊什么")
        assert parse_command("/task run_1") == ("task", "run_1")

    def test_unknown_command(self):
        assert parse_command("/foo bar") == ("unknown", "/foo bar")


# ---------------------------------------------------------- /help 与未知命令


class TestHelp:
    def test_help_lists_five_commands(self):
        router, _, sender = _router()
        reply = router.dispatch(_msg("/help"))
        assert reply is not None
        for cmd in ("/help", "/sessions", "/analyze", "/ask", "/task"):
            assert cmd in reply, f"/help 说明缺少 {cmd}"

    def test_unknown_command_sends_help_hint(self):
        router, _, _ = _router()
        reply = router.dispatch(_msg("/foo"))
        assert "未知命令" in reply
        assert "/analyze" in reply

    def test_plain_text_returns_none_for_echo(self):
        """非命令文本由网关原样回复（echo），命令层返回 None。"""
        router, _, _ = _router()
        assert router.dispatch(_msg("你好")) is None


# ---------------------------------------------------------- /sessions


class TestSessions:
    def test_sessions_lists_ids_and_names(self):
        router, _, _ = _router()
        reply = router.dispatch(_msg("/sessions"))
        assert "s1" in reply and "双十二专场" in reply
        assert "s2" in reply and "年货节" in reply
        assert "/analyze" in reply, "列表后应提示分析用法"

    def test_sessions_shows_alias(self):
        """REQ-30-01：列表显示别名便于直接复制引用；未设置别名显示占位符。"""
        sessions = [
            SimpleNamespace(
                session_id="ses_a", name="双十二专场",
                started_at=1700000000.0, ended_at=None, alias="d12",
            ),
            SimpleNamespace(
                session_id="ses_b", name="无别名场次",
                started_at=None, ended_at=None, alias=None,
            ),
        ]
        router, _, _ = _router(sessions=sessions)
        reply = router.dispatch(_msg("/sessions"))
        assert "d12" in reply and "ses_a" in reply
        assert "ses_b" in reply

    def test_sessions_empty_hint(self):
        router, _, _ = _router(sessions=[])
        reply = router.dispatch(_msg("/sessions"))
        assert "还没有场次" in reply or "还没有" in reply


# ---------------------------------------------------------- /analyze


class TestAnalyze:
    def test_missing_args_usage(self):
        router, service, _ = _router()
        reply = router.dispatch(_msg("/analyze"))
        assert "用法" in reply
        assert service.submitted == []

    def test_full_range_submit_and_ack(self):
        """不带时间范围 → 全场次（from/to 均为 None），回执带任务号与查询提示。"""
        router, service, _ = _router()
        reply = router.dispatch(_msg("/analyze s1 看负面评论"))

        assert service.submitted[0][0] == "theme"
        assert service.submitted[0][1] == "s1"
        assert service.submitted[0][2] is None and service.submitted[0][3] is None
        ch = service.submitted[0][5]
        assert ch.platform == "feishu" and ch.event_id == "evt_1"
        assert ch.chat_id == "oc_1" and ch.user_id == "ou_alice"
        assert "已受理" in reply and "run_1" in reply and "/task run_1" in reply

    def test_range_parsed_to_timestamps(self):
        router, service, _ = _router()
        reply = router.dispatch(
            _msg("/analyze s1 2026-12-10T14:00~2026-12-10T15:00 看负面")
        )

        _, _, from_at, to_at, _, _ = service.submitted[0]
        assert from_at == datetime(2026, 12, 10, 14, 0).timestamp()
        assert to_at == datetime(2026, 12, 10, 15, 0).timestamp()
        assert "已受理" in reply

    def test_date_only_range_covers_whole_day(self):
        """纯日期范围：起始取当天 00:00，结束取当天 23:59:59。"""
        router, service, _ = _router()
        router.dispatch(_msg("/analyze s1 2026-12-10~2026-12-11"))

        _, _, from_at, to_at, _, _ = service.submitted[0]
        assert from_at == datetime(2026, 12, 10, 0, 0).timestamp()
        assert to_at == datetime(2026, 12, 11, 23, 59, 59).timestamp()

    def test_bad_range_rejected(self):
        router, service, _ = _router()
        reply = router.dispatch(_msg("/analyze s1 abc~def 干活"))
        assert "时间范围" in reply or "无法解析" in reply
        assert service.submitted == []

    def test_unknown_session_message(self):
        router, service, _ = _router()
        service.submit_error = SessionNotFoundError("场次不存在：sx")
        reply = router.dispatch(_msg("/analyze sx 干活"))
        assert "不存在" in reply

    def test_unknown_ref_message_mentions_alias(self):
        """REQ-30-01：引用（别名或编号）未知时的提示要引导 /sessions 并提到别名。"""
        router, service, _ = _router()
        service.submit_error = SessionNotFoundError("场次引用不存在：sx")
        reply = router.dispatch(_msg("/ask sx 观众关心什么"))
        assert "不存在" in reply and "别名" in reply

    def test_help_and_usage_mention_alias(self):
        router, _, _ = _router()
        reply = router.dispatch(_msg("/help"))
        assert "别名" in reply

    def test_requirement_caveat_when_given(self):
        """主题分析为固定流程：处理要求不改变分析行为，回执必须明示。"""
        router, _, _ = _router()
        reply = router.dispatch(_msg("/analyze s1 只看负面"))
        assert "处理要求" in reply

    def test_deduplicated_ack_notes_reuse(self):
        router, service, _ = _router()
        service.dedup = True
        reply = router.dispatch(_msg("/analyze s1 干活"))
        assert "复用" in reply or "重复" in reply

    def test_background_result_sent_and_marked(self):
        """先回执后执行：内联 spawn 下 execute 被调用，结果回发原会话并 mark_reply(ok)。"""
        router, service, sender = _router()
        router.dispatch(_msg("/analyze s1 干活"))

        assert service.executed == [("run_1", None)]
        result_texts = [t for _, t in sender.sent]
        assert any("run_1" in t and "价格讨论" in t for t in result_texts), sender.sent
        assert service.replies == [("run_1", True, None)]

    def test_execute_failure_still_replies_and_marks(self):
        """执行抛异常（safe_execute 兜底之外的防御）：回执出错提示并记账送达。"""
        router, service, sender = _router()
        service.execute_error = RuntimeError("boom")
        router.dispatch(_msg("/analyze s1 干活"))

        assert service.executed == []
        assert any("出错" in t for _, t in sender.sent)
        assert service.replies == [("run_1", True, None)]

    def test_result_send_failure_marks_reply_failed(self):
        """结果回发失败：结果保留在库（不重复分析），mark_reply(ok=False) 记账。"""
        sender = FakeSender(fail=True)
        router, service, _ = _router(sender=sender)
        router.dispatch(_msg("/analyze s1 干活"))

        assert service.replies and service.replies[0][1] is False
        assert service.replies[0][2], "失败须登记脱敏错误类型"


# ---------------------------------------------------------- /ask


class TestAsk:
    def test_missing_args_usage(self):
        router, service, _ = _router()
        reply = router.dispatch(_msg("/ask s1"))
        assert "用法" in reply
        assert service.submitted == []

    def test_ask_submits_with_question_and_finishes(self):
        router, service, sender = _router()
        reply = router.dispatch(_msg("/ask s1 观众最关心什么"))

        kind, sid, _, _, question, _ = service.submitted[0]
        assert kind == "qa" and sid == "s1" and question == "观众最关心什么"
        assert "已受理" in reply and "run_1" in reply
        assert service.executed == [("run_1", "观众最关心什么")]
        assert service.replies == [("run_1", True, None)]

    def test_missing_question_usage(self):
        router, service, _ = _router()
        reply = router.dispatch(_msg("/ask s1"))
        assert "用法" in reply
        assert service.submitted == []

    def test_invalid_question_message(self):
        router, service, _ = _router()
        service.submit_error = ValueError("问题不能为空")
        reply = router.dispatch(_msg("/ask s1 观众在问啥"))
        assert "提交失败" in reply and "问题" in reply

    def test_im_followup_reply_marks_thread(self):
        """DEV-31 T6：追问回执标注"已关联前文（第 N 轮）"（§二）。"""
        router, service, _ = _router()
        service.turn_no = 3
        service.thread_continued = True
        reply = router.dispatch(_msg("/ask s1 那价格问题呢"))
        assert "已关联前文（第 3 轮）" in reply, reply

    def test_im_new_thread_reply_marks_independent(self):
        """DEV-31 T6：新线程（换场次/换范围断开）回执标注"本轮为独立问答，不沿用前文"（A-31-01-2）。"""
        router, service, _ = _router()
        service.turn_no = 1
        service.thread_continued = False
        reply = router.dispatch(_msg("/ask s2 观众最关心什么"))
        assert "本轮为独立问答，不沿用前文" in reply, reply


# ---------------------------------------------------------- /task


class TestTaskCommand:
    def test_missing_args_usage(self):
        router, _, _ = _router()
        reply = router.dispatch(_msg("/task"))
        assert "用法" in reply

    def test_task_not_found(self):
        router, service, _ = _router()
        service.get_missing = True
        reply = router.dispatch(_msg("/task run_x"))
        assert "找不到任务" in reply

    def test_task_running_message(self):
        router, service, _ = _router()
        service.task = _task_dict(status="running")
        reply = router.dispatch(_msg("/task run_1"))
        assert "仍在" in reply and "running" in reply

    def test_task_success_format_includes_items(self):
        router, service, _ = _router()
        reply = router.dispatch(_msg("/task run_1"))
        assert "价格讨论" in reply
        assert "观众集中在讨论优惠力度" in reply
        assert "引用" in reply and "2" in reply
        assert "100" in reply and "90" in reply, "应显示范围内总数与分析数"

    def test_task_failed_shows_error(self):
        router, service, _ = _router()
        service.task = _task_dict(
            status="failed",
            error={"kind": "MODEL_TIMEOUT", "stage": "map", "detail_masked": "超时***"},
        )
        reply = router.dispatch(_msg("/task run_1"))
        assert "失败" in reply and "MODEL_TIMEOUT" in reply


class TestFormatTaskResult:
    def test_qa_run_type_label(self):
        task = _task_dict(run_type="qa")
        text = format_task_result(task)
        assert "问答" in text

    def test_empty_status(self):
        task = _task_dict(status="empty", result=None)
        text = format_task_result(task)
        assert "没有评论" in text or "未分析" in text

    def test_im_reply_marks_snapshot_degraded(self):
        """DEV-31 T6：追问首轮快照缺失降级 → 结果文案标注"前文快照缺失，本轮为独立问答"（§四）。"""
        degraded = _task_dict(
            run_type="qa",
            thread={"turn_no": 2, "thread_continued": True, "snapshot_degraded": True},
        )
        assert "前文快照缺失，本轮为独立问答" in format_task_result(degraded)

        normal = _task_dict(
            run_type="qa",
            thread={"turn_no": 2, "thread_continued": True, "snapshot_degraded": False},
        )
        assert "前文快照缺失" not in format_task_result(normal)


# ---------------------------------------------------------- 网关路由


class TestGatewayRouting:
    def test_slash_command_dispatched(self):
        sender = FakeSender()
        router, _, _ = _router(sender=sender)
        gw = IMGateway(allowed_users=["ou_alice"], send_text=sender, commands=router)

        action = gw.handle(_msg("/help"))

        assert action == "command"
        assert sender.sent and "/analyze" in sender.sent[0][1]

    def test_plain_text_still_echoes(self):
        sender = FakeSender()
        router, _, _ = _router(sender=sender)
        gw = IMGateway(allowed_users=["ou_alice"], send_text=sender, commands=router)

        action = gw.handle(_msg("你好"))

        assert action == "echoed"
        assert sender.sent == [("oc_1", "你好")]

    def test_router_exception_swallowed(self):
        """命令层抛异常不得杀死长连接：回复错误提示并返回 command_failed。"""

        class BoomRouter:
            def dispatch(self, msg):
                raise RuntimeError("boom")

        sender = FakeSender()
        gw = IMGateway(allowed_users=["ou_alice"], send_text=sender, commands=BoomRouter())

        action = gw.handle(_msg("/help"))

        assert action == "command_failed"
        assert sender.sent and "出错" in sender.sent[0][1]

    def test_non_whitelisted_user_cannot_reach_commands(self):
        """未放行用户发命令 → 仍是引导回执，业务命令不可达。"""
        sender = FakeSender()
        router, service, _ = _router(sender=sender)
        gw = IMGateway(allowed_users=["ou_other"], send_text=sender, commands=router)

        action = gw.handle(_msg("/analyze s1 干活", user_id="ou_new"))

        assert action == "guided"
        assert service.submitted == []
