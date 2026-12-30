"""时间范围语义：左闭右开 [from_at, to_at)（架构 §5.2）。"""
from __future__ import annotations

import math

from .errors import RangeError


def validate_range(from_at: float | None, to_at: float | None) -> None:
    """校验自定义范围合法；from_at/to_at 任一为 None 表示整场（不带谓词），跳过。"""
    if from_at is None or to_at is None:
        return
    if not (math.isfinite(from_at) and math.isfinite(to_at)):
        raise RangeError("时间范围必须是有限数字")
    if from_at >= to_at:
        raise RangeError(f"范围非法: from_at({from_at}) >= to_at({to_at})")


def in_range(ts: float, from_at: float | None, to_at: float | None) -> bool:
    """判断 ts 是否落在 [from_at, to_at)；None 边界表示不限制该侧。"""
    if from_at is not None and ts < from_at:
        return False
    if to_at is not None and ts >= to_at:
        return False
    return True
