"""启动就绪检查（readiness check）：目录可写 / SQLite 可打开 / 迁移版本匹配。

任一检查失败则抛 AppError，应用拒绝启动，不进入半初始化状态。
迁移版本检查为可插拔钩子（Protocol）：DEV-01 用 NullMigrationCheck 占位，
DEV-02 接入 Alembic 后替换为真实的版本比对实现。
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from .errors import AppError


@dataclass
class CheckResult:
    name: str
    ok: bool
    detail: str


@runtime_checkable
class MigrationCheck(Protocol):
    def check(self) -> CheckResult: ...


class NullMigrationCheck:
    """DEV-01 占位：尚无迁移，视为通过。保留用于测试注入，不用于生产默认。"""

    def check(self) -> CheckResult:
        return CheckResult(
            "migration", True, "暂无迁移（DEV-02 接入 Alembic 后启用版本校验）"
        )


class AlembicMigrationCheck:
    """DEV-02 真实实现：比对数据库当前迁移版本与脚本链最新 head 是否一致。"""

    def __init__(self, settings: Any) -> None:
        self._settings = settings

    def check(self) -> CheckResult:
        try:
            from liveinsight.adapters.db import migrations

            current = migrations.current_revision(self._settings)
            heads = migrations.get_heads()
        except Exception as exc:  # noqa: BLE001 - 启动阶段需捕获所有迁移异常
            return CheckResult(
                "migration", False, f"迁移版本检查异常: {exc.__class__.__name__}: {exc}"
            )
        if not heads:
            return CheckResult("migration", False, "未找到迁移脚本（heads 为空）")
        if current != heads[0]:
            return CheckResult(
                "migration", False, f"迁移版本不匹配: 当前={current} 最新={heads[0]}"
            )
        return CheckResult("migration", True, f"迁移版本匹配: {current}")


_LABELS = {
    "dirs": "目录",
    "database": "数据库",
    "migration": "迁移",
    "migration_auto": "迁移",
}
_CODES = {
    "dirs": "STARTUP_DIR_NOT_WRITABLE",
    "database": "STARTUP_DB_UNAVAILABLE",
    "migration": "STARTUP_MIGRATION_MISMATCH",
    "migration_auto": "STARTUP_MIGRATION_FAILED",
}


def check_data_dirs_writable(settings: Any) -> CheckResult:
    """创建并验证 data/backup/logs 可写。"""
    for label, directory in (
        ("data", settings.data_dir),
        ("backup", settings.backup_dir),
        ("logs", settings.log_dir),
    ):
        try:
            directory.mkdir(parents=True, exist_ok=True)
            probe = directory / ".write_probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
        except OSError as exc:
            return CheckResult(
                "dirs",
                False,
                f"目录不可写或不可创建: {label}={directory} ({exc.__class__.__name__})",
            )
    return CheckResult("dirs", True, "data/backup/logs 均可写")


def check_sqlite_openable(settings: Any) -> CheckResult:
    """用标准库 sqlite3 验证数据库文件可打开（不依赖 SQLAlchemy/Alembic）。"""
    try:
        settings.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(settings.db_path))
        try:
            conn.execute("SELECT 1")
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001 - 启动阶段需捕获所有数据库异常
        return CheckResult(
            "database", False, f"数据库不可用: {exc.__class__.__name__}: {exc}"
        )
    return CheckResult("database", True, "SQLite 可打开")


def _auto_migrate(settings: Any) -> CheckResult:
    """启动时自动把数据库升级到最新迁移（空库首次启动会建库建表）。"""
    try:
        from liveinsight.adapters.db import migrations

        migrations.upgrade_to_head(settings)
    except Exception as exc:  # noqa: BLE001 - 启动阶段需捕获所有迁移异常
        return CheckResult(
            "migration_auto", False, f"自动迁移失败: {exc.__class__.__name__}: {exc}"
        )
    return CheckResult("migration_auto", True, "自动迁移到最新版本成功")


def run_startup_checks(
    settings: Any, migration_check: MigrationCheck | None = None
) -> list[CheckResult]:
    """执行全部启动就绪检查；任一失败则抛 AppError（含中文分类，便于用户理解）。"""
    results = [
        check_data_dirs_writable(settings),
        check_sqlite_openable(settings),
    ]
    # 前置通过才自动迁移；迁移通过才做版本校验（fail-closed，不半初始化）
    if all(r.ok for r in results):
        results.append(_auto_migrate(settings))
    if all(r.ok for r in results):
        results.append((migration_check or AlembicMigrationCheck(settings)).check())
    failed = [r for r in results if not r.ok]
    if failed:
        detail = "; ".join(
            f"{_LABELS.get(r.name, r.name)}({r.detail})" for r in failed
        )
        first = failed[0]
        raise AppError(
            _CODES.get(first.name, "STARTUP_CHECK_FAILED"),
            f"启动就绪检查未通过: {detail}",
            stage="startup",
            next_action="请检查配置、目录权限与数据库状态后重试",
            status_code=503,
        )
    return results
