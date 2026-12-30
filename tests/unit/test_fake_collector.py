"""FakeCollector 单元测试（FR-COL-001 骨架 RCL-02）。

覆盖：生命周期（start → on_comment → status → stop）、空档模拟、
      线程安全（多实例并发）、回调异常不崩采集、停止信号即时响应。
"""
from __future__ import annotations

import time

import pytest

from liveinsight.adapters.collector.fake_collector import (
    FakeCollector,
    create_fake_collector,
)
from liveinsight.ports.live_collector import CollectorStatus, GapType, RecordingGap


# ============================================================
# 基础生命周期
# ============================================================

class TestFakeCollector_BasicLifecycle:
    def test_start_returns_collector_id(self):
        fc = create_fake_collector(interval_ms=50, max_comments=3)
        cid = fc.start("room_1", on_comment=lambda e: None, on_gap=lambda g: None)
        assert cid.startswith("col_")
        # 立即返回后状态应该很快变成 RUNNING
        time.sleep(0.05)
        assert fc.status(cid) == CollectorStatus.RUNNING
        fc.stop(cid)

    def test_on_comment_callback_fires(self):
        received: list = []
        fc = FakeCollector(interval_ms=20, max_comments=5, gap_interval=0)
        cid = fc.start("room_1", on_comment=lambda e: received.append(e), on_gap=lambda g: None)
        # 等够评论产出
        time.sleep(0.3)
        fc.stop(cid)
        assert len(received) >= 3
        # CommentEvent 字段验证
        ev = received[0]
        assert ev.source == "mock_collect"
        assert ev.source_type == "live_comment"
        assert ev.channel_id == "room_1"
        assert ev.message_id.startswith(f"{cid}_msg_")

    def test_stop_is_idempotent(self):
        fc = FakeCollector(interval_ms=100, max_comments=10, gap_interval=0)
        cid = fc.start("room_1", on_comment=lambda e: None, on_gap=lambda g: None)
        time.sleep(0.1)
        fc.stop(cid)
        fc.stop(cid)  # 第二次 stop 应无异常
        assert fc.status(cid) == CollectorStatus.STOPPED

    def test_status_unknown_collector_returns_stopped(self):
        fc = FakeCollector()
        assert fc.status("col_nonexistxx") == CollectorStatus.STOPPED


# ============================================================
# 空档模拟
# ============================================================

class TestFakeCollector_GapSimulation:
    def test_gap_triggers_on_gap_callback(self):
        gaps: list[RecordingGap] = []
        fc = FakeCollector(
            interval_ms=20,
            gap_interval=3,           # 每 3 条触发一次空档
            gap_duration_sec=0.2,     # 空档 200ms（测试里不要太长）
            max_comments=10,
        )
        cid = fc.start("room_1", on_comment=lambda e: None, on_gap=lambda g: gaps.append(g))
        time.sleep(0.5)
        fc.stop(cid)
        assert len(gaps) >= 1
        g = gaps[0]
        assert g.collector_id == cid
        assert g.gap_type == GapType.DISCONNECTED
        assert g.ended_at is None  # FakeCollector 不回填 ended_at（应用层 close_gap 处理）

    def test_gap_status_gapped_then_running(self):
        """空档期间 status=GAPPED，空档结束后恢复 RUNNING。"""
        states_seen: set[CollectorStatus] = set()

        def _track_statuses(fc: FakeCollector, cid: str) -> None:
            for _ in range(30):
                states_seen.add(fc.status(cid))
                time.sleep(0.05)

        fc = FakeCollector(
            interval_ms=20,
            gap_interval=3,
            gap_duration_sec=0.3,
            max_comments=10,
        )
        cid = fc.start("room_1", on_comment=lambda e: None, on_gap=lambda g: None)
        _track_statuses(fc, cid)
        fc.stop(cid)
        assert CollectorStatus.GAPPED in states_seen
        assert CollectorStatus.RUNNING in states_seen

    def test_gap_disabled_when_zero(self):
        """gap_interval=0 时永不触发空档。"""
        gaps: list[RecordingGap] = []
        fc = FakeCollector(interval_ms=20, gap_interval=0, max_comments=10)
        cid = fc.start("room_1", on_comment=lambda e: None, on_gap=lambda g: gaps.append(g))
        time.sleep(0.3)
        fc.stop(cid)
        assert len(gaps) == 0


# ============================================================
# 线程安全
# ============================================================

class TestFakeCollector_ThreadSafety:
    def test_multiple_collectors_independent(self):
        """两个采集实例同时运行，互不干扰。"""
        received_a: list = []
        received_b: list = []

        fc = FakeCollector(interval_ms=20, max_comments=5, gap_interval=0)
        cid_a = fc.start("room_A", on_comment=lambda e: received_a.append(e), on_gap=lambda g: None)
        cid_b = fc.start("room_B", on_comment=lambda e: received_b.append(e), on_gap=lambda g: None)

        time.sleep(0.3)
        fc.stop(cid_a)
        fc.stop(cid_b)

        assert len(received_a) >= 3
        assert len(received_b) >= 3
        assert all(e.channel_id == "room_A" for e in received_a)
        assert all(e.channel_id == "room_B" for e in received_b)

    def test_stop_during_gap(self):
        """空档期间 stop 应立即响应，不等待空档结束。"""
        fc = FakeCollector(
            interval_ms=20,
            gap_interval=2,
            gap_duration_sec=2.0,  # 空档 2 秒
            max_comments=20,
        )
        cid = fc.start("room_1", on_comment=lambda e: None, on_gap=lambda g: None)
        # 等进入 GAPPED
        time.sleep(0.15)
        start = time.time()
        fc.stop(cid)
        elapsed = time.time() - start
        assert elapsed < 0.5  # 远小于 gap_duration_sec 的 2 秒
        assert fc.status(cid) == CollectorStatus.STOPPED


# ============================================================
# 回调异常不崩采集
# ============================================================

class TestFakeCollector_CallbackError:
    def test_on_comment_exception_marks_error(self):
        """on_comment 回调抛异常 → 采集器进入 ERROR 状态并停止产出。"""
        call_count = [0]

        def _bad_callback(e):
            call_count[0] += 1
            if call_count[0] >= 2:
                raise RuntimeError("模拟回调异常")

        fc = FakeCollector(interval_ms=20, max_comments=10, gap_interval=0)
        cid = fc.start("room_1", on_comment=_bad_callback, on_gap=lambda g: None)
        time.sleep(0.3)
        # ERROR 或 STOPPED 都可以（异常后线程退出）
        assert fc.status(cid) in (CollectorStatus.ERROR, CollectorStatus.STOPPED)
        fc.stop(cid)
