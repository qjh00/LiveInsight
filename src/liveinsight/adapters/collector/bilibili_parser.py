"""Bilibili/B站 WebSocket 弹幕协议解析器（FR-COL-002，v2 修复版）。

B 站直播弹幕 WS 协议（社区逆向）：
  WebSocket 二进制帧，多包拼接在一个 frame 里。

包头 16 字节（struct ">IHHII"）：
  ┌──────────┬──────────┬──────────┬──────────┬──────────┐
  │ 包总长(4)│ 头长(2) │ 版本(2) │ 操作码(4)│ 序号(4) │
  │ uint32 BE│ uint16 BE│ uint16 BE│ uint32 BE│ uint32 BE│
  └──────────┴──────────┴──────────┴──────────┴──────────┘
  payload（长度 = 包总长 - 头长）：
    - 版本 0 或 1：JSON 字符串数组
    - 版本 2：zlib 压缩后的 JSON 字符串数组
    - 版本 3：brotli 压缩后的 JSON 字符串数组

操作码（opcode uint32）：
  2 = 心跳回复（服务端→客户端，payload 为 "[object Object]" 或 popularity）
  3 = 心跳 ACK（有些房间）
  5 = 通知（主要消息类型：弹幕/礼物/进房等，payload 是 JSON 数组）
  7 = 进房请求（客户端→服务端）
  8 = 进房回复（服务端→客户端，payload {"code":0} 等）

payload 是 JSON 数组，每个元素有 cmd 字段：
  DANMU_MSG            —— 弹幕（最关键）
  WELCOME / WELCOME_GUARD —— 进房
  SEND_GIFT            —— 礼物
  LIVE / PREPARING     —— 直播状态
  LOG_IN_NOTICE        —— 登录提示

线程安全：本模块无全局状态。

v2 修复（联调实测）：
  - 头格式 ">IHHII"（不是 ">IHBBII"！opcode 是 4B uint32 不是 1B uint8）
  - proto 版本 0/1 都可能是 JSON 明文
  - DANMU_MSG data 是扁平 list（弹幕元信息 + content + user_info + ...）
"""
from __future__ import annotations

import json
import struct
import zlib
from dataclasses import dataclass, field
from typing import Any


# ---------------------------------------------------------------- 常量

HEADER_SIZE = 16  # 4+2+2+4+4 = 16 字节

OP_HEARTBEAT = 2
OP_NOTIFY = 5
OP_ENTER = 7
OP_ENTER_REPLY = 8

# proto 版本（不是 header 的 opcode！）
PROTO_JSON = 0           # 或 1：JSON 明文
PROTO_ZLIB = 2           # zlib 压缩
PROTO_BROTLI = 3         # brotli 压缩


# ---------------------------------------------------------------- 数据类

@dataclass
class BiliDanmakuEvent:
    """解析后的弹幕事件（DANMU_MSG）。"""
    user_id: int
    username: str
    content: str
    timestamp: int
    row_size: int = 0
    mode: int = 0        # 1 滚动 2 底部 3 顶部
    font_size: int = 0
    color: int = 0xFFFFFF
    medal_name: str = ""
    medal_level: int = 0
    honor_level: int = 0  # 总督/提督/舰长
    is_admin: bool = False
    is_vip: bool = False
    raw: dict = field(default_factory=dict)


@dataclass
class BiliEnterEvent:
    """进房事件。"""
    user_id: int
    username: str
    timestamp: int
    guard_level: int = 0


@dataclass
class BiliRawEvent:
    """未解析的原始通知事件。"""
    cmd: str
    data: dict
    ts: int


# ---------------------------------------------------------------- 主解析器

class BilibiliWSParser:
    """B 站 WS 协议解析器。

    B 站 WS 是"嵌套包"结构：
      外层：WebSocket frame（可能只有一个外层包）
        → 外层包头 (16B) + payload
        → payload 可能是 proto=3 brotli 压缩
          → 解压后是 **内层包流**（每个内层包有自己的 16B 包头 + JSON payload）
    所以 _parse_one 在 proto != JSON 解压后，需要**递归再跑一遍 parse**！
    """

    def parse(self, raw: bytes) -> list:
        """解析任意层级的包流（外层 / 解压后的内层）。"""
        if not raw or len(raw) < HEADER_SIZE:
            return []

        events: list = []
        offset = 0
        while offset + HEADER_SIZE <= len(raw):
            total_len, header_len, proto, opcode, seq = struct.unpack_from(
                ">IHHII", raw, offset
            )
            # 防御
            if total_len < HEADER_SIZE or total_len > 5_000_000:
                break
            if offset + total_len > len(raw):
                break

            payload = raw[offset + header_len: offset + total_len]
            events.extend(self._parse_one(payload, proto, opcode))
            offset += total_len

        return events

    def _parse_one(self, payload: bytes, proto: int, opcode: int) -> list:
        events: list = []

        if opcode == OP_NOTIFY:  # 5 = 通知
            decoded = self._decompress(payload, proto)

            if decoded.startswith(b'{"') or decoded.startswith(b'['):
                try:
                    messages = json.loads(decoded.decode("utf-8", errors="ignore"))
                except Exception:
                    return events
                events.extend(self._json_to_events(messages))
            else:
                # 内层包流！递归 parse
                events.extend(self.parse(decoded))

        return events

    def _json_to_events(self, messages) -> list:
        """把 JSON 转成事件。B 站内层 payload 可能是 list 也可能是单个 dict！"""
        events: list = []
        if isinstance(messages, list):
            for msg in messages:
                if not isinstance(msg, dict):
                    continue
                ev = self._parse_notify_msg(msg)
                if ev is not None:
                    events.append(ev)
        elif isinstance(messages, dict):
            # 单个 JSON 对象！
            ev = self._parse_notify_msg(messages)
            if ev is not None:
                events.append(ev)
        return events

    def _decompress(self, payload: bytes, proto: int) -> bytes:
        if proto in (PROTO_JSON, 1):  # 0 或 1 都是 JSON 明文
            return payload
        try:
            if proto == PROTO_ZLIB:
                return zlib.decompress(payload)
            if proto == PROTO_BROTLI:
                try:
                    import brotli
                    return brotli.decompress(payload)
                except ImportError:
                    return payload
        except Exception:  # zlib.error / brotli.error / 解压失败 —— 防御性吞掉
            return b""
        return payload

    def _parse_notify_msg(self, msg: dict[str, Any]):
        cmd = msg.get("cmd", "")
        ts = int(msg.get("timestamp", 0) or 0)

        # DANMU_MSG / DANMU_MSG_MIRROR — 弹幕（后者是新版镜像弹幕，data/info 同结构）
        if cmd in ("DANMU_MSG", "DANMU_MSG_MIRROR"):
            data = msg.get("data") or msg.get("info")
            if isinstance(data, list):
                return self._parse_danmu(data, ts, raw=msg)

        if cmd in ("WELCOME", "WELCOME_GUARD"):
            data = msg.get("data", {})
            return self._parse_enter(data, ts)

        # INTERACT_WORD_V2 / ENTRY_EFFECT / 其他 cmd：先存 RawEvent
        data = msg.get("data", {})
        return BiliRawEvent(cmd=cmd or "UNKNOWN", data=data if isinstance(data, dict) else {}, ts=ts)

    # ------------------------------------------------------------ 具体解析

    def _parse_danmu(self, data: Any, ts: int, raw: dict) -> BiliDanmakuEvent | None:
        """DANMU_MSG 的 data 是扁平 list：
        [
            [row, font, size, color, t, 0, 0, ...],     # meta
            "弹幕内容",                                   # content
            [user_id, username, 0, rank, level, medal, mlvl, honor, is_vip, is_admin, ...],  # user
            ts_or_seq,
            ...
        ]"""
        if not isinstance(data, list) or len(data) < 3:
            return None

        meta = data[0] if isinstance(data[0], list) else []
        content = str(data[1]) if len(data) > 1 else ""
        user_info = data[2] if len(data) > 2 and isinstance(data[2], list) else []
        # data[3] 可能是 timestamp（uint32）
        real_ts = ts
        if len(data) > 3 and isinstance(data[3], int) and data[3] > 1_000_000_000:
            real_ts = data[3]

        def _safe_int(val, default=0):
            try:
                if val == "" or val is None:
                    return default
                return int(val)
            except (ValueError, TypeError):
                return default

        return BiliDanmakuEvent(
            row_size=_safe_int(meta[0]) if len(meta) > 0 else 0,
            mode=_safe_int(meta[1]) if len(meta) > 1 else 0,
            font_size=_safe_int(meta[2]) if len(meta) > 2 else 25,
            color=_safe_int(meta[3]) if len(meta) > 3 else 0xFFFFFF,
            user_id=_safe_int(user_info[0]) if len(user_info) > 0 else 0,
            username=str(user_info[1]) if len(user_info) > 1 else "",
            honor_level=_safe_int(user_info[7]) if len(user_info) > 7 else 0,
            medal_name=str(user_info[5]) if len(user_info) > 5 else "",
            medal_level=_safe_int(user_info[6]) if len(user_info) > 6 else 0,
            is_vip=bool(_safe_int(user_info[8])) if len(user_info) > 8 else False,
            is_admin=bool(_safe_int(user_info[9])) if len(user_info) > 9 else False,
            content=content,
            timestamp=real_ts,
            raw=raw,
        )

    def _parse_enter(self, data: Any, ts: int) -> BiliEnterEvent | None:
        if not isinstance(data, dict):
            return None
        return BiliEnterEvent(
            user_id=int(data.get("uid", 0)),
            username=str(data.get("uname", "")),
            timestamp=ts,
            guard_level=int(data.get("guard_level", 0)),
        )


# ---------------------------------------------------------------- 便捷包构造

def _make_packet(body: bytes, *, opcode: int, proto: int, seq: int) -> bytes:
    total_len = HEADER_SIZE + len(body)
    header = struct.pack(">IHHII", total_len, HEADER_SIZE, proto, opcode, seq)
    return header + body


def make_heartbeat_packet() -> bytes:
    """B 站心跳包（opcode=2，proto=0，payload="[object Object]"）。"""
    return _make_packet(b"[object Object]", opcode=OP_HEARTBEAT, proto=PROTO_JSON, seq=2)


def make_enter_packet(room_id: int, uid: int = 0) -> bytes:
    """B 站进房请求包（opcode=7）。"""
    import json as _json
    body = _json.dumps({
        "uid": uid,
        "roomid": room_id,
        "protover": 0,    # 用 proto=0 明文（进房时浏览器 WS 可能还没切 brotli）
        "platform": "web",
        "type": 2,
        "key": "",
    }).encode("utf-8")
    return _make_packet(body, opcode=OP_ENTER, proto=PROTO_JSON, seq=1)
