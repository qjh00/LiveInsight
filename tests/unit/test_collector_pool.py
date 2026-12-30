"""CollectorPool 单元测试（DEV-MULTI-01）。

覆盖：
  1. 懒加载：首次 get("bilibili") 才创建 PlaywrightCollector
  2. 单例缓存：同一个 platform 第二次 get 返回同一个实例
  3. 多平台并行：bili + dy + ks 同时存在，各自独立实例
  4. 平台白名单：未知 platform（如 "xigua"）→ KeyError
  5. Fake 模式保持单例：provider="fake" 时 get() 始终返回同一个 FakeCollector
  6. 并发上限 = 5：playwright provider 下，pool 最多允许 5 个 collector 实例同时存在
     （实际上限是跨所有 platform 合计的并发 runtime 数，不是 collector 实例数）
  7. 实例隔离：bili collector._platform == "bilibili"，不会拿到 douyin 实例
"""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from liveinsight.adapters.collector.pool import CollectorPool, PoolProvider


# -------------------------------------------------- Fixtures

@pytest.fixture()
def mock_settings():
    s = MagicMock()
    s.collector_provider = "playwright"
    s.allow_real_collection = True
    s.collector_room_url = ""
    s.collector_platform = ""
    s.collector_headless = True
    s.collector_user_data_dir = ""
    s.collector_browser_channel = ""
    s.max_concurrent_collectors = 5
    return s


@pytest.fixture()
def fake_settings(mock_settings):
    mock_settings.collector_provider = "fake"
    return mock_settings


@pytest.fixture()
def pool(mock_settings):
    return CollectorPool(mock_settings)


@pytest.fixture()
def fake_pool(fake_settings):
    return CollectorPool(fake_settings)


# ============================================================
# 1. Playwright 模式：懒加载 + 单例缓存
# ============================================================

class TestCollectorPool_Playwright:
    def test_lazy_load_first_call_creates_instance(self, pool):
        """首次 get("bilibili") → 创建 PlaywrightCollector。"""
        bili = pool.get("bilibili")
        assert bili is not None
        assert bili._platform == "bilibili"

    def test_same_platform_returns_same_instance(self, pool):
        """同一个 platform 第二次 get → 返回同一个实例（缓存）。"""
        bili1 = pool.get("bilibili")
        bili2 = pool.get("bilibili")
        assert bili1 is bili2

    def test_multiple_platforms_independent(self, pool):
        """三个平台各拿一个 → 三个独立实例。"""
        bili = pool.get("bilibili")
        dy = pool.get("douyin")
        ks = pool.get("kuaishou")

        assert bili._platform == "bilibili"
        assert dy._platform == "douyin"
        assert ks._platform == "kuaishou"
        # 不是同一个对象
        assert bili is not dy
        assert dy is not ks
        assert bili is not ks


# ============================================================
# 2. 平台白名单
# ============================================================

class TestCollectorPool_Whitelist:
    def test_unknown_platform_raises(self, pool):
        with pytest.raises(ValueError) as exc:
            pool.get("xigua")
        assert "PLATFORM_UNSUPPORTED" in str(exc.value)

    def test_empty_platform_raises(self, pool):
        with pytest.raises(ValueError):
            pool.get("")

    def test_none_platform_raises(self, pool):
        with pytest.raises(ValueError):
            pool.get(None)

    def test_case_insensitive(self, pool):
        """大小写不敏感：'BILIBILI' → 归一化为 'bilibili'。"""
        bili = pool.get("BILIBILI")
        assert bili._platform == "bilibili"

        bili2 = pool.get("BiliBili")
        assert bili2 is bili  # 缓存命中


# ============================================================
# 3. Fake 模式保持单例
# ============================================================

class TestCollectorPool_Fake:
    def test_fake_returns_same_instance_always(self, fake_pool):
        """provider='fake' 时，无论 get 什么 platform → 同一个 FakeCollector。"""
        f1 = fake_pool.get("bilibili")
        f2 = fake_pool.get("douyin")
        f3 = fake_pool.get("kuaishou")
        assert f1 is f2 is f3

    def test_fake_pool_provider_is_fake(self, fake_pool):
        assert fake_pool.provider == PoolProvider.FAKE


# ============================================================
# 4. 并发上限检查
# ============================================================

class TestCollectorPool_ConcurrencyLimit:
    def test_initial_active_count_zero(self, pool):
        assert pool.active_count() == 0

    def test_start_collect_checks_concurrency(self, mock_settings):
        """pool.start_collect 内部检查并发上限——用 MagicMock collector 快速验证。"""
        mock_settings.max_concurrent_collectors = 2
        from liveinsight.adapters.collector.pool import ConcurrencyLimitError
        from liveinsight.ports.live_collector import LiveCollector

        # 构造一个 pool（PLAYWRIGHT 模式）
        pool = CollectorPool(mock_settings)

        # 用 MagicMock collector 替代真实的（pool.start_collect 只检查并发，然后调 .start()）
        def _make_mock_collector():
            m = MagicMock(spec=LiveCollector)
            m._instances = {}  # 模拟 PlaywrightCollector 的 _instances dict
            def fake_start(*args, **kwargs):
                cid = f"col_{len(m._instances)}"
                m._instances[cid] = MagicMock()
                return cid
            m.start.side_effect = fake_start
            def fake_stop(cid):
                m._instances.pop(cid, None)
            m.stop.side_effect = fake_stop
            return m

        c1 = _make_mock_collector()
        c2 = _make_mock_collector()
        c3 = _make_mock_collector()

        # inject 到 pool（pool.get 返回的是 PlaywrightCollector，但我们可以直接测 start_collect）
        # 用 pool._playwright_by_platform 手动注入 mock
        pool._playwright_by_platform["bilibili"] = c1
        pool._playwright_by_platform["douyin"] = c2
        pool._playwright_by_platform["kuaishou"] = c3

        # start 2 个 → OK
        cid1 = pool.start_collect(c1, "room1", on_comment=lambda e: None, on_gap=lambda g: None)
        cid2 = pool.start_collect(c2, "room2", on_comment=lambda e: None, on_gap=lambda g: None)
        assert pool.active_count() == 2

        # 第 3 个 → 超上限
        with pytest.raises(ConcurrencyLimitError) as exc:
            pool.start_collect(c3, "room3", on_comment=lambda e: None, on_gap=lambda g: None)
        assert "上限" in str(exc.value) or "limit" in str(exc.value).lower()
        assert exc.value.active == 2
        assert exc.value.max_limit == 2

        # 停一个再开 → 成功
        pool._playwright_by_platform["bilibili"].stop(cid1)
        assert pool.active_count() == 1
        cid3 = pool.start_collect(c3, "room3", on_comment=lambda e: None, on_gap=lambda g: None)
        assert pool.active_count() == 2

    def test_max_concurrent_default_5(self, mock_settings):
        """默认 max_concurrent_collectors = 5（用户已确认）。"""
        mock_settings.max_concurrent_collectors = 5
        pool = CollectorPool(mock_settings)
        assert pool.max_concurrent == 5


# ============================================================
# 5. Provider 属性
# ============================================================

class TestCollectorPool_Provider:
    def test_playwright_provider(self, pool):
        assert pool.provider == PoolProvider.PLAYWRIGHT

    def test_auto_gate_off_becomes_fake(self, mock_settings):
        """provider='auto' 但 allow_real_collection=False → Fake 模式。"""
        mock_settings.collector_provider = "auto"
        mock_settings.allow_real_collection = False
        pool = CollectorPool(mock_settings)
        assert pool.provider == PoolProvider.FAKE

    def test_auto_gate_on_with_url_becomes_playwright(self, mock_settings):
        """provider='auto' + allow_real_collection=True + room_url 非空 → Playwright。"""
        mock_settings.collector_provider = "auto"
        mock_settings.allow_real_collection = True
        mock_settings.collector_room_url = "https://live.bilibili.com/123"
        pool = CollectorPool(mock_settings)
        assert pool.provider == PoolProvider.PLAYWRIGHT


# ============================================================
# 6. Pool.stop_all() / cleanup
# ============================================================

class TestCollectorPool_Cleanup:
    def test_stop_all_stops_everything(self, mock_settings):
        """stop_all() 停掉所有活跃实例（用 MagicMock 快速验证）。"""
        pool = CollectorPool(mock_settings)

        # 注入 MagicMock collector，带 1 个活跃 instance
        m = MagicMock()
        m._instances = {"col_xxx": MagicMock()}
        pool._playwright_by_platform["bilibili"] = m

        assert pool.active_count() == 1

        pool.stop_all()
        m.stop.assert_called_once_with("col_xxx")

    def test_stop_all_no_error_when_nothing_running(self, mock_settings):
        pool = CollectorPool(mock_settings)
        pool.stop_all()
        assert pool.active_count() == 0
