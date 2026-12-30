"""场次创建/编辑的输入校验（纯函数，零框架依赖，可独立单元测试）。

与架构 AM-02 对齐：只做输入合法性校验，不做语义判断（如跨场隔离由仓储层保证）。
校验失败抛 SessionValidationError（携带结构化错误码），供路由层直接映射为 HTTP 400。
"""
from __future__ import annotations

import re


class SessionValidationError(ValueError):
    """场次输入校验失败。error_code 为稳定字符串，便于 API 契约测试断言。"""

    def __init__(self, error_code: str, detail: str):
        super().__init__(detail)
        self.error_code = error_code
        self.detail = detail


# --- 可配置常量 ---
MAX_NAME_LENGTH = 120
ALLOWED_PLATFORMS = frozenset({"douyin", "kuaishou", "bilibili", "custom"})
MIN_EPOCH_SECONDS = 0         # 1970-01-01
MAX_EPOCH_SECONDS = 4102444800  # 2100-01-01（避免把 far-future 时间当成有效值）

# --- 别名（REQ-30-01 §三.1）---
ALIAS_MAX_LENGTH = 32
# 只允许：小写字母（归一后）、数字、-、_、中文（\u4e00-\u9fff 基本汉字区）
_ALIAS_RE = re.compile(r"^[a-z0-9_\-\u4e00-\u9fff]+$")


def normalize_alias(raw: str | None) -> str | None:
    """归一化别名：strip + ASCII 字母小写；空/纯空白返回 None（视为未设置）。"""
    t = (raw or "").strip().lower()
    return t or None


def validate_alias(raw: str | None) -> str | None:
    """校验别名并返回归一化值；空/未设置返回 None；非法抛 SESSION_ALIAS_INVALID。

    规则（REQ-30-01）：1~32 字符；中文/字母/数字/-/_；不含空白与标点；
    不以 ses_ 开头（保留给场次编号格式，保证"编号优先"解析无歧义）。
    """
    t = normalize_alias(raw)
    if t is None:
        return None
    if t.startswith("ses_"):
        raise SessionValidationError(
            "SESSION_ALIAS_INVALID",
            "别名不能以 ses_ 开头（该前缀保留给场次编号格式）",
        )
    if len(t) > ALIAS_MAX_LENGTH:
        raise SessionValidationError(
            "SESSION_ALIAS_INVALID",
            f"别名不能超过 {ALIAS_MAX_LENGTH} 字（实际 {len(t)}）",
        )
    if not _ALIAS_RE.match(t):
        raise SessionValidationError(
            "SESSION_ALIAS_INVALID",
            "别名只允许中文、字母、数字、-、_，且不含空白与标点",
        )
    return t


def _name_ok(name: str) -> None:
    stripped = (name or "").strip()
    if not stripped:
        raise SessionValidationError(
            "SESSION_NAME_EMPTY",
            "场次名称不能为空",
        )
    if len(stripped) > MAX_NAME_LENGTH:
        raise SessionValidationError(
            "SESSION_NAME_TOO_LONG",
            f"场次名称不能超过 {MAX_NAME_LENGTH} 字（实际 {len(stripped)}）",
        )


def _platform_ok(platform: str) -> None:
    p = (platform or "").strip().lower()
    if p not in ALLOWED_PLATFORMS:
        raise SessionValidationError(
            "SESSION_PLATFORM_INVALID",
            f"平台不在允许列表: {p!r}；允许的平台: {sorted(ALLOWED_PLATFORMS)}",
        )


def _time_ok(label: str, ts: float | None) -> None:
    if ts is None:
        return
    if not isinstance(ts, (int, float)) or ts != ts:  # NaN check
        raise SessionValidationError(
            "SESSION_TIME_INVALID",
            f"{label} 必须是数字 epoch 秒，实际: {ts!r}",
        )
    ts_f = float(ts)
    if ts_f < MIN_EPOCH_SECONDS or ts_f > MAX_EPOCH_SECONDS:
        raise SessionValidationError(
            "SESSION_TIME_INVALID",
            f"{label} 超出合理范围（{MIN_EPOCH_SECONDS} ~ {MAX_EPOCH_SECONDS}）",
        )


def validate_create_input(
    name: str,
    platform: str,
    room_id: str | None = None,
    started_at: float | None = None,
    ended_at: float | None = None,
) -> None:
    """校验创建场次输入；非法时抛 SessionValidationError，合法时静默返回 None。"""
    _name_ok(name)
    _platform_ok(platform)
    _time_ok("started_at", started_at)
    _time_ok("ended_at", ended_at)
    if started_at is not None and ended_at is not None and ended_at < started_at:
        raise SessionValidationError(
            "SESSION_TIME_INVALID",
            f"ended_at ({ended_at}) 不能早于 started_at ({started_at})",
        )


# PATCH 允许修改的字段白名单
UPDATE_ALLOWED_FIELDS = frozenset({"name", "note", "room_id", "platform", "started_at", "ended_at"})


def validate_update_input(patch: dict) -> None:
    """校验 PATCH 请求体。只校验提供的字段；不在白名单内的字段被忽略（仓储层也会再过滤）。"""
    if not isinstance(patch, dict):
        raise SessionValidationError("SESSION_BAD_PATCH", "PATCH 必须是 JSON 对象")
    for key, value in patch.items():
        if key == "name":
            _name_ok(value)
        elif key == "platform":
            _platform_ok(value)
        elif key == "started_at":
            _time_ok("started_at", value)
        elif key == "ended_at":
            _time_ok("ended_at", value)
        elif key == "alias":
            validate_alias(value)  # None（清空别名）合法
    # 若两个时间都提供，再校验先后
    sa = patch.get("started_at")
    ea = patch.get("ended_at")
    if isinstance(sa, (int, float)) and isinstance(ea, (int, float)) and ea < sa:
        raise SessionValidationError(
            "SESSION_TIME_INVALID",
            f"ended_at ({ea}) 不能早于 started_at ({sa})",
        )
