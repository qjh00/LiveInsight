"""飞书渠道适配器单元测试（DEV-29 S3 REQ-29-03，先红后绿）。

用假事件对象 / 假客户端单测，不连接真实飞书：
- normalize（飞书事件 → 中立消息）：仅私聊文本、发送者身份取自事件结构（不信任正文）；
- send_text：飞书文本消息 content 为 {"text": ...} JSON；
- build_event_handler：事件 → 网关分发，异常不杀长连接；
- from_settings：凭证缺失 fail-closed。
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from liveinsight.adapters.channel.lark_channel import LarkChannel, build_event_handler
from liveinsight.application.im_gateway import ChannelMessage


def _event_data(
    chat_type: str = "p2p",
    message_type: str = "text",
    text: str = "hello",
    open_id: str = "ou_alice",
    event_id: str = "evt_1",
    content: str | None = None,
):
    if content is None:
        content = json.dumps({"text": text}, ensure_ascii=False)
    return SimpleNamespace(
        header=SimpleNamespace(event_id=event_id),
        event=SimpleNamespace(
            message=SimpleNamespace(
                chat_type=chat_type,
                message_type=message_type,
                content=content,
                chat_id="oc_1",
                message_id="om_1",
                create_time="1710000000",
            ),
            sender=SimpleNamespace(sender_id=SimpleNamespace(open_id=open_id)),
        ),
    )


class FakeRestResponse:
    def __init__(self, ok: bool = True) -> None:
        self._ok = ok
        self.code = 0 if ok else 230001
        self.msg = "ok" if ok else "send failed"
        self.data = SimpleNamespace(message_id="om_reply")

    def success(self) -> bool:
        return self._ok


class FakeRestClient:
    def __init__(self, ok: bool = True) -> None:
        self.requests: list = []
        self._ok = ok
        self.im = SimpleNamespace(
            v1=SimpleNamespace(message=SimpleNamespace(create=self._create))
        )

    def _create(self, request):
        self.requests.append(request)
        return FakeRestResponse(self._ok)


class TestNormalize:
    def test_p2p_text_message(self):
        ch = LarkChannel(app_id="cli_x", app_secret="secret")

        msg, reason = ch.normalize(_event_data())

        assert reason == "ok"
        assert msg == ChannelMessage(
            platform="feishu",
            event_id="evt_1",
            chat_id="oc_1",
            user_id="ou_alice",
            text="hello",
            message_id="om_1",
            chat_type="p2p",
        )

    def test_rejects_group_chat(self):
        ch = LarkChannel(app_id="cli_x", app_secret="secret")

        msg, reason = ch.normalize(_event_data(chat_type="group"))

        assert msg is None
        assert reason == "not_p2p"

    def test_rejects_missing_sender(self):
        """发送者身份必须来自事件结构；缺失 → 拒绝（不信任正文自称身份）。"""
        ch = LarkChannel(app_id="cli_x", app_secret="secret")

        msg, reason = ch.normalize(_event_data(open_id=""))

        assert msg is None
        assert reason == "no_sender"

    def test_rejects_non_text(self):
        ch = LarkChannel(app_id="cli_x", app_secret="secret")

        msg, reason = ch.normalize(_event_data(message_type="image"))

        assert msg is None
        assert reason == "unsupported_type"

    def test_event_id_falls_back_to_message_id(self):
        """header 缺失 event_id 时以 message_id 兜底，保证去重键非空。"""
        data = _event_data()
        data.header = None

        msg, reason = LarkChannel(app_id="cli_x", app_secret="secret").normalize(data)

        assert reason == "ok"
        assert msg.event_id == "om_1"


class TestSendText:
    def test_sends_text_json_content(self):
        fake = FakeRestClient()
        ch = LarkChannel(app_id="cli_x", app_secret="secret", client=fake)

        mid = ch.send_text("oc_1", "你好")

        assert mid == "om_reply"
        req = fake.requests[0]
        assert req.receive_id_type == "chat_id"
        body = req.request_body
        assert body.receive_id == "oc_1"
        assert body.msg_type == "text"
        assert json.loads(body.content) == {"text": "你好"}

    def test_send_failure_raises_with_platform_code(self):
        fake = FakeRestClient(ok=False)
        ch = LarkChannel(app_id="cli_x", app_secret="secret", client=fake)

        with pytest.raises(Exception) as exc_info:
            ch.send_text("oc_1", "hi")

        assert "230001" in str(exc_info.value), "错误里应含平台错误码便于排障"


class TestBuildEventHandler:
    def test_handler_routes_p2p_to_gateway(self):
        fake = FakeRestClient()
        ch = LarkChannel(app_id="cli_x", app_secret="secret", client=fake)

        seen: list[ChannelMessage] = []

        class _GW:
            def handle(self, msg):
                seen.append(msg)
                return "echoed"

        handler = build_event_handler(ch, _GW())
        handler(_event_data(text="你好"))

        assert [m.text for m in seen] == ["你好"]

    def test_handler_ignores_non_p2p(self):
        fake = FakeRestClient()
        ch = LarkChannel(app_id="cli_x", app_secret="secret", client=fake)

        class _GW:
            def handle(self, msg):
                raise AssertionError("群聊事件不应到达网关")

        handler = build_event_handler(ch, _GW())
        handler(_event_data(chat_type="group"))  # 不抛异常即通过

    def test_handler_survives_gateway_exception(self):
        """网关抛异常不得杀死长连接回调。"""
        fake = FakeRestClient()
        ch = LarkChannel(app_id="cli_x", app_secret="secret", client=fake)

        class _GW:
            def handle(self, msg):
                raise RuntimeError("boom")

        handler = build_event_handler(ch, _GW())
        handler(_event_data())  # 不抛异常即通过


class TestFromSettings:
    def test_missing_credentials_fail_closed(self):
        from liveinsight.adapters.channel.lark_channel import LarkConfigError

        s = SimpleNamespace(
            lark_app_id="", lark_app_secret=None, lark_domain=""
        )
        with pytest.raises(LarkConfigError):
            LarkChannel.from_settings(s)

    def test_reads_credentials_and_masks_secret(self):
        s = SimpleNamespace(
            lark_app_id="cli_x",
            lark_app_secret=SimpleNamespace(get_secret_value=lambda: "secret"),
            lark_domain="",
        )
        ch = LarkChannel.from_settings(s)

        assert ch.app_id == "cli_x"
        assert "secret" not in repr(ch), "凭证不得出现在 repr（防日志泄露）"


class TestSettingsLarkFields:
    def test_allowed_users_split_from_comma(self):
        """LARK_ALLOWED_USERS 逗号分隔原文入参 + lark_allowed_user_ids() 解析；密钥 SecretStr（repr 掩码）。

        不能把字段声明成 list[str]：pydantic-settings 对复杂类型环境变量先做 JSON 解码，
        逗号分隔写法会直接 SettingsError 让应用启动失败（实测验证）。
        """
        from liveinsight.config import Settings

        s = Settings(
            _env_file=None,
            lark_app_id="cli_x",
            lark_app_secret="topsecret",
            lark_allowed_users="ou_a, ou_b",
        )

        assert s.lark_allowed_user_ids() == frozenset({"ou_a", "ou_b"})
        assert "topsecret" not in repr(s)
