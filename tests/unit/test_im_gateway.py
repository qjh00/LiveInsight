"""IM 网关公共层单元测试（DEV-29 S3 REQ-29-03，先红后绿）。

覆盖：白名单 fail-closed（默认拒绝）+ open_id（飞书用户唯一编号）引导回执、
允许用户原样回复（echo）、同事件重复投递只回复一次、发送失败不向长连接抛出。
"""
from __future__ import annotations

from liveinsight.application.im_gateway import ChannelMessage, IMGateway


def _msg(
    user_id: str = "ou_alice",
    event_id: str = "evt_1",
    text: str = "hello",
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


class FakeSender:
    """记录发送调用的假发送器（可注入失败）。"""

    def __init__(self, fail: bool = False) -> None:
        self.sent: list[tuple[str, str]] = []
        self.fail = fail

    def __call__(self, chat_id: str, text: str) -> str:
        if self.fail:
            raise RuntimeError("send failed")
        self.sent.append((chat_id, text))
        return "om_reply"


class TestWhitelistFailClosed:
    def test_guidance_when_whitelist_empty(self):
        """白名单为空 → 不执行业务，回执带发送者 open_id 并引导填 LARK_ALLOWED_USERS。"""
        sender = FakeSender()
        gw = IMGateway(allowed_users=[], send_text=sender)

        action = gw.handle(_msg(user_id="ou_new"))

        assert action == "guided"
        assert len(sender.sent) == 1
        chat_id, text = sender.sent[0]
        assert chat_id == "oc_1"
        assert "ou_new" in text, "引导回执必须带发送者 open_id"
        assert "LARK_ALLOWED_USERS" in text, "引导回执必须指明白名单配置项"

    def test_guidance_when_user_not_in_whitelist(self):
        """名单非空但发送者不在名单内 → 同样 fail-closed 引导。"""
        sender = FakeSender()
        gw = IMGateway(allowed_users=["ou_other"], send_text=sender)

        action = gw.handle(_msg(user_id="ou_new"))

        assert action == "guided"
        assert len(sender.sent) == 1
        assert "ou_new" in sender.sent[0][1]

    def test_not_allowed_user_never_echoed(self):
        """未放行用户的消息绝不会被原样回显（业务不可达）。"""
        sender = FakeSender()
        gw = IMGateway(allowed_users=["ou_other"], send_text=sender)

        action = gw.handle(_msg(user_id="ou_new", text="secret"))

        assert action != "echoed"
        assert all("secret" not in text for _, text in sender.sent)


class TestEcho:
    def test_echo_when_allowed(self):
        """白名单内用户发纯文本 → 原样回复（S3 第②步验证能力）。"""
        sender = FakeSender()
        gw = IMGateway(allowed_users=["ou_alice"], send_text=sender)

        action = gw.handle(_msg(user_id="ou_alice", text="你好"))

        assert action == "echoed"
        assert sender.sent == [("oc_1", "你好")]


class TestEventDedup:
    def test_duplicate_event_reply_once(self):
        """同 (platform, event_id) 重复投递 → 只回复一次（飞书可能重推事件）。"""
        sender = FakeSender()
        gw = IMGateway(allowed_users=["ou_alice"], send_text=sender)

        gw.handle(_msg(event_id="evt_9"))
        action = gw.handle(_msg(event_id="evt_9"))

        assert action == "duplicate"
        assert len(sender.sent) == 1

    def test_same_event_id_different_platform_not_deduped(self):
        """去重键含 platform：不同渠道的同名事件互不影响。"""
        sender = FakeSender()
        gw = IMGateway(allowed_users=["ou_alice"], send_text=sender)

        gw.handle(_msg(event_id="evt_9", platform="feishu"))
        gw.handle(_msg(event_id="evt_9", platform="terminal"))

        assert len(sender.sent) == 2


class TestSendFailure:
    def test_send_failure_returns_failed_action(self):
        """发送失败不得向长连接线程抛出（连接必须存活），返回 send_failed。"""
        sender = FakeSender(fail=True)
        gw = IMGateway(allowed_users=["ou_alice"], send_text=sender)

        action = gw.handle(_msg())

        assert action == "send_failed"
