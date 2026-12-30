"""0006：重建 channel_tasks 表（去掉 run_id 的 ForeignKey 约束）。

Revision ID: 0006_drop_channel_tasks_fk
Revises: 0005_compare_tables
Create Date: 2026-12-11

背景：
  DEV-29 建 channel_tasks 时 run_id = ForeignKey("runs.run_id")，
  是合理的（只有 run_id 这一种任务号）。
  DEV-32 引入 compare_run_id 后，同一个 run_id 字段要同时存两种任务号，
  FK 约束成了障碍——compare_run_id 不在 runs 表里，FK 拒写。
  models.py 已在 T10 去掉 FK（保留 Index("ix_channel_tasks_run", "run_id")），
  但老库还在 FK 约束，本迁移用 SQLite 重建表的方式彻底生效。

SQLite 限制：不支持 ALTER TABLE DROP CONSTRAINT / ALTER COLUMN，
所以用"备份→重建→回迁→清理"四步模式，保留已有数据。
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0006_drop_channel_tasks_fk"
down_revision: Union[str, None] = "0005_compare_tables"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()

    # 幂等恢复：上次可能中断在 rename 之后（channel_tasks 已变成 _channel_tasks_old）
    row = bind.execute(sa.text(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='_channel_tasks_old'"
    )).fetchone()
    if row:
        op.execute("ALTER TABLE _channel_tasks_old RENAME TO channel_tasks")

    # 1) 把旧表（带 FK）rename 为临时表
    op.execute("ALTER TABLE channel_tasks RENAME TO _channel_tasks_old")
    # 2) SQLite index 名全局唯一——旧表的 index 也得删，不然新表 create 会撞名
    for idx_name in ("ix_channel_tasks_run", "uq_channel_tasks_platform_event"):
        op.execute(f"DROP INDEX IF EXISTS {idx_name}")
    # 3) 按新 models.py 定义重建（不带 FK）
    from liveinsight.adapters.db import models
    models.channel_tasks.create(bind=bind, checkfirst=False)
    # 4) 数据回迁（列结构不变，只是 FK 没了）
    op.execute("INSERT INTO channel_tasks SELECT * FROM _channel_tasks_old")
    # 5) 清理旧表
    op.execute("DROP TABLE _channel_tasks_old")


def downgrade() -> None:
    """降级：移除 0006 的无 FK channel_tasks，恢复到 0005 状态。

    降级场景极少（线上基本不会往回滚），这里做最小实现：
    直接按带 FK 的结构重建 channel_tasks。
    用全局 models.metadata 确保 ForeignKey("runs.run_id") 能解析到 target。
    """
    bind = op.get_bind()

    # 用 models.metadata（包含所有表定义），确保 FK 能解析
    from liveinsight.adapters.db import models

    # 先把当前（不带 FK）的 channel_tasks 数据存起来
    op.execute("ALTER TABLE channel_tasks RENAME TO _channel_tasks_new")
    for idx_name in ("ix_channel_tasks_run", "uq_channel_tasks_platform_event"):
        op.execute(f"DROP INDEX IF EXISTS {idx_name}")

    # 临时定义带 FK 的表（结构与 0002 原版一致，只多了 run_id 的 FK）
    # extend_existing=True：覆盖 models.metadata 里已有的无 FK 版本
    old_t = sa.Table(
        "channel_tasks", models.metadata,
        sa.Column("channel_task_id", sa.Text, primary_key=True),
        sa.Column("platform", sa.Text, nullable=False),
        sa.Column("org_id", sa.Text, nullable=True),
        sa.Column("chat_id", sa.Text, nullable=False),
        sa.Column("user_id", sa.Text, nullable=False),
        sa.Column("event_id", sa.Text, nullable=False),
        sa.Column("run_id", sa.Text, sa.ForeignKey("runs.run_id"), nullable=False),
        sa.Column("reply_status", sa.Text, nullable=False, server_default="pending"),
        sa.Column("reply_error_masked", sa.Text, nullable=True),
        sa.Column("created_at", sa.Float, nullable=False),
        sa.Column("updated_at", sa.Float, nullable=False),
        extend_existing=True,
    )
    old_t.create(bind=bind)
    op.execute("INSERT INTO channel_tasks SELECT * FROM _channel_tasks_new")
    op.execute("DROP TABLE _channel_tasks_new")
