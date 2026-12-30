"""DEV-35 ENT-T2：内存滑动窗口速率限制单元测试。

覆盖：
  - 基本限流：默认 100 req/min，超过返回 429
  - Key 级覆盖：API Key 可覆盖全局默认
  - 窗口滑动：1 分钟后自动重置
  - 线程安全（多线程并发计数）
  - 清理过期 key（避免内存泄漏）
"""
from __future__ import annotations

import threading
import time

import pytest

from liveinsight.domain.rate_limiter import MemoryRateLimiter


def test_basic_limit():
    limiter = MemoryRateLimiter(global_max=5, window_sec=60)
    for _ in range(5):
        ok, _ = limiter.try_consume("key_a")
        assert ok is True
    ok, _ = limiter.try_consume("key_a")
    assert ok is False


def test_different_keys_independent():
    limiter = MemoryRateLimiter(global_max=3, window_sec=60)
    for _ in range(3):
        ok, _ = limiter.try_consume("key_a")
        assert ok is True
    ok, _ = limiter.try_consume("key_a")
    assert ok is False
    ok, _ = limiter.try_consume("key_b")
    assert ok is True


def test_custom_limit_per_key():
    limiter = MemoryRateLimiter(global_max=5, window_sec=60)
    limiter.set_limit("key_lax", 20)
    for _ in range(20):
        ok, _ = limiter.try_consume("key_lax")
        assert ok is True
    ok, _ = limiter.try_consume("key_lax")
    assert ok is False


def test_window_slides():
    limiter = MemoryRateLimiter(global_max=3, window_sec=0.1)
    for _ in range(3):
        ok, _ = limiter.try_consume("key_a")
        assert ok is True
    ok, _ = limiter.try_consume("key_a")
    assert ok is False
    time.sleep(0.15)
    ok, _ = limiter.try_consume("key_a")
    assert ok is True


def test_thread_safety():
    """多线程并发计数不超扣。"""
    limiter = MemoryRateLimiter(global_max=200, window_sec=60)
    results = []
    done = threading.Event()

    def worker():
        local_ok = 0
        for _ in range(50):
            ok, _ = limiter.try_consume("shared_key")
            if ok:
                local_ok += 1
        results.append(local_ok)

    threads = [threading.Thread(target=worker) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    total_ok = sum(results)
    assert total_ok == 200  # 刚好到上限，不超不减


def test_returns_retry_after():
    """429 时返回剩余等待秒数。"""
    limiter = MemoryRateLimiter(global_max=2, window_sec=10)
    limiter.try_consume("k")
    limiter.try_consume("k")
    allowed, retry = limiter.try_consume("k")
    assert allowed is False
    assert retry is not None
    assert retry > 0
    assert retry <= 10


def test_cleanup_removes_expired():
    """定期清理过期 key → 不占内存。"""
    limiter = MemoryRateLimiter(global_max=3, window_sec=0.05)  # 50ms
    limiter.try_consume("old_key")
    assert "old_key" in limiter.snapshot_keys()
    time.sleep(0.08)
    limiter.cleanup()
    assert "old_key" not in limiter.snapshot_keys()
