"""DEV-35 ENT-T2：内存滑动窗口速率限制器。

纯 Python 实现，零依赖。用于对外 API 的流量兜底保护。

设计：
  - 每个 key 维护一个 deque 记录请求时间戳
  - try_consume 先清理窗口外的旧时间戳，再判断是否超限
  - threading.Lock 保证并发安全
  - cleanup 定期删除窗口完全过期的 key（避免内存泄漏）

注意：内存存储——服务重启后计数清零（可接受，MVP 体量）。
"""
from __future__ import annotations

import threading
import time
from collections import defaultdict, deque


class MemoryRateLimiter:
    """内存滑动窗口速率限制器。"""

    def __init__(self, *, global_max: int = 100, window_sec: float = 60.0) -> None:
        self._global_max = global_max
        self._window = window_sec
        self._buckets: dict[str, deque[float]] = defaultdict(deque)
        self._key_limits: dict[str, int] = {}   # key 级覆盖（None = 用全局）
        self._lock = threading.Lock()

    # -------------------------------------------------- 核心

    def try_consume(self, key: str) -> tuple[bool, float | None]:
        """尝试消费 1 个 token。

        Returns:
            (allowed, retry_after_sec)  allowed=True 时 retry_after=None
        """
        now = time.time()
        cutoff = now - self._window

        with self._lock:
            bucket = self._buckets[key]
            # 清理窗口外旧时间戳
            while bucket and bucket[0] < cutoff:
                bucket.popleft()

            limit = self._key_limits.get(key, self._global_max)
            if len(bucket) >= limit:
                # 被拒 → 估算最早过期时间
                oldest = bucket[0]
                retry = (oldest + self._window) - now
                return False, max(0.0, retry)

            bucket.append(now)
            return True, None

    def set_limit(self, key: str, max_requests: int) -> None:
        """为某个 key 设置覆盖上限（BR-ENT-006）。"""
        with self._lock:
            self._key_limits[key] = max_requests

    def cleanup(self) -> int:
        """清理所有窗口完全过期的 key。返回清理数量。"""
        now = time.time()
        cutoff = now - self._window
        removed = 0
        with self._lock:
            keys = list(self._buckets.keys())
            for k in keys:
                bucket = self._buckets[k]
                # 如果最新时间戳也过期了，整个 bucket 清理
                if bucket and bucket[-1] < cutoff:
                    del self._buckets[k]
                    self._key_limits.pop(k, None)
                    removed += 1
        return removed

    def snapshot_keys(self) -> set[str]:
        """调试用：返回当前所有活跃 key。"""
        with self._lock:
            return set(self._buckets.keys())
