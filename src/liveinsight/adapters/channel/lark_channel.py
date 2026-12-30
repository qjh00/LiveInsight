"""飞书渠道适配器（DEV-29 S3 REQ-29-03）。

职责边界（只做平台相关的事，白名单策略/去重/业务分发在 application/im_gateway.py）：
- 读取应用凭证（只从 Settings / 环境变量 / 工作区 .env，不写入源码与日志）；
- 长连接（WebSocket，飞书服务器主动推送消息的持久连接）事件接入；
- 飞书消息结构 → 中立 ChannelMessage（发送者身份取自事件结构，不信任正文）；
- 发送纯文本回复到原会话。

蓝本：旧项目 im_feishu.py（KEEP 思路：lark-oapi 长连接、私聊、纯文本回复），
按新分层 REFACTOR（去重与白名单移入 im_gateway 公共层）。
"""
from __future__ import annotations

import json
import logging
import threading

import lark_oapi as lark
from lark_oapi.api.im.v1 import CreateMessageRequest, CreateMessageRequestBody

from liveinsight.application.im_gateway import PLATFORM_FEISHU, ChannelMessage, IMGateway

LOG = logging.getLogger("liveinsight.im")

DEFAULT_DOMAIN = "https://open.feishu.cn"


class LarkConfigError(Exception):
    """缺少或无法识别的飞书凭证配置（fail-closed，不猜测）。"""


class LarkSendError(Exception):
    """飞书发送消息失败（含平台错误码，不含凭证）。"""


class LarkChannel:
    """飞书长连接与消息格式适配器；不接触业务库、任务服务或模型。"""

    def __init__(
        self,
        app_id: str,
        app_secret: str,
        domain: str = "",
        client=None,
        ws_factory=None,
    ) -> None:
        self.app_id = app_id
        self._app_secret = app_secret
        self.domain = domain or DEFAULT_DOMAIN
        self._client = client
        self._ws_factory = ws_factory or (lambda **kwargs: lark.ws.Client(**kwargs))
        self._send_lock = threading.Lock()  # 发送串行化：长连接线程与后台回发线程并发安全

    def __repr__(self) -> str:  # 凭证不进 repr（防日志/报错泄露）
        return f"LarkChannel(app_id={self.app_id!r}, domain={self.domain!r})"

    @classmethod
    def from_settings(cls, settings) -> "LarkChannel":
        """从 Settings 构造；凭证缺失 fail-closed 拒绝。"""
        app_id = (getattr(settings, "lark_app_id", "") or "").strip()
        secret = getattr(settings, "lark_app_secret", None)
        secret_value = (secret.get_secret_value() if secret is not None else "").strip()
        if not app_id or not secret_value:
            raise LarkConfigError(
                "缺少飞书应用凭证：请在 .env 设置 LARK_APP_ID 与 LARK_APP_SECRET"
            )
        domain = (getattr(settings, "lark_domain", "") or "").strip()
        return cls(app_id=app_id, app_secret=secret_value, domain=domain)

    # ------------------------------------------------------------ 事件解析

    def normalize(self, data) -> tuple[ChannelMessage | None, str]:
        """把飞书事件转为中立消息；不满足条件时返回 (None, 原因)。"""
        header = getattr(data, "header", None)
        event = getattr(data, "event", None)
        message = getattr(event, "message", None) if event is not None else None
        sender = getattr(event, "sender", None) if event is not None else None
        if message is None:
            return None, "malformed"

        chat_type = getattr(message, "chat_type", "") or ""
        if chat_type != "p2p":
            return None, "not_p2p"

        # 发送者身份只从事件结构取（平台认证），不信任消息正文自称身份
        sender_id = getattr(sender, "sender_id", None) if sender is not None else None
        open_id = (getattr(sender_id, "open_id", "") if sender_id is not None else "") or ""
        if not open_id:
            return None, "no_sender"

        message_type = getattr(message, "message_type", "") or ""
        if message_type != "text":
            return None, "unsupported_type"

        text = _text_of(getattr(message, "content", ""))
        if not text.strip():
            return None, "empty_text"

        message_id = getattr(message, "message_id", "") or ""
        event_id = (getattr(header, "event_id", "") if header is not None else "") or message_id
        return (
            ChannelMessage(
                platform=PLATFORM_FEISHU,
                event_id=event_id,
                chat_id=getattr(message, "chat_id", "") or "",
                user_id=open_id,
                text=text,
                message_id=message_id,
                chat_type=chat_type,
            ),
            "ok",
        )

    # ------------------------------------------------------------ 发送

    def send_text(self, chat_id: str, text: str) -> str:
        """向原会话发送纯文本，返回飞书消息编号。"""
        if not chat_id:
            raise LarkSendError("缺少 chat_id，无法回复")
        request = (
            CreateMessageRequest.builder()
            .receive_id_type("chat_id")
            .request_body(
                CreateMessageRequestBody.builder()
                .receive_id(chat_id)
                .msg_type("text")
                .content(json.dumps({"text": text}, ensure_ascii=False))
                .uuid(_uuid())
                .build()
            )
            .build()
        )
        with self._send_lock:
            response = self._rest().im.v1.message.create(request)
        if not response.success():
            raise LarkSendError(f"发送失败：code={response.code} msg={response.msg}")
        data = getattr(response, "data", None)
        return getattr(data, "message_id", "") or ""

    def _rest(self):
        if self._client is None:
            self._client = (
                lark.Client.builder()
                .app_id(self.app_id)
                .app_secret(self._app_secret)
                .domain(self.domain)
                .build()
            )
        return self._client

    # ------------------------------------------------------------ 长连接

    def build_ws_client(self, on_event):
        """构造长连接客户端；on_event 收到 P2ImMessageReceiveV1 事件对象。"""
        handler = (
            lark.EventDispatcherHandler.builder("", "")
            .register_p2_im_message_receive_v1(on_event)
            .build()
        )
        return self._ws_factory(
            app_id=self.app_id,
            app_secret=self._app_secret,
            event_handler=handler,
            domain=self.domain,
            log_level=lark.LogLevel.INFO,
        )


def build_event_handler(channel: LarkChannel, gateway: IMGateway):
    """飞书事件 → 网关分发的回调；任何异常不得杀死长连接（WebSocket）。"""

    def on_event(data) -> None:
        try:
            msg, reason = channel.normalize(data)
        except Exception:
            LOG.exception("飞书事件解析失败")
            return
        if msg is None:
            LOG.info("忽略飞书事件：%s", reason)
            return
        try:
            gateway.handle(msg)
        except Exception:
            LOG.exception("网关处理失败：event=%s", msg.event_id)

    return on_event


def _text_of(content) -> str:
    """飞书文本消息的 content 是 JSON 字符串：{"text": "..."}。"""
    try:
        payload = json.loads(content or "{}")
    except (TypeError, ValueError):
        return ""
    if not isinstance(payload, dict):
        return ""
    text = payload.get("text")
    return text if isinstance(text, str) else ""


def _uuid() -> str:
    import uuid

    return uuid.uuid4().hex
