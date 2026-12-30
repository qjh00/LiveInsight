"""FakeCollector：采集器端口的假实现。

用于骨架验证和集成测试，硬编码产出模拟评论流。
不访问任何外部网络、不连接任何真实平台。

行为：
  - start 后启动一个守护线程，每 interval_ms 产出一条模拟 CommentEvent
  - 每 gap_interval 条评论后，模拟一次 10 秒空档（先 on_gap + 状态变 GAPPED，
    10 秒后状态恢复 RUNNING）
  - stop 后线程安全退出，不丢已产出的评论
  - 线程安全：start/stop/status 可以并发调用
"""
from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable

from liveinsight.domain.models import CommentEvent
from liveinsight.ports.live_collector import (
    CollectorStatus,
    GapType,
    LiveCollector,
    RecordingGap,
)


def _new_collector_id() -> str:
    return f"col_{uuid.uuid4().hex[:12]}"


def _build_mock_comment(
    *,
    collector_id: str,
    room_id: str,
    idx: int,
    base_ts: float,
) -> CommentEvent:
    """构造一条假评论——复用 CommentEvent 统一模型，source 标为 mock_collect。"""
    ts = base_ts + idx * 5  # 每条间隔 5 秒
    content = f"Mock 评论 #{idx}：直播 {idx % 3} 号商品多少钱？"
    return CommentEvent(
        source="mock_collect",
        source_type="live_comment",
        channel_id=room_id,
        author_name=f"Mock观众_{idx % 10:03d}",
        content=content,
        occurred_at=ts,
        message_id=f"{collector_id}_msg_{idx}",
        author_id=f"mock_user_{idx % 10:03d}",
        metadata={"mock_collector_id": collector_id},
    )


@dataclass
class _CollectorRuntime:
    """单个采集实例的运行时状态（内部用，不对外暴露）。"""
    collector_id: str
    room_id: str
    on_comment: Callable
    on_gap: Callable
    thread: threading.Thread | None = None
    status: CollectorStatus = CollectorStatus.STOPPED
    stop_event: threading.Event = field(default_factory=threading.Event)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def set_status(self, s: CollectorStatus) -> None:
        with self.lock:
            self.status = s

    def get_status(self) -> CollectorStatus:
        with self.lock:
            return self.status


class FakeCollector:
    """采集器假实现。线程安全，可并发调用 start/stop/status。"""

    def __init__(
        self,
        *,
        interval_ms: int = 100,       # 两条评论间隔（毫秒）
        gap_interval: int = 50,      # 每 N 条评论触发 1 次空档（设 0 则永不空档）
        gap_duration_sec: float = 10.0,  # 空档持续时间
        max_comments: int | None = None,  # 最大产出条数（None=无限直到 stop）
    ) -> None:
        self._interval_ms = interval_ms
        self._gap_interval = gap_interval
        self._gap_duration = gap_duration_sec
        self._max_comments = max_comments
        self._instances: dict[str, _CollectorRuntime] = {}
        self._instances_lock = threading.Lock()

    # ------------------------------------------------------------------ Protocol 实现

    def start(
        self,
        room_id: str,
        *,
        on_comment: Callable,
        on_gap: Callable,
        collector_id: str | None = None,
    ) -> str:
        cid = collector_id or _new_collector_id()
        runtime = _CollectorRuntime(
            collector_id=cid,
            room_id=room_id,
            on_comment=on_comment,
            on_gap=on_gap,
        )
        with self._instances_lock:
            self._instances[cid] = runtime

        runtime.set_status(CollectorStatus.STARTING)
        runtime.thread = threading.Thread(
            target=self._run_loop,
            args=(runtime,),
            daemon=True,
            name=f"FakeCollector-{cid}",
        )
        runtime.thread.start()
        return cid

    def stop(self, collector_id: str) -> None:
        with self._instances_lock:
            runtime = self._instances.get(collector_id)
        if runtime is None:
            return  # 已不存在（从未启动或已停止清理），幂等无副作用

        runtime.stop_event.set()
        if runtime.thread is not None:
            runtime.thread.join(timeout=5.0)
        runtime.set_status(CollectorStatus.STOPPED)

        # 清理字典条目，让 active_count() 正确返回当前活跃数
        with self._instances_lock:
            self._instances.pop(collector_id, None)

    def status(self, collector_id: str) -> CollectorStatus:
        with self._instances_lock:
            runtime = self._instances.get(collector_id)
        if runtime is None:
            return CollectorStatus.STOPPED  # 不存在视为已停止
        return runtime.get_status()

    # ------------------------------------------------------------------ 内部

    def _run_loop(self, runtime: _CollectorRuntime) -> None:
        runtime.set_status(CollectorStatus.RUNNING)
        base_ts = time.time() - 100  # 让时间戳有历史值（避免 future timestamps）
        idx = 0

        try:
            while not runtime.stop_event.is_set():
                # 空档检查
                if self._gap_interval > 0 and idx > 0 and idx % self._gap_interval == 0:
                    self._simulate_gap(runtime, idx)
                    # 空档结束后继续
                    if runtime.stop_event.is_set():
                        break

                # 产出评论
                comment = _build_mock_comment(
                    collector_id=runtime.collector_id,
                    room_id=runtime.room_id,
                    idx=idx,
                    base_ts=base_ts,
                )
                try:
                    runtime.on_comment(comment)
                except Exception:  # noqa: BLE001 - 回调抛异常时采集不崩溃
                    runtime.set_status(CollectorStatus.ERROR)
                    break

                idx += 1
                if self._max_comments is not None and idx >= self._max_comments:
                    break

                runtime.stop_event.wait(self._interval_ms / 1000.0)
        finally:
            runtime.set_status(CollectorStatus.STOPPED)

    def _simulate_gap(self, runtime: _CollectorRuntime, idx: int) -> None:
        """模拟一次空档：发 on_gap → 状态变 GAPPED → 等 gap_duration_sec → 状态恢复。"""
        started_at = time.time()
        gap = RecordingGap(
            collector_id=runtime.collector_id,
            gap_type=GapType.DISCONNECTED,
            started_at=started_at,
            reason_detail=f"FakeCollector 模拟空档（第 {idx} 条触发）",
        )
        try:
            runtime.on_gap(gap)
        except Exception:  # noqa: BLE001 - 回调异常不影响采集循环
            pass

        runtime.set_status(CollectorStatus.GAPPED)
        # 等空档时间，但要响应 stop_event
        end_wait = time.time() + self._gap_duration
        while time.time() < end_wait and not runtime.stop_event.is_set():
            runtime.stop_event.wait(min(0.5, end_wait - time.time()))

        if runtime.stop_event.is_set():
            return  # 停止信号，不恢复
        runtime.set_status(CollectorStatus.RUNNING)

        # 回填 ended_at（通过一个补充 gap 事件表示关闭——或让应用层自己处理）
        # 这里设计为：空档的 ended_at 由应用层在 close_gap 时填充，FakeCollector 不负责


# ------------------------------------------------------------------ 便捷工厂

def create_fake_collector(**kwargs) -> LiveCollector:
    """依赖注入入口：返回一个 FakeCollector 实例（实现了 LiveCollector Protocol）。"""
    return FakeCollector(**kwargs)
