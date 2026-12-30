"""CollectorPool：按平台管理多个采集器实例（FR-MULTI-001 多直播间）。

设计：
  - Playwright 模式：按 platform（bilibili/douyin/kuaishou）懒加载各自独立实例，
    每个实例的 _platform 固定，保证不同平台 WS 协议不混。
  - Fake 模式：所有 platform 都返回同一个 FakeCollector 单例。
  - 并发上限：跨所有 platform 合计 active_count ≤ max_concurrent（默认 5）。
    active_count = 所有已知 Playwright 实例的 _instances 总数。
    超过时 start() 抛 ConcurrencyLimitError。

线程安全：
  - get() / start() / stop() / active_count() 都用 self._lock 保护。
"""
from __future__ import annotations

import enum
import threading
from typing import Any

from liveinsight.ports.live_collector import LiveCollector


ALLOWED_PLATFORMS = ("bilibili", "douyin", "kuaishou", "web")
DEFAULT_MAX_CONCURRENT = 5


class PoolProvider(str, enum.Enum):
    """Pool 内部模式（比 settings.collector_provider 更清晰）。"""
    FAKE = "fake"
    PLAYWRIGHT = "playwright"


class ConcurrencyLimitError(RuntimeError):
    """并发采集实例数超过上限。"""

    def __init__(self, active: int, max_limit: int):
        self.active = active
        self.max_limit = max_limit
        super().__init__(
            f"CONCURRENCY_LIMIT: 当前活跃 {active} 个，上限 {max_limit} 个，"
            f"请先停止一个再开启新的采集"
        )


class CollectorPool:
    """多平台采集器池。

    用法：
      pool = CollectorPool(settings)
      bili_collector = pool.get("bilibili")    # 懒加载
      dy_collector   = pool.get("douyin")      # 另一个实例

      # 并发检查
      pool.start_collect(bili_collector, "room1", ...)  # 内部自动检查并发上限
    """

    def __init__(self, settings: Any) -> None:
        self._settings = settings
        self._lock = threading.RLock()  # RLock：同一线程可重入（start_collect → active_count 都要拿锁）

        # 懒加载缓存
        self._playwright_by_platform: dict[str, LiveCollector] = {}
        self._fake_singleton: LiveCollector | None = None

        # provider 模式（auto 会立即解析）
        self.provider = self._resolve_provider()
        self.max_concurrent = getattr(settings, "max_concurrent_collectors", DEFAULT_MAX_CONCURRENT)

    # ================================================================== Provider 解析

    def _resolve_provider(self) -> PoolProvider:
        """从 settings 解析 pool 模式：auto/fake/playwright → FAKE/PLAYWRIGHT。"""
        provider = str(getattr(self._settings, "collector_provider", "auto") or "auto").lower()
        allow = bool(getattr(self._settings, "allow_real_collection", False))
        room_url = str(getattr(self._settings, "collector_room_url", "") or "")

        if provider == "fake":
            return PoolProvider.FAKE
        if provider == "playwright":
            if not allow:
                # 双重保险：合规开关没开 → 退回 Fake
                return PoolProvider.FAKE
            return PoolProvider.PLAYWRIGHT

        # auto 模式：合规 on + room_url 非空 → Playwright，否则 Fake
        if allow and room_url:
            return PoolProvider.PLAYWRIGHT
        return PoolProvider.FAKE

    # ================================================================== 对外 API

    def get(self, platform: str) -> LiveCollector:
        """按平台获取采集器实例（懒加载 + 单例缓存）。

        - FAKE 模式：所有 platform 都返回同一个 FakeCollector 单例
        - PLAYWRIGHT 模式：每个 platform 一个独立 PlaywrightCollector
        """
        platform_norm = self._normalize_platform(platform)

        with self._lock:
            if self.provider == PoolProvider.FAKE:
                if self._fake_singleton is None:
                    self._fake_singleton = self._make_fake()
                return self._fake_singleton

            # Playwright 模式：按 platform 懒加载
            if platform_norm not in self._playwright_by_platform:
                self._playwright_by_platform[platform_norm] = self._make_playwright(platform_norm)
            return self._playwright_by_platform[platform_norm]

    def active_count(self) -> int:
        """当前活跃采集实例总数（跨所有 platform）。"""
        with self._lock:
            if self.provider == PoolProvider.FAKE:
                if self._fake_singleton is None:
                    return 0
                return len(getattr(self._fake_singleton, "_instances", {}))

            total = 0
            for col in self._playwright_by_platform.values():
                total += len(getattr(col, "_instances", {}))
            return total

    def start_collect(self, collector: LiveCollector, *args, **kwargs) -> str:
        """包装 collector.start()：自动检查并发上限。"""
        with self._lock:
            if self.active_count() >= self.max_concurrent:
                raise ConcurrencyLimitError(self.active_count(), self.max_concurrent)
        # 锁外调用 start（避免长时间持锁）
        return collector.start(*args, **kwargs)

    def stop_all(self) -> None:
        """停掉所有平台上的所有活跃实例（不崩）。"""
        with self._lock:
            collectors = list(self._playwright_by_platform.values())
            if self._fake_singleton is not None:
                collectors.append(self._fake_singleton)

        # 锁外 stop
        for col in collectors:
            try:
                instances = list(getattr(col, "_instances", {}).keys())
            except Exception:
                continue
            for cid in instances:
                try:
                    col.stop(cid)
                except Exception:
                    pass

    # ================================================================== 内部

    def _normalize_platform(self, platform: str | None) -> str:
        """归一化 platform 字符串 + 白名单校验。"""
        if platform is None or not isinstance(platform, str) or not platform.strip():
            raise ValueError("PLATFORM_UNSUPPORTED: platform 不能为空")
        p = platform.strip().lower()
        if p not in ALLOWED_PLATFORMS:
            raise ValueError(
                f"PLATFORM_UNSUPPORTED: 不支持的平台 '{platform}'，"
                f"支持: {', '.join(ALLOWED_PLATFORMS)}"
            )
        return p

    def _make_fake(self) -> LiveCollector:
        from liveinsight.adapters.collector.fake_collector import FakeCollector
        return FakeCollector(interval_ms=100, gap_interval=50, gap_duration_sec=10.0)

    def _make_playwright(self, platform: str) -> LiveCollector:
        from liveinsight.adapters.collector.playwright_collector import PlaywrightCollector
        settings = self._settings
        return PlaywrightCollector(
            platform=platform,
            room_url=getattr(settings, "collector_room_url", "") or "",
            headless=getattr(settings, "collector_headless", False),
            user_data_dir=getattr(settings, "collector_user_data_dir", "") or "",
            browser_channel=getattr(settings, "collector_browser_channel", "") or "",
        )
