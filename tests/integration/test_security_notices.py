"""V1.0-R2 安全补强测试（SEC-004 / SEC-007 界面化）。

SEC-004：配置外部模型时，界面首次使用前明确说明数据外发范围（仅分析所需最小文本）。
SEC-007：删除响应附保留声明——未随删除清除的备份/日志的位置、保留原因、计数。
"""
from __future__ import annotations

import time
import uuid

import pytest
import sqlalchemy as sa
from sqlalchemy.pool import StaticPool

from fastapi import FastAPI
from fastapi.testclient import TestClient

from liveinsight.adapters.db import models as dbm
from liveinsight.adapters.db.deletion_repository import SqlDeletionAuditRepository
from liveinsight.adapters.db.repositories import (
    SqlCommentRepository,
    SqlCitationRepository,
    SqlConclusionRepository,
    SqlImportBatchRepository,
    SqlImportRejectionRepository,
    SqlReportRepository,
    SqlRunRepository,
    SqlSnapshotRepository,
    SqlSessionRepository,
)
from liveinsight.adapters.db.run_chunk_repository import SqlRunChunkRepository
from liveinsight.application.data_management import DataManagementService
from liveinsight.api.routes_data import router as data_router


# ============================================================
# SEC-004：数据外发首次使用提示（分析工作台页面）
# ============================================================

class TestSec004EgressNotice:
    def test_page_shows_egress_notice_when_external_model_configured(self, tmp_project, monkeypatch):
        """已配置外部模型 → 页面含数据外发说明（范围=仅分析所需最小文本）。"""
        monkeypatch.delenv("LIVEINSIGHT_FORCE_FAKE", raising=False)  # 放行走真实网关
        monkeypatch.setenv("MODEL_API_KEY", "sk-test-0001")
        monkeypatch.setenv("MODEL_BASE_URL", "https://example.invalid/v1")
        monkeypatch.setenv("MODEL_NAME", "qwen-test")
        monkeypatch.delenv("LIVEINSIGHT_PORT", raising=False)
        from liveinsight.app import create_app
        from liveinsight.config import Settings
        s = Settings(_env_file=None, project_root=tmp_project, env="test", log_level="WARNING")
        app = create_app(s)
        html = TestClient(app).get("/analysis").text

        assert "数据外发" in html, "配置外部模型时页面必须展示数据外发说明"
        assert "仅分析所需最小文本" in html, "外发范围说明必须明确'仅分析所需最小文本'"
        # 首次提交前确认（localStorage 标记 + confirm）必须在页面脚本中
        assert "egress_ack" in html, "页面必须含首次外发确认逻辑标记"
        assert "confirm(" in html, "首次分析提交前必须有确认交互"

    def test_page_shows_local_notice_when_not_configured(self, tmp_project):
        """未配置模型（Fake 假模型）→ 明确'数据不出本机'，不出现外发确认。"""
        from liveinsight.app import create_app
        from liveinsight.config import Settings
        s = Settings(_env_file=None, project_root=tmp_project, env="test", log_level="WARNING")
        app = create_app(s)
        html = TestClient(app).get("/analysis").text

        assert "数据不出本机" in html, "假模型模式必须声明数据不出本机"
        assert "数据外发" not in html, "未配置外部模型时不应出现外发提示"

    def test_egress_notice_contains_model_name_and_no_key(self, tmp_project, monkeypatch):
        """提示含模型名便于识别外发对象；绝不含密钥。"""
        monkeypatch.delenv("LIVEINSIGHT_FORCE_FAKE", raising=False)  # 放行走真实网关
        monkeypatch.setenv("MODEL_API_KEY", "sk-test-0001")
        monkeypatch.setenv("MODEL_BASE_URL", "https://example.invalid/v1")
        monkeypatch.setenv("MODEL_NAME", "qwen-test")
        monkeypatch.delenv("LIVEINSIGHT_PORT", raising=False)
        from liveinsight.app import create_app
        from liveinsight.config import Settings
        s = Settings(_env_file=None, project_root=tmp_project, env="test", log_level="WARNING")
        app = create_app(s)
        html = TestClient(app).get("/analysis").text

        assert "qwen-test" in html
        assert "sk-test-0001" not in html


# ============================================================
# SEC-007：删除保留声明（backup/ 与 logs/ 位置 + 保留原因）
# ============================================================

def _make_svc(engine, backup_dir, log_dir) -> DataManagementService:
    return DataManagementService(
        engine=engine,
        session_repo=SqlSessionRepository(engine),
        comment_repo=SqlCommentRepository(engine),
        batch_repo=SqlImportBatchRepository(engine),
        rejection_repo=SqlImportRejectionRepository(engine),
        run_repo=SqlRunRepository(engine),
        chunk_repo=SqlRunChunkRepository(engine),
        snap_repo=SqlSnapshotRepository(engine),
        conclusion_repo=SqlConclusionRepository(engine),
        citation_repo=SqlCitationRepository(engine),
        report_repo=SqlReportRepository(engine),
        audit_repo=SqlDeletionAuditRepository(engine),
        backup_dir=backup_dir,
        log_dir=log_dir,
    )


@pytest.fixture()
def svc_env(tmp_path):
    engine = sa.create_engine(
        "sqlite://",
        echo=False,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    dbm.metadata.create_all(engine)
    backup_dir = tmp_path / "backup"
    log_dir = tmp_path / "logs"
    backup_dir.mkdir()
    log_dir.mkdir()
    (backup_dir / "b1.zip").write_bytes(b"x")
    (backup_dir / "b2.zip").write_bytes(b"x")
    (log_dir / "app.log").write_text("log", encoding="utf-8")

    with engine.begin() as conn:
        sid = f"S_{uuid.uuid4().hex[:6]}"
        now = time.time()
        conn.execute(dbm.sessions.insert().values(
            session_id=sid, name="t",
            started_at=now, created_at=now, updated_at=now,
        ))
    return engine, backup_dir, log_dir, sid


class TestSec007RetentionNotice:
    def test_preview_delete_includes_retention_notice(self, svc_env):
        engine, backup_dir, log_dir, sid = svc_env
        svc = _make_svc(engine, backup_dir, log_dir)
        preview = svc.preview_delete(scope="session", session_id=sid)

        notice = preview.get("retention_notice")
        assert notice is not None, "preview 必须附保留声明"
        paths = [it["path"] for it in notice["items"]]
        assert str(backup_dir) in paths, "保留声明必须列 backup/ 位置"
        assert str(log_dir) in paths, "保留声明必须列 logs/ 位置"
        for item in notice["items"]:
            assert item["reason"], "每个保留项必须有保留原因"
            assert isinstance(item["file_count"], int)
        assert notice["items"][0]["file_count"] >= 1

    def test_execute_delete_includes_retention_notice(self, svc_env):
        engine, backup_dir, log_dir, sid = svc_env
        svc = _make_svc(engine, backup_dir, log_dir)
        result = svc.execute_delete(scope="session", session_id=sid, confirm=True)

        notice = result.get("retention_notice")
        assert notice is not None, "删除完成响应必须附保留声明"
        text = notice["message"]
        assert "未随本次删除清除" in text, "声明必须明确这些数据未被删除"
        paths = [it["path"] for it in notice["items"]]
        assert str(backup_dir) in paths and str(log_dir) in paths
        # 文件计数反映真实目录状态（backup 2 个、logs 1 个）
        counts = {it["path"]: it["file_count"] for it in notice["items"]}
        assert counts[str(backup_dir)] == 2
        assert counts[str(log_dir)] == 1

    def test_retention_notice_survives_delete_all(self, svc_env):
        """scope=all 删除后 backup/logs 文件仍在磁盘，声明须与实际一致。"""
        engine, backup_dir, log_dir, sid = svc_env
        svc = _make_svc(engine, backup_dir, log_dir)
        result = svc.execute_delete(scope="all", confirm=True)

        notice = result["retention_notice"]
        counts = {it["path"]: it["file_count"] for it in notice["items"]}
        assert counts[str(backup_dir)] == 2, "删除不得动 backup/ 文件"
        assert counts[str(log_dir)] == 1, "删除不得动 logs/ 文件"
        assert backup_dir.exists() and log_dir.exists()
