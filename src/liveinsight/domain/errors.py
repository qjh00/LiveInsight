"""领域层异常（纯 Python，不依赖框架）。"""
from __future__ import annotations


class DomainError(Exception):
    """领域层异常基类：带稳定错误码，供上层映射为统一错误响应。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class RangeError(DomainError):
    """时间范围非法（左闭右开 [from_at, to_at) 校验失败）。"""

    def __init__(self, message: str, code: str = "RANGE_INVALID") -> None:
        super().__init__(code, message)


class SnapshotError(DomainError):
    """快照相关错误（基类）。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(code, message)


class SnapshotNotFoundError(SnapshotError):
    """快照 ID 不存在。"""

    def __init__(self, snapshot_id: str) -> None:
        super().__init__(
            "SNAPSHOT_NOT_FOUND",
            f"快照 {snapshot_id} 不存在",
        )


class SnapshotCorruptError(SnapshotError):
    """快照完整性校验失败（EXC-011）——不替代当前数据，明确失败。"""

    def __init__(self, snapshot_id: str, reason: str) -> None:
        super().__init__(
            "SNAPSHOT_CORRUPT",
            f"快照 {snapshot_id} 完整性校验失败：{reason}",
        )


class SnapshotTooLargeError(SnapshotError):
    """超 5,000 条，阻断快照创建。"""

    def __init__(self, count: int, max_allowed: int = 5000) -> None:
        super().__init__(
            "SNAPSHOT_TOO_LARGE",
            f"范围内共有 {count} 条评论，超过快照上限 {max_allowed} 条",
        )
