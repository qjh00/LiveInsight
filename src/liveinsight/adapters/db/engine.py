"""SQLAlchemy 引擎工厂：统一设置 SQLite PRAGMA（WAL / busy_timeout / foreign_keys）。

TS-03 理由 4：单进程单写者，WAL 允许读写并发；写锁等待用 busy_timeout 避免立即失败。
"""
from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.engine import Engine

if TYPE_CHECKING:
    from liveinsight.config import Settings


def _sqlite_url(db_path) -> str:
    # Windows 绝对路径需正斜杠：sqlite:///E:/path/to.db
    return f"sqlite:///{db_path.as_posix()}"


def create_engine(settings: "Settings") -> Engine:
    """为给定配置创建 SQLAlchemy 引擎（非单例，调用方按需持有/关闭）。"""
    engine = sa.create_engine(_sqlite_url(settings.db_path), future=True)

    @event.listens_for(engine, "connect")
    def _set_pragmas(dbapi_connection, _):  # noqa: ANN001
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA busy_timeout=5000")
            cursor.execute("PRAGMA foreign_keys=ON")
        finally:
            cursor.close()

    return engine
