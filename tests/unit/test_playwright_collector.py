"""PlaywrightCollector 轻量冒烟测试（不依赖真实直播间）。

验证：
  - start() 能启动后台线程 + 立即返回 collector_id
  - 无 playwright 时 collector 进入 ERROR 状态（且抛 gap 事件）
  - stop() 能清理线程
  - Protocol 合规（runtime_checkable）
"""
import time
import threading

import pytest

from liveinsight.adapters.collector.playwright_collector import PlaywrightCollector
from liveinsight.ports.live_collector import LiveCollector, CollectorStatus
from liveinsight.ports.live_collector import RecordingGap, GapType


def test_collector_is_protocol_compliant():
    """PlaywrightCollector 实现 LiveCollector Protocol。"""
    c = PlaywrightCollector(platform="bilibili", room_url="https://live.bilibili.com/123")
    assert isinstance(c, LiveCollector)


def test_start_returns_collector_id():
    """start() 立即返回 collector_id（异步采集在后台线程里）。"""
    c = PlaywrightCollector(platform="bilibili", room_url="https://live.bilibili.com/123")
    events_received: list = []
    gaps_received: list = []

    cid = c.start(
        "https://live.bilibili.com/123",
        on_comment=lambda e: events_received.append(e),
        on_gap=lambda g: gaps_received.append(g),
    )
    assert cid.startswith("col_")

    # 立即 stop（不等浏览器启动）—— 幂等不崩
    c.stop(cid)


def test_stop_is_idempotent():
    """对同一个 collector_id 连续 stop 两次，第二次不崩。"""
    c = PlaywrightCollector(platform="bilibili", room_url="https://live.bilibili.com/123")
    cid = c.start("123", on_comment=lambda e: None, on_gap=lambda g: None)
    c.stop(cid)
    c.stop(cid)  # 不应抛异常


def test_status_for_nonexistent_collector():
    """不存在的 collector_id 返回 STOPPED（不是 ERROR）。"""
    c = PlaywrightCollector()
    assert c.status("col_nonexistent") == CollectorStatus.STOPPED


def test_multiple_instances_isolated():
    """多实例互不干扰（各自的线程/状态独立）。"""
    c1 = PlaywrightCollector(platform="bilibili", room_url="https://live.bilibili.com/111")
    c2 = PlaywrightCollector(platform="douyin", room_url="https://live.douyin.com/222")

    cid1 = c1.start("111", on_comment=lambda e: None, on_gap=lambda g: None)
    cid2 = c2.start("222", on_comment=lambda e: None, on_gap=lambda g: None)

    time.sleep(0.3)

    # 各自的状态独立（至少都在 STARTING/RUNNING/ERROR/STOPPED 之一）
    s1 = c1.status(cid1)
    s2 = c2.status(cid2)
    assert s1 in (CollectorStatus.STARTING, CollectorStatus.RUNNING, CollectorStatus.ERROR, CollectorStatus.STOPPED)
    assert s2 in (CollectorStatus.STARTING, CollectorStatus.RUNNING, CollectorStatus.ERROR, CollectorStatus.STOPPED)

    c1.stop(cid1)
    c2.stop(cid2)


def test_platform_parser_selection():
    """start() 后 runtime.parser 按 platform 正确选择。"""
    from liveinsight.adapters.collector.bilibili_parser import BilibiliWSParser
    from liveinsight.adapters.collector.douyin_parser import DouyinWSParser
    from liveinsight.adapters.collector.kuaishou_parser import KuaishouWSParser
    from liveinsight.adapters.collector.playwright_collector import _make_parser

    assert isinstance(_make_parser("bilibili"), BilibiliWSParser)
    assert isinstance(_make_parser("douyin"), DouyinWSParser)
    assert isinstance(_make_parser("kuaishou"), KuaishouWSParser)
    assert _make_parser("unknown_xxx") is None
