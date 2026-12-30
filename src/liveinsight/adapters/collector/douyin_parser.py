"""抖音 WebSocket 弹幕协议解析器（FR-COL-002）。

抖音直播间弹幕 WS：
  格式：Protobuf（二进制 proto），每条消息一个 WebSocket 帧
  主要消息类型（cmd 字段）：
    WebcastChatMessage     —— 弹幕
    WebcastLikeMessage     —— 点赞
    WebcastMemberMessage   —— 进房
    WebcastGiftMessage     —— 礼物
    WebcastSocialMessage   —— 关注/分享

与 B 站不同，抖音 WS 直接发 protobuf 二进制帧，没有 B 站那种"包头+JSON"结构。

本模块只做轻量解析（不依赖第三方 protobuf 库，手写 varint 解码）：
  - 识别 WebcastChatMessage 的简化结构
  - 解析出 user_id / nickname / content / ts
  - 其他消息类型统一为 RawEvent

线程安全：无全局状态。
"""
from __future__ import annotations

import gzip
import struct
import time
import zlib
from dataclasses import dataclass


# ---------------------------------------------------------------- 数据类

@dataclass
class DouyinChatEvent:
    """抖音弹幕事件（WebcastChatMessage）。"""
    user_id: int
    nickname: str
    content: str
    timestamp: int = 0
    color: str = "#FFFFFF"  # 抖音弹幕颜色默认白
    font_size: int = 25
    medalgift_url: str = ""  # 粉丝牌 URL


@dataclass
class DouyinEnterEvent:
    """抖音进房事件（WebcastMemberMessage）。"""
    user_id: int
    nickname: str
    timestamp: int = 0
    member_count: int = 0  # 当前房间在线人数


@dataclass
class DouyinRawEvent:
    """未解析的原始事件。"""
    event_type: str       # 事件类型名（proto message name）
    raw_data: bytes       # 原始 protobuf 字节
    ts: int


# ---------------------------------------------------------------- Protobuf 轻量解码

def _decode_varint(data: bytes, offset: int) -> tuple[int, int]:
    """Proto varint 解码，返回 (值, 新 offset)。"""
    result = 0
    shift = 0
    while offset < len(data):
        b = data[offset]
        offset += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            return result, offset
        shift += 7
        if shift > 63:
            break
    return result, offset


def _decode_proto_str(data: bytes, offset: int) -> tuple[str, int]:
    """解码 protobuf string field (wire type 2)。"""
    length, offset = _decode_varint(data, offset)
    if offset + length > len(data):
        return "", offset
    try:
        return data[offset:offset + length].decode("utf-8", errors="ignore"), offset + length
    except Exception:
        return "", offset + length


def _decode_proto_submsg(data: bytes, offset: int) -> tuple[bytes, int]:
    """解码 protobuf sub-message (wire type 2)，返回子消息的完整字节。"""
    length, offset = _decode_varint(data, offset)
    if offset + length > len(data):
        return b"", offset
    return data[offset:offset + length], offset + length


def _as_text(raw: bytes) -> str:
    if isinstance(raw, str):
        return raw
    return bytes(raw).decode("utf-8", errors="ignore")


def _iter_proto_fields(data: bytes):
    """安全遍历 protobuf 字段：yield (field_num, wire_type, value)。

    wire_type 0 → int；2 → bytes（string/submessage 原始字节）；1/5 → bytes。
    越界/非法即停止，不抛异常（坏帧不崩采集线程）。
    """
    offset = 0
    n = len(data or b"")
    while offset < n:
        header, offset = _decode_varint(data, offset)
        if header == 0:
            break
        field_num = header >> 3
        wire_type = header & 0x07
        if field_num == 0:
            break
        if wire_type == 0:
            val, offset = _decode_varint(data, offset)
            yield field_num, wire_type, val
        elif wire_type == 1:
            if offset + 8 > n:
                break
            yield field_num, wire_type, data[offset:offset + 8]
            offset += 8
        elif wire_type == 2:
            length, offset = _decode_varint(data, offset)
            if length < 0 or offset + length > n:
                break
            yield field_num, wire_type, data[offset:offset + length]
            offset += length
        elif wire_type == 5:
            if offset + 4 > n:
                break
            yield field_num, wire_type, data[offset:offset + 4]
            offset += 4
        else:
            break


def _maybe_decompress(payload: bytes, encoding: str = "") -> bytes:
    """抖音 PushFrame.payload 常见 gzip/zlib 压缩；按魔数或编码声明解压。"""
    enc = (encoding or "").strip().lower()
    if not payload:
        return payload
    if payload[:2] == b"\x1f\x8b" or "gzip" in enc:
        try:
            return gzip.decompress(payload)
        except Exception:
            pass
    if enc in ("", "zlib", "deflate", "compress"):
        for wbits in (zlib.MAX_WBITS, -zlib.MAX_WBITS):
            try:
                return zlib.decompress(payload, wbits)
            except Exception:
                continue
    return payload


# ---------------------------------------------------------------- 主解析器

# 简化：抖音 WS 帧里没有明确的 cmd 类型标识，需要从 protobuf 字段推断
# 实际上抖音用的是 "MessageAck" 包装，内部有多个子消息
# 完整实现需要 proto schema，这里做轻量启发式：
#
# 已知 WebcastChatMessage 的 proto 结构：
#   1: nick_name (string)
#   2: user_id (int64)
#   3: content (string)
#   6: timestamp (int64)
#   ...
#
# 启发式：如果 protobuf 里同时出现 3+ 个 string field 和 1+ 个 int64 field
# 且 string 字段长度差异大（username 短、content 可能长），大概率是 ChatMessage


class DouyinWSParser:
    """抖音 WS 轻量解析器（启发式，不依赖 proto schema）。

    真实部署时建议用 official protobuf schema（抖音社区已逆向）。
    本实现用于让 PlaywrightCollector 的 WS 拦截链路对抖音可用。
    """

    def parse(self, raw: bytes) -> list[DouyinChatEvent | DouyinEnterEvent | DouyinRawEvent]:
        """解析一个 WebSocket 二进制帧（DEV-46 R-46-08）。

        真实抖音帧链路：PushFrame(field 8=gzip payload) → Response(field 1=Message)
        → Message(field 1=method, field 2=payload) → ChatMessage(User/Common 子消息)。
        同时兼容旧简化锚定样本与裸 ChatMessage。
        """
        events: list = []
        if not raw:
            return events
        if isinstance(raw, str):
            raw = raw.encode("utf-8", errors="ignore")
        elif isinstance(raw, (bytearray, memoryview)):
            raw = bytes(raw)

        # 1) 兼容旧简化样本：field 1 string + field 2 varint + field 3 string
        anchor = self._parse_legacy_anchor(raw)
        if anchor is not None:
            return [anchor]

        top_fields = list(_iter_proto_fields(raw))

        # 2) 真实 PushFrame：field 8 = payload（常为 gzip）；非弹幕帧返回空列表
        payload = None
        encoding = ""
        for fn, wt, val in top_fields:
            if fn == 6 and wt == 2:
                encoding = _as_text(val)
            elif fn == 8 and wt == 2:
                payload = val
        if payload is not None:
            decoded = _maybe_decompress(payload, encoding)
            return self._parse_response(decoded)

        # 3) 裸真实 ChatMessage（field 2=User 子消息、field 3=content）
        bare = self._parse_chat_message(raw)
        if bare is not None:
            return [bare]

        # 4) 裸 Response（field 1=Message）
        resp_events = self._parse_response(raw)
        if resp_events:
            return resp_events

        # 5) 旧启发式兜底（保持既有单测行为）
        strings: list[tuple[int, str]] = []
        ints: list[tuple[int, int]] = []
        offset = 0
        try:
            while offset < len(raw):
                field_header, offset = _decode_varint(raw, offset)
                field_num = field_header >> 3
                wire_type = field_header & 0x07
                if wire_type == 0:
                    val, offset = _decode_varint(raw, offset)
                    ints.append((field_num, val))
                elif wire_type == 2:
                    str_val, new_offset = _decode_proto_str(raw, offset)
                    if str_val:
                        strings.append((field_num, str_val))
                    else:
                        _, offset = _decode_proto_submsg(raw, offset)
                        continue
                    offset = new_offset
                elif wire_type == 5:
                    offset += 4
                elif wire_type == 1:
                    offset += 8
                else:
                    break
        except Exception:
            return events

        ev = self._classify(strings, ints, raw)
        if ev is not None:
            events.append(ev)
        return events

    def _parse_legacy_anchor(self, raw: bytes) -> DouyinChatEvent | None:
        """旧简化 schema 锚定：顶层 field1 string / field2 varint / field3 string。"""
        str_fields: dict[int, str] = {}
        int_fields: dict[int, int] = {}
        for fn, wt, val in _iter_proto_fields(raw):
            if wt == 2 and fn in (1, 3):
                str_fields[fn] = _as_text(val)
            elif wt == 0 and fn in (2, 6):
                int_fields[fn] = int(val)
        if 1 in str_fields and 2 in int_fields and 3 in str_fields:
            nickname = str_fields[1]
            user_id = int_fields[2]
            content = str_fields[3]
            if nickname and content and user_id > 0:
                return DouyinChatEvent(
                    user_id=user_id,
                    nickname=nickname,
                    content=content,
                    timestamp=int_fields.get(6, int(time.time())),
                )
        return None

    def _parse_response(self, data: bytes) -> list:
        """解析 Response：repeated field 1 = Message（field1=method, field2=payload）。"""
        events: list = []
        if not data:
            return events
        for fn, wt, val in _iter_proto_fields(data):
            if fn != 1 or wt != 2:
                continue
            method = ""
            payload = b""
            for mfn, mwt, mval in _iter_proto_fields(val):
                if mfn == 1 and mwt == 2:
                    method = _as_text(mval).strip("\x00")
                elif mfn == 2 and mwt == 2:
                    payload = mval
            if method.endswith("ChatMessage"):
                ev = self._parse_chat_message(payload)
                if ev is not None:
                    events.append(ev)
        return events

    def _parse_chat_message(self, data: bytes) -> DouyinChatEvent | None:
        """真实 ChatMessage：field2=User(id/nickname)、field3=content、field6=timestamp。"""
        if not data:
            return None
        content = ""
        nickname = ""
        user_id = 0
        timestamp = 0
        for fn, wt, val in _iter_proto_fields(data):
            if fn == 2 and wt == 2:
                for ufn, uwt, uval in _iter_proto_fields(val):
                    if ufn == 1 and uwt == 0:
                        user_id = int(uval)
                    elif ufn == 3 and uwt == 2:
                        nickname = _as_text(uval)
            elif fn == 3 and wt == 2:
                content = _as_text(val)
            elif fn == 6 and wt == 0:
                timestamp = int(val)
            elif fn == 1 and wt == 2 and not timestamp:
                # Common 子消息 field 4 = createTime（可选兜底）
                for cfn, cwt, cval in _iter_proto_fields(val):
                    if cfn == 4 and cwt == 0 and int(cval) > 1_000_000_000:
                        timestamp = int(cval)
        if not content:
            return None
        if user_id <= 0 and not nickname:
            return None
        return DouyinChatEvent(
            user_id=user_id,
            nickname=nickname or "匿名用户",
            content=content,
            timestamp=timestamp or int(time.time()),
        )

    def _classify(
        self,
        strings: list[tuple[int, str]],
        ints: list[tuple[int, int]],
        raw: bytes,
    ) -> DouyinChatEvent | DouyinEnterEvent | DouyinRawEvent | None:
        """先锚定抖音 WebcastChatMessage 的已知 proto field number，再启发式兜底。

        锚定条件（社区逆向 schema）：
          field 1 = nick_name (string)
          field 2 = user_id  (int64)
          field 3 = content  (string)
        三者同时出现 → 直接构造 DouyinChatEvent，字段值确定性取 field 编号对应值。

        锚定不命中 → 走启发式（len(strings) >= 2 and ints）。
        """
        # ---- 1. 锚定优先 ----
        str_by_field = {fn: v for fn, v in strings}
        int_by_field = {fn: v for fn, v in ints}

        # 检查 field 1/2/3 是否同时存在
        if 1 in str_by_field and 2 in int_by_field and 3 in str_by_field:
            nickname = str_by_field[1]
            user_id = int_by_field[2]
            content = str_by_field[3]
            # timestamp field 6 可选
            timestamp = int_by_field.get(6, int(time.time()))

            if nickname and content and user_id > 0:
                return DouyinChatEvent(
                    user_id=user_id,
                    nickname=nickname,
                    content=content,
                    timestamp=timestamp,
                )

        # ---- 2. 启发式兜底（旧逻辑）----
        if len(strings) >= 2 and ints:
            sorted_strings = sorted(strings, key=lambda x: len(x[1]))
            nickname = sorted_strings[0][1] if sorted_strings else ""
            content_candidates = [s for _, s in sorted_strings if len(s) > 0 and s != nickname]
            content = content_candidates[-1] if content_candidates else ""

            # 启发式选 user_id：优先选 field 编号 ≠ 6 的最大 int（排除 timestamp）
            int_values_filtered = [v for fn, v in ints if fn != 6]
            if not int_values_filtered:
                int_values_filtered = [v for _, v in ints]
            user_id = max(int_values_filtered) if int_values_filtered else 0
            timestamp = next((v for fn, v in ints if fn == 6), int(time.time()))

            if nickname and content and user_id > 0:
                return DouyinChatEvent(
                    user_id=user_id,
                    nickname=nickname,
                    content=content,
                    timestamp=timestamp,
                )

        return DouyinRawEvent(
            event_type="UNKNOWN",
            raw_data=raw,
            ts=int(time.time()),
        )
