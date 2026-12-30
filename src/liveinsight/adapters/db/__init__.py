"""SQLite 适配器：引擎、schema 元数据、迁移、仓储实现。"""
from liveinsight.adapters.db.engine import create_engine
from liveinsight.adapters.db.models import metadata

__all__ = ["create_engine", "metadata"]
