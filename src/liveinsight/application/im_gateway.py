"""IM 网关公共层（DEV-29 S3 REQ-29-03）：所有聊天渠道共用的收发策略。

职责边界（渠道无关，平台差异留在 adapters/channel/）：
- 白名单（LARK_ALLOWED_USERS）fail-closed：名单为空或发送者不在名单内，
  一律不执行业务，回执带发送者 open_id（飞书用户唯一编号）引导配置；
- 事件去重：进程内 (platform, event_id) 只回复一次（飞书可能重推事件）；
  业务任务级持久去重由 TaskService（channel_tasks (platform,event_id) 唯一索引）负责；
- 回复分发（S3 第③步）：注入命令层（im_commands.CommandRouter）时，
  "/" 开头的命令交由命令路由处理（action=command）；非命令文本原样回复（echo，
  S3 第②步验证能力）；命令层异常不向长连接（WebSocket）抛出，回执错误提示。

日志纪律：只记 event_id 与动作分类，不记消息正文、昵称、凭证。
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Callable, Iterable

LOG = logging.getLogger("liveinsight.im")

PLATFORM_FEISHU = "feishu"

GUIDANCE_TEMPLATE = (
    "已收到你的消息，但你还未获授权使用本机器人。\n"
    "你的 open_id 是：{user_id}\n"
    "请将它填入服务配置 .env 的 LARK_ALLOWED_USERS（多个用逗号分隔），"
    "重启服务后重试。"
)


@dataclass(frozen=True)
class ChannelMessage:
    """渠道中立消息（由渠道适配器从平台事件提取）。

    user_id 必须来自平台事件结构（平台凭证/事件头），不信任消息正文自称身份。
    """

    platform: str
    event_id: str
    chat_id: str
    user_id: str
    text: str
    message_id: str = ""
    chat_type: str = "p2p"


class IMGateway:
    """消息网关：白名单 fail-closed + 事件去重 + 回复分发。

    send_text 由渠道适配器注入（chat_id, text）-> 平台消息编号；
    发送失败不向长连接（WebSocket）回调抛出，返回动作 "send_failed" 由上层记日志。

    commands 可注入命令层（需有 dispatch(msg) -> str | None）：
    dispatch 返回文本 → 作为回复（action=command）；返回 None → 原样回复（echo）。
    """

    def __init__(
        self,
        allowed_users: Iterable[str],
        send_text: Callable[[str, str], str],
        commands=None,
    ) -> None:
        self._allowed = frozenset(u.strip() for u in allowed_users if u.strip())
        self._send = send_text
        self._commands = commands
        self._seen: set[tuple[str, str]] = set()
        self._lock = threading.Lock()

    def handle(self, msg: ChannelMessage) -> str:
        """处理一条渠道消息，返回动作分类：duplicate/guided/command/echoed/command_failed/send_failed。"""
        if not self._claim(msg.platform, msg.event_id):
            LOG.info("重复事件已忽略：event=%s", msg.event_id)
            return "duplicate"

        if not (self._allowed and msg.user_id in self._allowed):
            return self._reply(
                msg, GUIDANCE_TEMPLATE.format(user_id=msg.user_id), "guided"
            )

        if self._commands is not None and msg.text.strip().startswith("/"):
            try:
                reply = self._commands.dispatch(msg)
            except Exception:
                LOG.exception("命令处理失败：event=%s", msg.event_id)
                return self._reply(
                    msg, "命令处理出错，请稍后重试或用 /help 查看命令。", "command_failed"
                )
            return self._reply(msg, reply, "command")

        return self._reply(msg, msg.text, "echoed")

    # ---------------------------------------------------------- 内部

    def _claim(self, platform: str, event_id: str) -> bool:
        """进程内去重：首次见到返回 True；重复事件返回 False。"""
        key = (platform, event_id)
        with self._lock:
            if key in self._seen:
                return False
            self._seen.add(key)
            return True

    def _reply(self, msg: ChannelMessage, text: str, action: str) -> str:
        try:
            self._send(msg.chat_id, text)
        except Exception:
            LOG.exception("回复发送失败：event=%s action=%s", msg.event_id, action)
            return "send_failed"
        LOG.info("消息已回复：event=%s action=%s", msg.event_id, action)
        return action
