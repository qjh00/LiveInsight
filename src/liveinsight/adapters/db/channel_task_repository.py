"""渠道任务关联仓储（channel_tasks 表读写，DEV-29 REQ-29-01）。

记录"渠道事件 ↔ 业务任务 ↔ 回复位置"的关联、事件去重与回复状态；
不复制分析结果（结果单一事实源在 runs/conclusions）。

并发纪律：create 撞 (platform, event_id) 唯一约束时抛 IntegrityError，
由 TaskService 回读既有记录兜底，保证重放事件不产生重复任务。
"""
from __future__ import annotations

import time

from sqlalchemy import Engine, select, update

from liveinsight.adapters.db.models import channel_tasks


class SqlChannelTaskRepository:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def create(self, record: dict) -> str:
        """写入关联记录；channel_task_id/run_id/事件字段由调用方提供。"""
        row = dict(record)
        now = time.time()
        row.setdefault("reply_status", "pending")
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        with self._engine.begin() as conn:
            conn.execute(channel_tasks.insert().values(**row))
        return row["channel_task_id"]

    def get_by_event(self, platform: str, event_id: str) -> dict | None:
        with self._engine.connect() as conn:
            row = conn.execute(
                select(channel_tasks).where(
                    channel_tasks.c.platform == platform,
                    channel_tasks.c.event_id == event_id,
                )
            ).first()
            return dict(row._mapping) if row is not None else None

    def get_by_run(self, run_id: str) -> dict | None:
        with self._engine.connect() as conn:
            row = conn.execute(
                select(channel_tasks).where(channel_tasks.c.run_id == run_id)
            ).first()
            return dict(row._mapping) if row is not None else None

    def update_reply(
        self, run_id: str, reply_status: str, error_masked: str | None = None
    ) -> None:
        """更新回复状态账本：replied（已回发）/ failed（回发失败，保留结果可重发）。"""
        with self._engine.begin() as conn:
            conn.execute(
                update(channel_tasks)
                .where(channel_tasks.c.run_id == run_id)
                .values(
                    reply_status=reply_status,
                    reply_error_masked=error_masked,
                    updated_at=time.time(),
                )
            )
