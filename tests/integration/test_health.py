"""健康检查与启动失败集成测试。"""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from liveinsight.app import create_app
from liveinsight.config import Settings
from liveinsight.errors import AppError
from liveinsight.runtime import CheckResult


def _make_settings(project_root: Path, **overrides) -> Settings:
    base = dict(
        project_root=project_root,
        env="test",
        log_level="WARNING",
        host="127.0.0.1",
        port=8765,
    )
    base.update(overrides)
    return Settings(_env_file=None, **base)


def test_health_returns_readable_status_without_model(settings):
    app = create_app(settings)
    body = TestClient(app).get("/health").json()
    assert body["model"]["configured"] is False
    assert body["database"]["status"] == "ok"
    assert isinstance(body["checks"], list)
    # 响应中不含任何密钥片段
    assert "sk-" not in TestClient(app).get("/health").text


def test_data_backup_log_dirs_auto_created(settings):
    create_app(settings)
    assert settings.data_dir.exists()
    assert settings.backup_dir.exists()
    assert settings.log_dir.exists()


def test_health_shows_model_configured_without_leaking_key(tmp_project, monkeypatch):
    monkeypatch.setenv("MODEL_API_KEY", "sk-test-0001")
    monkeypatch.setenv("MODEL_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setenv("MODEL_NAME", "deepseek-test")
    monkeypatch.delenv("LIVEINSIGHT_PORT", raising=False)
    s = _make_settings(tmp_project)
    app = create_app(s)
    r = TestClient(app).get("/health")
    body = r.json()
    assert body["model"]["configured"] is True
    assert body["model"]["model"] == "deepseek-test"
    assert "sk-test-0001" not in r.text


def test_non_loopback_host_rejected(tmp_project):
    s = _make_settings(tmp_project, host="0.0.0.0")
    with pytest.raises(AppError) as exc:
        create_app(s)
    assert exc.value.code == "STARTUP_NON_LOOPBACK_FORBIDDEN"


class _FailingMigrationCheck:
    def check(self) -> CheckResult:
        return CheckResult("migration", False, "版本不匹配: 数据库=1, 期望=2")


def test_startup_rejects_on_migration_mismatch(settings):
    with pytest.raises(AppError) as exc:
        create_app(settings, migration_check=_FailingMigrationCheck())
    assert "迁移" in exc.value.message
    # 不进入半初始化：没有 app 对象可用
    with pytest.raises(AppError):
        create_app(settings, migration_check=_FailingMigrationCheck())


def test_startup_rejects_on_unwritable_dir(tmp_path):
    blocker = tmp_path / "blocker.txt"
    blocker.write_text("x", encoding="utf-8")
    s = _make_settings(tmp_path, data_dir=blocker / "sub")
    with pytest.raises(AppError) as exc:
        create_app(s)
    assert "目录" in exc.value.message


def test_startup_rejects_when_database_unavailable(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    # db_path 指向一个已存在的目录 -> sqlite 无法作为文件打开
    s = _make_settings(tmp_path, db_path=data)
    with pytest.raises(AppError) as exc:
        create_app(s)
    assert "数据库" in exc.value.message


def test_unhandled_exception_returns_safe_error(settings):
    """未知异常不应泄露堆栈，返回统一错误结构。"""
    app = create_app(settings)

    @app.get("/boom")
    def _boom():
        raise RuntimeError("secret-stack-trace-xyz")

    r = TestClient(app, raise_server_exceptions=False).get("/boom")
    assert r.status_code == 500
    body = r.json()
    assert "code" in body
    assert "secret-stack-trace-xyz" not in r.text
