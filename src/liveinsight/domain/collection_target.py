"""DEV-42：直播间采集地址规则（纯函数，零框架依赖，可独立单测）。

职责：
- 平台是否支持真实采集（仅 bilibili / douyin / kuaishou）
- 地址规范化：纯数字房间号 → 官方直播 URL；https 官方域名白名单校验并规范化
- 启动优先级解析：本次输入 explicit > 场次已保存 room_id > 全局默认地址；高优先级非法不回退
- PATCH 保存用：仅“地址形态”的输入做校验/规范化，普通房间标签保持原样（D-42-1）
"""
from __future__ import annotations

import re
from urllib.parse import urlsplit

# 平台 → 官方直播域名白名单
PLATFORM_LIVE_DOMAINS: dict[str, str] = {
    "bilibili": "live.bilibili.com",
    "douyin": "live.douyin.com",
    "kuaishou": "live.kuaishou.com",
}

MAX_ROOM_URL_LENGTH = 500
_NUMERIC_RE = re.compile(r"^\d{1,20}$")
_ANY_DIGITS_RE = re.compile(r"^\d+$")
_SCHEME_PREFIX_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")

MSG_ROOM_URL_REQUIRED = "请填写直播间地址或房间号"
MSG_PLATFORM_UNSUPPORTED = "当前场次平台不支持真实采集，请改用上传评论文件"
MSG_ROOM_URL_INVALID = "直播间地址仅支持 B站/抖音/快手官方直播域名（https）或纯数字房间号"


class CollectionTargetError(ValueError):
    """采集地址校验/平台兼容错误（携带稳定错误码，供路由映射 400）。"""

    def __init__(self, code: str, message: str, field: str = "room_url") -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = message
        self.field = field


def _norm_platform(platform: str | None) -> str:
    return (platform or "").strip().lower()


def supports_real_collection(platform: str | None) -> bool:
    """仅 bilibili / douyin / kuaishou 支持真实采集；custom 及其他返回 False。"""
    return _norm_platform(platform) in PLATFORM_LIVE_DOMAINS


def _invalid() -> CollectionTargetError:
    return CollectionTargetError("COLLECTOR_ROOM_URL_INVALID", MSG_ROOM_URL_INVALID)


def _has_forbidden_chars(s: str) -> bool:
    for ch in s:
        if ch.isspace() or ord(ch) < 32 or ord(ch) == 127 or ch == "\\":
            return True
    return False


def normalize_room_target(platform: str | None, raw: str | None) -> str:
    """校验并规范化直播间地址/房间号；非法抛 CollectionTargetError。"""
    p = _norm_platform(platform)
    raw_str = "" if raw is None else (raw if isinstance(raw, str) else str(raw))
    if raw_str == "":
        raise CollectionTargetError("ROOM_URL_REQUIRED", MSG_ROOM_URL_REQUIRED)
    if not raw_str.strip():
        # 非空但只有空白字符（如 "   "）：按非法输入处理（A-42-17）
        raise _invalid()
    text = raw_str.strip()

    if p not in PLATFORM_LIVE_DOMAINS:
        raise CollectionTargetError("COLLECTOR_PLATFORM_UNSUPPORTED", MSG_PLATFORM_UNSUPPORTED)

    # 纯数字房间号 → 按平台拼官方直播 URL
    if _NUMERIC_RE.match(text):
        if p == "bilibili":
            return f"https://live.bilibili.com/{text}"
        if p == "douyin":
            return f"https://live.douyin.com/{text}"
        return f"https://live.kuaishou.com/u/{text}"

    # 其他一律按 URL 严格校验
    if len(text) > MAX_ROOM_URL_LENGTH or _has_forbidden_chars(text):
        raise _invalid()
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        raise _invalid()

    if (parts.scheme or "").lower() != "https":
        raise _invalid()
    if not parts.netloc or not parts.hostname:
        raise _invalid()
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise _invalid()
    # 仅允许缺省端口或显式 443；显式 443 规范化时去掉
    if port is not None and port != 443:
        raise _invalid()
    if ".." in parts.path:
        raise _invalid()

    host = parts.hostname.lower()
    expected_host = PLATFORM_LIVE_DOMAINS[p]
    if host != expected_host:
        raise _invalid()

    path = parts.path or "/"
    return f"https://{host}{path}"


def resolve_room_target(
    platform: str | None,
    explicit_raw: str | None,
    session_room_id: str | None,
    global_default: str | None,
) -> tuple[str | None, str]:
    """按 explicit > session > global 优先级取第一个非空值并校验规范化。

    返回 (规范化地址或 None, 来源标识 explicit/session/global/missing)。
    高优先级值非法时直接抛错，不回退到低优先级。
    """
    for value, source in (
        (explicit_raw, "explicit"),
        (session_room_id, "session"),
        (global_default, "global"),
    ):
        # 空串/None 视为“该来源未提供”；非空（含纯空白）必须校验，非法不回退
        if value is not None and value != "":
            return normalize_room_target(platform, value), source
    return None, "missing"


def looks_like_room_address(raw: str | None) -> bool:
    """判断输入是否“像直播间地址”：含 ://、带 scheme 前缀或纯数字。"""
    if not isinstance(raw, str):
        return False
    stripped = raw.strip()
    if not stripped:
        return False
    return (
        "://" in stripped
        or bool(_SCHEME_PREFIX_RE.match(stripped))
        or bool(_ANY_DIGITS_RE.match(stripped))
    )


def normalize_room_if_address_like(platform: str | None, raw: str | None) -> str | None:
    """PATCH 保存用（D-42-1）：仅地址形态输入按平台规则校验/规范化，其余原样返回。

    地址形态：含 ://、带 scheme 前缀（javascript:/file: 等）或纯数字；空值原样返回。
    平台不支持真实采集（如 custom）时不做官方域名校验，原样返回（D-42-2）。
    """
    if not isinstance(raw, str):
        return raw
    if raw == "":
        return raw
    if not raw.strip():
        # 非空但只有空白字符：拒绝（A-42-17），不写入场次
        raise _invalid()
    if not supports_real_collection(platform):
        return raw
    if not looks_like_room_address(raw):
        return raw
    return normalize_room_target(platform, raw)
