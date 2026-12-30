"""迁移编程接口：启动时自动 upgrade head；测试用 downgrade/版本比对。

用 alembic.command + 编程式 Config，script_location 指向包内 alembic 目录，
与 CWD 无关，可编辑安装与未来打包都能找到迁移脚本。
"""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory

if TYPE_CHECKING:
    from liveinsight.config import Settings

_SCRIPT_DIR = Path(__file__).resolve().parent / "alembic"


def _make_config(settings: "Settings | None" = None) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(_SCRIPT_DIR))
    if settings is not None:
        cfg.set_main_option("sqlalchemy.url", f"sqlite:///{settings.db_path.as_posix()}")
    return cfg


def upgrade_to_head(settings: "Settings") -> None:
    """把数据库升级到最新迁移版本；幂等（已是最新时快速返回）。"""
    # 确保数据库父目录存在（空目录首次启动时 data/ 可能尚未创建）
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    command.upgrade(_make_config(settings), "head")


def downgrade_to_base(settings: "Settings") -> None:
    """回退到 base（仅测试环境用，不承诺生产回滚）。"""
    command.downgrade(_make_config(settings), "base")


def current_revision(settings: "Settings") -> str | None:
    """读取数据库当前记录的迁移版本（alembic_version）。"""
    import sqlalchemy as sa

    engine = sa.create_engine(f"sqlite:///{settings.db_path.as_posix()}")
    try:
        with engine.connect() as conn:
            ctx = MigrationContext.configure(conn)
            heads = ctx.get_current_heads()
        return heads[0] if heads else None
    finally:
        engine.dispose()


def get_heads() -> list[str]:
    """返回迁移脚本链的最新版本号列表（正常只有一个 head）。"""
    script = ScriptDirectory.from_config(_make_config(None))
    return script.get_heads()
