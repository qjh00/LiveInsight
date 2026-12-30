"""0007：新增 recording_gaps 表（P1 真实采集空档记录）。

Revision ID: 0007_recording_gaps
Revises: 0006_drop_channel_tasks_fk
Create Date: 2026-12-12

背景：
  FR-COL-001 真实采集骨架（合规占位版）需要空档记录表——
  覆盖声明计算"采集空档总时长"的数据来源。
  FakeCollector 在空档发生时触发 RecordingGap 事件，
  CollectionAppService 将其持久化到本表。

表结构：
  gap_id (TEXT PK)              — "gap_" + uuid[:12]
  collector_id (TEXT NOT NULL)   — 关联采集实例
  session_id (TEXT FK→sessions)  — 关联场次
  gap_type (TEXT NOT NULL)       — DISCONNECTED/RATE_LIMITED/CAPTCHA/BLOCKED/MANUAL_STOP
  started_at (REAL NOT NULL)     — 空档开始（epoch 秒）
  ended_at (REAL NULL)           — 空档结束（NULL 表示仍在空档中）
  reason_detail (TEXT NULL)      — 可选详细原因（脱敏）

索引：
  ix_gaps_session_started (session_id, started_at) — 覆盖声明查询
  ix_gaps_collector (collector_id)                  — 单采集实例查询
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0007_recording_gaps"
down_revision: Union[str, None] = "0006_drop_channel_tasks_fk"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()

    # 幂等：检查是否已存在（某些测试场景可能自动建表）
    row = bind.execute(sa.text(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='recording_gaps'"
    )).fetchone()
    if row:
        return  # 表已存在，跳过

    from liveinsight.adapters.db import models
    models.recording_gaps.create(bind=bind, checkfirst=False)


def downgrade() -> None:
    bind = op.get_bind()
    op.drop_table("recording_gaps")
