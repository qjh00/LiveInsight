"""采集器工厂（FR-COL-002）。

按 Settings 选择采集器实现，支持三档模式：
  - provider="auto"（默认）：合规 on + room_url 非空 → Playwright，否则 Fake
  - provider="fake"：强制 FakeCollector（测试/骨架）
  - provider="playwright"：强制 PlaywrightCollector（真实采集，由 start_collection 动态传 room_id）

auto 模式保持零回归破坏——测试 fixture 不会无意中启动 Playwright 浏览器。
"""
from __future__ import annotations

from liveinsight.config import Settings
from liveinsight.ports.live_collector import LiveCollector


def _find_edge() -> bool:
    """在 Windows 常见位置找 Edge（它通常不在 PATH 里）。"""
    import sys
    import os
    if sys.platform != "win32":
        return False
    paths = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe",
    ]
    for p in paths:
        if os.path.exists(os.path.expandvars(p)):
            return True
    return False


def _resolve_channel(settings: Settings) -> str:
    """决定浏览器渠道（msedge / chrome / chromium）。"""
    import shutil
    if settings.collector_browser_channel:
        return settings.collector_browser_channel
    if _find_edge() or shutil.which("msedge"):
        return "msedge"
    if shutil.which("chrome"):
        return "chrome"
    return "chromium"


def _make_playwright(settings: Settings) -> LiveCollector:
    from .playwright_collector import PlaywrightCollector
    return PlaywrightCollector(
        platform=settings.collector_platform,
        room_url=settings.collector_room_url or "",
        headless=settings.collector_headless,
        user_data_dir=settings.collector_user_data_dir,
        browser_channel=_resolve_channel(settings),
    )


def _make_fake() -> LiveCollector:
    from .fake_collector import FakeCollector
    return FakeCollector(interval_ms=100, gap_interval=50, gap_duration_sec=10.0)


def build_collector(settings: Settings) -> LiveCollector:
    """按 Settings.collector_provider 三档模式选择采集器。

    分支规则：
      provider="auto"       → gate on + room_url 非空 → Playwright，否则 Fake
      provider="fake"       → 强制 Fake
      provider="playwright" → 强制 Playwright（不管 room_url 空不空）
    """
    provider = (settings.collector_provider or "auto").lower()

    if provider == "fake":
        return _make_fake()
    if provider == "playwright":
        if not settings.allow_real_collection:
            # 用户明确要 Playwright 但合规开关没开 → 拒绝（双重保险）
            return _make_fake()
        return _make_playwright(settings)

    # auto 模式：安全默认
    if settings.allow_real_collection and settings.collector_room_url:
        return _make_playwright(settings)
    return _make_fake()
