"""BilibiliWSParser 单元测试（DEV-PLAT-01）。

覆盖：
  1. 包头解析（16B ">IHHII"，不同 opcode/proto）
  2. proto=0 JSON 明文 → DANMU_MSG / DANMU_MSG_MIRROR / WELCOME
  3. proto=2 zlib 压缩 → 解压后正确识别
  4. proto=3 brotli 压缩 → 解压后正确识别（可选，装了 brotli 才跑）
  5. DANMU_MSG data 是扁平 list → 提取 meta/content/user/ts
  6. 嵌套包流（proto=3 解压后是内层包头流）→ 递归 parse
  7. 心跳包构造 make_heartbeat_packet 格式正确
  8. 空帧 / None / 无效帧 / 半包 → 返回空列表，不崩溃
  9. 多条消息一个 frame → 全部解析
  10. 未知 cmd → RawEvent，不是 None
"""
from __future__ import annotations

import json
import struct
import time
import zlib
from typing import Any

import pytest

from liveinsight.adapters.collector.bilibili_parser import (
    HEADER_SIZE,
    OP_NOTIFY,
    OP_HEARTBEAT,
    OP_ENTER,
    OP_ENTER_REPLY,
    PROTO_JSON,
    PROTO_ZLIB,
    PROTO_BROTLI,
    BilibiliWSParser,
    BiliDanmakuEvent,
    BiliEnterEvent,
    BiliRawEvent,
    make_heartbeat_packet,
    make_enter_packet,
)


# -------------------------------------------------- 工具函数：构造测试帧

def _make_bili_packet(
    body: bytes, *, opcode: int, proto: int, seq: int = 1
) -> bytes:
    """构造一个 B站 WS 二进制包（外层或内层都用）。"""
    total_len = HEADER_SIZE + len(body)
    header = struct.pack(">IHHII", total_len, HEADER_SIZE, proto, opcode, seq)
    return header + body


def _make_danmu_msg_json(
    *,
    content: str = "测试弹幕",
    username: str = "测试用户",
    user_id: int = 123456,
    timestamp: int = 1700000000,
    cmd: str = "DANMU_MSG",
) -> bytes:
    """构造一个 DANMU_MSG 的 JSON 字节（payload body）。

    data 是扁平 list：
      [ [row, mode, size, color, t, 0, 0], content, [uid, uname, 0, rank, level, medal, mlvl, honor, is_vip, is_admin], ts ]
    """
    body = {
        "cmd": cmd,
        "data": [
            [0, 1, 25, 16777215, 0, 0, 0],  # meta: row, mode, size, color, ...
            content,                          # content (str)
            [user_id, username, 0, 0, 3, "粉丝牌", 1, 0, 0, 0],  # user info list
            timestamp,
        ],
        "timestamp": timestamp,
    }
    return json.dumps(body).encode("utf-8")


# ============================================================
# 1. 基本结构 / 包头 / 空帧
# ============================================================

class TestBiliParser_Structure:
    def test_empty_returns_empty(self):
        assert BilibiliWSParser().parse(b"") == []

    def test_none_returns_empty(self):
        assert BilibiliWSParser().parse(None) == []

    def test_short_than_header_returns_empty(self):
        assert BilibiliWSParser().parse(b"\x00\x01\x02") == []

    def test_invalid_total_len_returns_empty(self):
        # 包头 total_len 是 0 → 不合法
        header = struct.pack(">IHHII", 0, HEADER_SIZE, PROTO_JSON, OP_NOTIFY, 1)
        assert BilibiliWSParser().parse(header) == []

    def test_total_len_larger_than_frame_returns_empty(self):
        # total_len 声称 100B 但只有 30B
        header = struct.pack(">IHHII", 100, HEADER_SIZE, PROTO_JSON, OP_NOTIFY, 1)
        frame = header + b"short_body"
        assert BilibiliWSParser().parse(frame) == []


# ============================================================
# 2. proto=0 JSON 明文 —— DANMU_MSG
# ============================================================

class TestBiliParser_ProtoJson_Danmu:
    def test_danmu_msg_basic(self):
        body = _make_danmu_msg_json(content="你好！", username="小明", user_id=999, timestamp=1735000000)
        frame = _make_bili_packet(body, opcode=OP_NOTIFY, proto=PROTO_JSON, seq=1)

        events = BilibiliWSParser().parse(frame)
        assert len(events) == 1
        ev = events[0]
        assert isinstance(ev, BiliDanmakuEvent)
        assert ev.content == "你好！"
        assert ev.username == "小明"
        assert ev.user_id == 999
        assert ev.timestamp == 1735000000

    def test_danmu_msg_mirror_same_structure(self):
        """DANMU_MSG_MIRROR 新版镜像弹幕，data 结构同 DANMU_MSG。"""
        body = _make_danmu_msg_json(content="镜像弹幕", cmd="DANMU_MSG_MIRROR")
        frame = _make_bili_packet(body, opcode=OP_NOTIFY, proto=PROTO_JSON)

        events = BilibiliWSParser().parse(frame)
        assert len(events) == 1
        ev = events[0]
        assert isinstance(ev, BiliDanmakuEvent)
        assert ev.content == "镜像弹幕"

    def test_danmu_msg_fields_extracted(self):
        """meta list 和 user list 各字段都能正确提取。"""
        body = json.dumps({
            "cmd": "DANMU_MSG",
            "data": [
                [0, 3, 36, 16711680, 0, 0, 0],   # meta: row, mode=3(top), size=36, color=red
                "顶部弹幕测试",
                [12345, "V5用户", 0, 100, 5, "总督", 6, 1, 1, 1],  # user: is_vip=1, is_admin=1, honor=1(总督)
                1735000000,
            ],
        }).encode("utf-8")
        frame = _make_bili_packet(body, opcode=OP_NOTIFY, proto=PROTO_JSON)

        events = BilibiliWSParser().parse(frame)
        ev = events[0]
        assert ev.mode == 3          # 顶部弹幕
        assert ev.font_size == 36
        assert ev.color == 0xFF0000  # 红色
        assert ev.is_vip is True
        assert ev.is_admin is True
        assert ev.honor_level == 1   # 总督
        assert ev.medal_name == "总督"
        assert ev.medal_level == 6


# ============================================================
# 3. proto=2 zlib 压缩
# ============================================================

class TestBiliParser_ProtoZlib:
    def test_zlib_compressed_danmu(self):
        body = _make_danmu_msg_json(content="zlib压缩的弹幕", username="压缩用户")
        compressed = zlib.compress(body)
        frame = _make_bili_packet(compressed, opcode=OP_NOTIFY, proto=PROTO_ZLIB)

        events = BilibiliWSParser().parse(frame)
        assert len(events) == 1
        ev = events[0]
        assert isinstance(ev, BiliDanmakuEvent)
        assert ev.content == "zlib压缩的弹幕"
        assert ev.username == "压缩用户"


# ============================================================
# 4. proto=3 brotli 压缩（可选）
# ============================================================

@pytest.mark.skipif(
    pytest.importorskip("brotli", reason="brotli 未安装，跳过 proto=3 测试") is None,
    condition=False,
    reason="brotli 未安装",
)
class TestBiliParser_ProtoBrotli:
    def test_brotli_compressed_danmu(self):
        import brotli

        body = _make_danmu_msg_json(content="brotli压缩的弹幕", username="B站粉丝")
        compressed = brotli.compress(body)
        frame = _make_bili_packet(compressed, opcode=OP_NOTIFY, proto=PROTO_BROTLI)

        events = BilibiliWSParser().parse(frame)
        assert len(events) == 1
        assert isinstance(events[0], BiliDanmakuEvent)
        assert events[0].content == "brotli压缩的弹幕"


# ============================================================
# 5. WELCOME 进房 + RawEvent
# ============================================================

class TestBiliParser_OtherCmds:
    def test_welcome_enter_event(self):
        body = json.dumps({
            "cmd": "WELCOME",
            "data": {"uid": 54321, "uname": "进房用户", "guard_level": 0},
        }).encode("utf-8")
        frame = _make_bili_packet(body, opcode=OP_NOTIFY, proto=PROTO_JSON)

        events = BilibiliWSParser().parse(frame)
        assert len(events) == 1
        ev = events[0]
        assert isinstance(ev, BiliEnterEvent)
        assert ev.user_id == 54321
        assert ev.username == "进房用户"

    def test_unknown_cmd_becomes_raw_event(self):
        body = json.dumps({
            "cmd": "INTERACT_WORD_V2",
            "data": {"some": "data"},
        }).encode("utf-8")
        frame = _make_bili_packet(body, opcode=OP_NOTIFY, proto=PROTO_JSON)

        events = BilibiliWSParser().parse(frame)
        assert len(events) == 1
        assert isinstance(events[0], BiliRawEvent)
        assert events[0].cmd == "INTERACT_WORD_V2"


# ============================================================
# 6. 多条消息 / 嵌套包流
# ============================================================

class TestBiliParser_MultiMessage:
    def test_multiple_danmu_one_frame(self):
        """内层 payload 是 JSON 数组，含多条 DANMU_MSG。"""
        msgs = [
            {"cmd": "DANMU_MSG", "data": [["", 1, 25, 16777215, 0, 0, 0], "弹幕A", [111, "用户A", 0, 0, 3, "", 0, 0, 0, 0], 1]},
            {"cmd": "DANMU_MSG", "data": [["", 1, 25, 16777215, 0, 0, 0], "弹幕B", [222, "用户B", 0, 0, 3, "", 0, 0, 0, 0], 2]},
        ]
        body = json.dumps(msgs).encode("utf-8")
        frame = _make_bili_packet(body, opcode=OP_NOTIFY, proto=PROTO_JSON)

        events = BilibiliWSParser().parse(frame)
        assert len(events) == 2
        assert events[0].content == "弹幕A"
        assert events[0].user_id == 111
        assert events[1].content == "弹幕B"
        assert events[1].user_id == 222

    def test_nested_inner_packets_recursive_parse(self):
        """外层 proto=3 brotli 解压后不是 JSON 数组，而是内层包头流。

        场景：外层一个 OP_NOTIFY，proto=3 解压得到 2 个内层包（OP_NOTIFY，proto=0，JSON）。
        这是 B站 WS 的常见真实结构。
        """
        # 构造两个内层包
        inner1_body = _make_danmu_msg_json(content="内层弹幕1", user_id=1)
        inner2_body = _make_danmu_msg_json(content="内层弹幕2", user_id=2)
        inner1 = _make_bili_packet(inner1_body, opcode=OP_NOTIFY, proto=PROTO_JSON, seq=1)
        inner2 = _make_bili_packet(inner2_body, opcode=OP_NOTIFY, proto=PROTO_JSON, seq=2)
        inner_stream = inner1 + inner2

        # 外层是 brotli 压缩的 inner_stream（模拟 proto=3）
        import brotli
        compressed = brotli.compress(inner_stream)
        outer = _make_bili_packet(compressed, opcode=OP_NOTIFY, proto=PROTO_BROTLI)

        events = BilibiliWSParser().parse(outer)
        assert len(events) == 2
        assert events[0].content == "内层弹幕1"
        assert events[1].content == "内层弹幕2"


# ============================================================
# 7. 心跳包 / 进房请求 构造
# ============================================================

class TestBiliParser_PacketHelpers:
    def test_make_heartbeat_packet_format(self):
        pkt = make_heartbeat_packet()
        # 包头 16B + payload "[object Object]"
        assert len(pkt) == HEADER_SIZE + len(b"[object Object]")
        total_len, header_len, proto, opcode, seq = struct.unpack_from(">IHHII", pkt, 0)
        assert total_len == HEADER_SIZE + len(b"[object Object]")
        assert header_len == HEADER_SIZE
        assert proto == PROTO_JSON
        assert opcode == OP_HEARTBEAT    # 2
        assert seq == 2
        assert pkt[HEADER_SIZE:] == b"[object Object]"

    def test_make_enter_packet_format(self):
        pkt = make_enter_packet(room_id=12345, uid=67890)
        total_len, header_len, proto, opcode, seq = struct.unpack_from(">IHHII", pkt, 0)
        assert header_len == HEADER_SIZE
        assert proto == PROTO_JSON
        assert opcode == OP_ENTER  # 7
        # payload 是 JSON，含 roomid 和 uid
        payload = pkt[HEADER_SIZE:]
        data = json.loads(payload.decode("utf-8"))
        assert data["roomid"] == 12345
        assert data["uid"] == 67890
        assert data["platform"] == "web"


# ============================================================
# 8. 未知 opcode / proto / 边界防御
# ============================================================

class TestBiliParser_Defense:
    def test_opcode_7_8_ignored(self):
        """opcode 7/8 是进房请求/回复，不应该解析成弹幕。"""
        body = b'{"test": 1}'
        for opcode in (OP_ENTER, OP_ENTER_REPLY, OP_HEARTBEAT):
            frame = _make_bili_packet(body, opcode=opcode, proto=PROTO_JSON)
            events = BilibiliWSParser().parse(frame)
            assert events == [], f"opcode={opcode} 应该返回空列表"

    def test_proto_1_treated_as_json(self):
        """proto 版本 1 也应该是 JSON 明文。"""
        body = _make_danmu_msg_json(content="proto1弹幕")
        frame = _make_bili_packet(body, opcode=OP_NOTIFY, proto=1)
        events = BilibiliWSParser().parse(frame)
        assert len(events) == 1
        assert events[0].content == "proto1弹幕"

    def test_corrupted_proto_no_crash(self):
        """proto=2 但 body 不是有效 zlib 数据 → 不崩溃，返回空。"""
        frame = _make_bili_packet(b"not_valid_zlib_data", opcode=OP_NOTIFY, proto=PROTO_ZLIB)
        events = BilibiliWSParser().parse(frame)
        assert events == []
