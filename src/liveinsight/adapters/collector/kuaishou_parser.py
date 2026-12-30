"""快手 WebSocket 弹幕协议解析器（FR-COL-002）。

快手直播间弹幕 WS：
  格式：JSON（不是 protobuf），每条消息一个 WS frame
  消息示例：
    {"type":"chat","userId":123456,"userName":"用户名","content":"弹幕内容","timestamp":1734000000}
    {"type":"member","userId":123456,"userName":"用户名","timestamp":1734000000}
    {"type":"gift","userId":123456,"userName":"用户名","giftId":1,"giftCount":1,"timestamp":...}

快手的 WS 协议相对简单（JSON 帧），没有 B 站那种包头结构。

线程安全：无全局状态。
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any


# ---------------------------------------------------------------- 数据类

@dataclass
class KuaishouChatEvent:
    """快手弹幕事件。"""
    user_id: str
    username: str
    content: str
    timestamp: int = 0
    member_count: int = 0
    color: str = "#FFFFFF"
    medal_name: str = ""


@dataclass
class KuaishouEnterEvent:
    """快手进房事件。"""
    user_id: str
    username: str
    timestamp: int = 0


@dataclass
class KuaishouRawEvent:
    """未解析的原始事件。"""
    event_type: str
    data: dict[str, Any]


# ---------------------------------------------------------------- 主解析器

class KuaishouWSParser:
    """快手 WS JSON 帧解析器。

    快手有两种消息格式（旧/新版 WS）：
      旧版：扁平 JSON 帧，直接包含 type/userId/userName/content 等字段
      新版：外层可能有 envelope（{"data": {...}, "type": "message"}），需要先拆 envelope
    """

    # 常见消息类型
    CHAT_TYPES = {"chat", "comment", "danmu", "barrage", "webcastChatMessage"}
    ENTER_TYPES = {"member", "welcome", "enter", "userEnter", "webcastMemberMessage"}

    def parse(self, raw: bytes | str | None) -> list[KuaishouChatEvent | KuaishouEnterEvent | KuaishouRawEvent]:
        if raw is None:
            return []
        if isinstance(raw, bytes):
            try:
                raw_text = raw.decode("utf-8", errors="ignore")
            except Exception:
                return []
        else:
            raw_text = raw

        try:
            data = json.loads(raw_text)
        except json.JSONDecodeError:
            return []

        return self._parse_object(data)

    def _parse_object(self, data: Any) -> list:
        events: list = []
        # 快手可能发数组（批量消息）
        if isinstance(data, list):
            for item in data:
                events.extend(self._parse_object(item))
            return events

        if not isinstance(data, dict):
            return events

        # 拆 envelope（新版可能有）
        inner_data = data.get("data", data)
        if isinstance(inner_data, dict) and inner_data is not data:
            return self._parse_object(inner_data)

        # 找消息类型
        msg_type = (
            str(data.get("type", "") or data.get("cmd", "") or data.get("msgType", ""))
        ).lower()

        # 弹幕
        if msg_type in self.CHAT_TYPES or self._looks_like_chat(data):
            ev = self._parse_chat(data)
            if ev is not None:
                events.append(ev)
                return events

        # 进房
        if msg_type in self.ENTER_TYPES:
            ev = self._parse_enter(data)
            if ev is not None:
                events.append(ev)
                return events

        # 其他类型：原样返回
        if msg_type or data:
            events.append(KuaishouRawEvent(event_type=msg_type or "UNKNOWN", data=data))

        return events

    # ------------------------------------------------------------ 启发式

    def _looks_like_chat(self, data: dict) -> bool:
        """如果没有明确 type 字段，启发式判断是否像弹幕。
        特征：同时有 content（文本）和 user_id（用户标识）字段。"""
        has_content = any(
            k in data for k in ("content", "text", "message", "comment", "danmuContent")
        )
        has_user = any(
            k in data for k in ("userId", "user_id", "uid", "userName", "nickname", "nickName")
        )
        return has_content and has_user

    # ------------------------------------------------------------ 具体解析

    def _parse_chat(self, data: dict) -> KuaishouChatEvent | None:
        content = str(
            data.get("content")
            or data.get("text")
            or data.get("message")
            or data.get("comment")
            or data.get("danmuContent")
            or ""
        )
        if not content:
            return None

        # user_id：可能是 int 或 str
        raw_uid = data.get("userId") or data.get("user_id") or data.get("uid") or ""
        user_id = str(raw_uid) if raw_uid != "" else ""

        username = str(
            data.get("userName")
            or data.get("nickname")
            or data.get("nickName")
            or data.get("user_name")
            or ""
        )

        ts = int(data.get("timestamp") or data.get("time") or data.get("ts") or time.time())

        member_count = int(data.get("memberCount") or data.get("onlineCount") or data.get("online") or 0)

        return KuaishouChatEvent(
            user_id=user_id,
            username=username,
            content=content,
            timestamp=ts,
            member_count=member_count,
        )

    def _parse_enter(self, data: dict) -> KuaishouEnterEvent | None:
        raw_uid = data.get("userId") or data.get("user_id") or data.get("uid") or ""
        user_id = str(raw_uid) if raw_uid != "" else ""
        username = str(
            data.get("userName")
            or data.get("nickname")
            or data.get("nickName")
            or ""
        )
        ts = int(data.get("timestamp") or time.time())
        if not username and not user_id:
            return None
        return KuaishouEnterEvent(
            user_id=user_id,
            username=username,
            timestamp=ts,
        )
