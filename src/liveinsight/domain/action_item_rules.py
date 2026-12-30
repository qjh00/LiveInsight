"""DEV-ACT-01：行动项领域纯函数校验（无框架依赖）。

和 session_rules.py 保持相同风格：常量在前 → 校验函数在后。
"""
from __future__ import annotations

# 可配置常量
MAX_TITLE_LENGTH = 200
MAX_NOTE_LENGTH = 500
MAX_OWNER_LENGTH = 50
ALLOWED_STATUS = frozenset({"pending", "in_progress", "done"})


class ActionItemValidationError(ValueError):
    """行动项校验失败；带错误 code 便于 API 层映射 HTTP 状态码。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


def validate_title(title: str | None) -> str:
    """标题校验：必填、trim 后非空、≤MAX_TITLE_LENGTH。"""
    if title is None:
        raise ActionItemValidationError("ACTION_ITEM_TITLE_EMPTY", "标题不能为空")
    t = title.strip()
    if not t:
        raise ActionItemValidationError("ACTION_ITEM_TITLE_EMPTY", "标题不能为空")
    if len(t) > MAX_TITLE_LENGTH:
        raise ActionItemValidationError("ACTION_ITEM_TITLE_TOO_LONG", f"标题不能超过 {MAX_TITLE_LENGTH} 字符")
    return t


def validate_note(note: str | None) -> str | None:
    """备注校验：可选、≤MAX_NOTE_LENGTH；None/空串 → None。"""
    if note is None:
        return None
    n = note.strip()
    if not n:
        return None
    if len(n) > MAX_NOTE_LENGTH:
        raise ActionItemValidationError("ACTION_ITEM_NOTE_TOO_LONG", f"备注不能超过 {MAX_NOTE_LENGTH} 字符")
    return n


def validate_owner(owner: str | None) -> str | None:
    """负责人校验：可选、≤MAX_OWNER_LENGTH；None/空串 → None。"""
    if owner is None:
        return None
    o = owner.strip()
    if not o:
        return None
    if len(o) > MAX_OWNER_LENGTH:
        raise ActionItemValidationError("ACTION_ITEM_OWNER_TOO_LONG", f"负责人不能超过 {MAX_OWNER_LENGTH} 字符")
    return o


def validate_status(status: str | None) -> str:
    """状态校验：必填、必须在 ALLOWED_STATUS 枚举内。"""
    if not status:
        return "pending"  # 缺省值
    s = status.strip()
    if s not in ALLOWED_STATUS:
        raise ActionItemValidationError(
            "ACTION_ITEM_INVALID_STATUS",
            f"状态必须是 {sorted(ALLOWED_STATUS)} 之一，收到 '{status}'",
        )
    return s
