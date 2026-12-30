"""KuaishouWSParser 单元测试（DEV-PLAT-02）。

覆盖：
  1. 扁平 JSON 帧 chat / member / gift / unknown
  2. 外层 envelope {"data": {...}, "type": "..."} 结构
  3. 批量数组消息（一个 frame 多条）
  4. 启发式 chat 识别（无 type 字段，靠 content + user 字段名）
  5. 多种字段名（content/text/message + userId/user_id/uid + userName/nickname/nickName）
  6. bytes 输入自动 decode
  7. 空帧 / None / 非法 JSON / 非 dict list → 静默空列表
  8. 快手特有：member_count / onlineCount / online 字段
"""
from __future__ import annotations

import json

import pytest

from liveinsight.adapters.collector.kuaishou_parser import (
    KuaishouWSParser,
    KuaishouChatEvent,
    KuaishouEnterEvent,
    KuaishouRawEvent,
)


def _parse_dict(data: dict) -> list:
    return KuaishouWSParser().parse(json.dumps(data).encode("utf-8"))


def _parse_bytes(data: bytes) -> list:
    return KuaishouWSParser().parse(data)


# ============================================================
# 1. 扁平 JSON 帧
# ============================================================

class TestKuaishou_FlatFrame:
    def test_chat_basic(self):
        events = _parse_dict({
            "type": "chat",
            "userId": "user_001",
            "userName": "快手粉丝",
            "content": "主播好！",
            "timestamp": 1735000000,
        })
        assert len(events) == 1
        ev = events[0]
        assert isinstance(ev, KuaishouChatEvent)
        assert ev.user_id == "user_001"
        assert ev.username == "快手粉丝"
        assert ev.content == "主播好！"
        assert ev.timestamp == 1735000000

    def test_member_enter(self):
        events = _parse_dict({
            "type": "member",
            "userId": "user_002",
            "userName": "新观众",
            "timestamp": 1735000100,
        })
        assert len(events) == 1
        ev = events[0]
        assert isinstance(ev, KuaishouEnterEvent)
        assert ev.username == "新观众"

    def test_gift_raw(self):
        """礼物事件不是 chat/member → RawEvent。"""
        events = _parse_dict({
            "type": "gift",
            "userId": "user_003",
            "userName": "送礼人",
            "giftId": 1,
            "giftCount": 1,
        })
        assert len(events) == 1
        ev = events[0]
        assert isinstance(ev, KuaishouRawEvent)
        assert ev.event_type == "gift"


# ============================================================
# 2. 外层 envelope
# ============================================================

class TestKuaishou_Envelope:
    def test_envelope_chat(self):
        events = _parse_dict({
            "type": "message",
            "data": {
                "type": "chat",
                "userId": "u100",
                "userName": "用户A",
                "content": "包裹的弹幕",
            },
        })
        assert len(events) == 1
        ev = events[0]
        assert isinstance(ev, KuaishouChatEvent)
        assert ev.content == "包裹的弹幕"
        assert ev.username == "用户A"

    def test_envelope_nested_twice(self):
        """双层 envelope（极端情况）。"""
        events = _parse_dict({
            "type": "wrapper",
            "data": {
                "type": "inner_wrapper",
                "data": {
                    "type": "chat",
                    "userId": "u200",
                    "userName": "嵌套用户",
                    "content": "双层包裹弹幕",
                },
            },
        })
        assert len(events) == 1
        assert events[0].content == "双层包裹弹幕"


# ============================================================
# 3. 批量数组消息
# ============================================================

class TestKuaishou_BatchArray:
    def test_array_multiple_chats(self):
        events = _parse_dict([
            {"type": "chat", "userId": "u1", "userName": "A", "content": "弹幕A"},
            {"type": "chat", "userId": "u2", "userName": "B", "content": "弹幕B"},
            {"type": "member", "userId": "u3", "userName": "C"},
        ])
        assert len(events) == 3
        assert isinstance(events[0], KuaishouChatEvent)
        assert events[0].content == "弹幕A"
        assert isinstance(events[1], KuaishouChatEvent)
        assert events[1].content == "弹幕B"
        assert isinstance(events[2], KuaishouEnterEvent)

    def test_array_with_nested_object(self):
        """数组里某个元素是 {"data": {...}, "type": "..."} 形式。"""
        events = _parse_dict([
            {"type": "chat", "userId": "u1", "userName": "A", "content": "A"},
            {
                "type": "message",
                "data": {"type": "chat", "userId": "u2", "userName": "B", "content": "B"},
            },
        ])
        assert len(events) == 2
        assert events[0].content == "A"
        assert events[1].content == "B"


# ============================================================
# 4. 启发式 chat 识别（无明确 type 字段）
# ============================================================

class TestKuaishou_HeuristicChat:
    def test_no_type_but_has_content_and_user(self):
        """无 type 字段，靠 content + userId 判断 chat。"""
        events = _parse_dict({
            "userId": "heuristic_user",
            "nickName": "启发用户",
            "content": "启发式弹幕",
        })
        assert len(events) == 1
        assert isinstance(events[0], KuaishouChatEvent)
        assert events[0].content == "启发式弹幕"
        assert events[0].username == "启发用户"

    def test_no_content_not_chat(self):
        """有 userId 但没有 content → 不是 chat。"""
        events = _parse_dict({
            "userId": "u1",
            "nickName": "name",
            "onlineCount": 99,
        })
        assert len(events) == 1
        assert isinstance(events[0], KuaishouRawEvent)

    def test_no_user_not_chat(self):
        """有 content 但没有任何 user 字段 → 启发式 chat 不命中 → RawEvent。"""
        events = _parse_dict({"content": "孤立文本"})
        assert len(events) == 1
        assert isinstance(events[0], KuaishouRawEvent)
        assert events[0].event_type == "UNKNOWN"


# ============================================================
# 5. 多种字段名兼容
# ============================================================

class TestKuaishou_FieldNames:
    @pytest.mark.parametrize("content_key,text", [
        ("content", "标准content"),
        ("text", "text字段"),
        ("message", "message字段"),
        ("comment", "comment字段"),
        ("danmuContent", "danmuContent字段"),
    ])
    def test_content_field_variants(self, content_key, text):
        events = _parse_dict({
            "type": "chat",
            "userId": "u1",
            "userName": "user",
            content_key: text,
        })
        assert len(events) == 1
        assert events[0].content == text

    @pytest.mark.parametrize("user_key,uid", [
        ("userId", "uid1"),
        ("user_id", "uid2"),
        ("uid", "uid3"),
    ])
    def test_user_id_field_variants(self, user_key, uid):
        events = _parse_dict({
            "type": "chat",
            user_key: uid,
            "userName": "user",
            "content": "c",
        })
        assert events[0].user_id == uid

    @pytest.mark.parametrize("name_key,name", [
        ("userName", "标准userName"),
        ("nickname", "nickname"),
        ("nickName", "nickName驼峰"),
        ("user_name", "user_name下划线"),
    ])
    def test_username_field_variants(self, name_key, name):
        events = _parse_dict({
            "type": "chat",
            "userId": "u",
            name_key: name,
            "content": "c",
        })
        assert events[0].username == name

    def test_member_count_variants(self):
        """memberCount / onlineCount / online 三种。"""
        events = _parse_dict({
            "type": "chat", "userId": "u", "userName": "n",
            "content": "c", "memberCount": 1234,
        })
        assert events[0].member_count == 1234

        events2 = _parse_dict({
            "type": "chat", "userId": "u", "userName": "n",
            "content": "c", "onlineCount": 567,
        })
        assert events2[0].member_count == 567


# ============================================================
# 6. bytes 输入
# ============================================================

class TestKuaishou_BytesInput:
    def test_bytes_utf8(self):
        events = _parse_bytes(json.dumps({
            "type": "chat", "userId": "u", "userName": "n", "content": "bytes弹幕",
        }).encode("utf-8"))
        assert len(events) == 1
        assert events[0].content == "bytes弹幕"

    def test_invalid_utf8_bytes_safe(self):
        events = KuaishouWSParser().parse(b'\xff\xfe\x00\x00bad bytes not json')
        assert events == []

    def test_invalid_json_bytes_safe(self):
        events = _parse_bytes(b'not valid json at all')
        assert events == []


# ============================================================
# 7. 空帧 / None / 异常输入
# ============================================================

class TestKuaishou_EdgeCases:
    def test_none_input(self):
        assert KuaishouWSParser().parse(None) == []

    def test_empty_string(self):
        assert KuaishouWSParser().parse("") == []

    def test_empty_bytes(self):
        assert KuaishouWSParser().parse(b"") == []

    def test_json_null(self):
        events = _parse_bytes(b"null")
        assert events == []

    def test_json_string_not_object_or_list(self):
        events = _parse_bytes(b'"just a string"')
        assert events == []

    def test_chat_without_content_skipped(self):
        """type=chat 但 content 为空 → _parse_chat 返回 None → 变 RawEvent。"""
        events = _parse_dict({
            "type": "chat", "userId": "u", "userName": "n",
            "content": "",
        })
        assert len(events) == 1
        assert isinstance(events[0], KuaishouRawEvent)
        assert events[0].event_type == "chat"

    def test_enter_without_user_skipped(self):
        """type=member 但没有任何 user 字段 → _parse_enter 返回 None → 变 RawEvent。"""
        events = _parse_dict({
            "type": "member",
            "onlineCount": 99,
        })
        assert len(events) == 1
        assert isinstance(events[0], KuaishouRawEvent)
        assert events[0].event_type == "member"

