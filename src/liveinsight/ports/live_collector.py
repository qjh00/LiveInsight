"""LiveCollector 端口契约（Ports，架构 §8.5）。

P1 真实采集骨架（FR-COL-001）的输入适配器端口：
- LiveCollector Protocol：采集器的统一接口，未来任何真实实现（playwright、第三方 API 等）都必须遵守
- CollectorStatus：采集器生命周期状态枚举
- RecordingGap：采集中断事件 dataclass（同时在 ports 和 RCL-03 的 db 表中建模）

当前只有 FakeCollector 实现（用于骨架验证和集成测试）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Protocol, runtime_checkable


class CollectorStatus(str, Enum):
    """采集器生命周期状态。"""

    STARTING = "starting"       # 启动中（线程/连接尚未就绪）
    RUNNING = "running"         # 正常产出评论
    GAPPED = "gapped"           # 采集中断（暂时空档，如网络波动/风控拦截）
    STOPPED = "stopped"         # 已停止（正常结束）
    ERROR = "error"             # 不可恢复错误（协议变更/平台封号等）


class GapType(str, Enum):
    """空档事件类型。"""

    DISCONNECTED = "DISCONNECTED"   # WebSocket 断开 / 网络中断
    RATE_LIMITED = "RATE_LIMITED"   # 平台限流
    CAPTCHA = "CAPTCHA"             # 平台要求验证码/滑块
    BLOCKED = "BLOCKED"             # 平台封禁
    MANUAL_STOP = "MANUAL_STOP"     # 用户手动停止


@dataclass
class RecordingGap:
    """采集中断事件（空档）。

    采集器触发空档时调用 on_gap 回调，应用层持久化到 recording_gaps 表，
    覆盖声明（架构 §5.3）通过查询这张表计算"采集空档总时长"。
    """

    collector_id: str
    gap_type: GapType
    started_at: float
    ended_at: float | None = None
    reason_detail: str | None = None


# 回调类型定义
OnComment = Callable[..., None]  # 接收 CommentEvent（为避免循环导入用 ... 占位）
OnGap = Callable[[RecordingGap], None]


@runtime_checkable
class LiveCollector(Protocol):
    """采集器端口契约。

    生命周期：start(room_id, on_comment, on_gap) → 返回 collector_id
              → 后台线程产出评论（on_comment 回调）/空档（on_gap 回调）
              → status(collector_id) 查状态
              → stop(collector_id) 停止

    线程安全要求：start / stop / status 可以并发调用。
    """

    def start(
        self,
        room_id: str,
        *,
        on_comment: OnComment,
        on_gap: OnGap,
    ) -> str:
        """启动采集，立即返回 collector_id（UUID 格式）。采集在后台进行。"""
        ...

    def stop(self, collector_id: str) -> None:
        """停止指定采集实例。已停止的实例调用 stop 应幂等无副作用。"""
        ...

    def status(self, collector_id: str) -> CollectorStatus:
        """查询指定采集实例的当前状态。"""
        ...
