"""DEV-18 数据删除集成测试。"""
from __future__ import annotations

import os
import tempfile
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
from liveinsight.domain.models import Run, Snapshot


@pytest.fixture()
def engine():
    e = sa.create_engine(
        "sqlite://",
        echo=False,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    dbm.metadata.create_all(e)
    return e


@pytest.fixture()
def make_svc(engine):
    def _build():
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
        )
    return _build


@pytest.fixture()
def app_and_client(engine, make_svc):
    app = FastAPI()
    app.include_router(data_router)
    app.state.data_management_service = make_svc()
    app.state.engine = engine
    return app, TestClient(app)


# ---------- 造数辅助 ----------

def _make_session(engine, sid=None):
    sid = sid or f"S_{uuid.uuid4().hex[:6]}"
    now = time.time()
    with engine.begin() as conn:
        conn.execute(dbm.sessions.insert().values(
            session_id=sid, name=f"Session {sid}",
            platform="douyin", created_at=now, updated_at=now,
        ))
    return sid


def _make_import_batch(engine, session_id, batch_id=None, total=20, accepted=18, rejected=2):
    batch_id = batch_id or f"batch_{uuid.uuid4().hex[:6]}"
    with engine.begin() as conn:
        conn.execute(dbm.import_batches.insert().values(
            batch_id=batch_id, session_id=session_id, source_type="mock",
            total_rows=total, accepted_rows=accepted, rejected_rows=rejected,
            status="completed", imported_at=time.time(),
        ))
    return batch_id


def _make_comments(engine, session_id, batch_id, n=5):
    rows = []
    now = time.time()
    for i in range(n):
        rows.append({
            "comment_id": f"c_{uuid.uuid4().hex[:10]}",
            "session_id": session_id, "batch_id": batch_id,
            "source": "mock", "source_type": "live_comment",
            "channel_id": "room_1", "message_id": f"msg_{i}",
            "author_id": f"a_{i}", "author_name": f"用户{i}",
            "author_name_masked": f"用*{i}",
            "content": f"评论{i}内容", "content_norm": f"评论{i}内容",
            "occurred_at": now + i, "dedup_key": f"dedup_{session_id}_{i}",
            "created_at": now,
        })
    with engine.begin() as conn:
        conn.execute(dbm.comments.insert(), rows)
    return rows


def _make_run(engine, session_id, run_id=None, snapshot_id=None, status="succeeded"):
    rid = run_id or f"run_{uuid.uuid4().hex[:8]}"
    sid = snapshot_id or f"snap_{uuid.uuid4().hex[:8]}"
    run = Run(
        run_id=rid, session_id=session_id, run_type="theme",
        status=status, started_at=time.time(),
        prompt_id="prompt_theme.v1", prompt_version="v1",
        model_id="fake-default", snapshot_id=sid, chunk_count=2,
        total_in_range=18, analyzed_count=17,
    )
    SqlRunRepository(engine).create(run)
    # chunks
    SqlRunChunkRepository(engine).create_many(rid, [
        {"run_id": rid, "chunk_no": 1, "from_at": 0.0, "to_at": 1000.0, "comment_count": 9},
        {"run_id": rid, "chunk_no": 2, "from_at": 1000.0, "to_at": 2000.0, "comment_count": 8},
    ])
    # snapshot（必须建表）
    snap = Snapshot(
        snapshot_id=sid, session_id=session_id, run_id=rid,
        total_in_range=18, analyzed_count=17, truncated=1, sampling_policy="full",
        coverage_json='{"comment_count":17}', payload_sha256="snap" + rid[-6:],
        created_at=time.time(),
    )
    SqlSnapshotRepository(engine).create(snap, comments=[])
    return rid, sid


def _make_conclusion_and_citation(engine, run_id, snapshot_id):
    from liveinsight.adapters.db.repositories import SqlConclusionRepository, SqlCitationRepository
    cr = SqlConclusionRepository(engine)
    ctr = SqlCitationRepository(engine)
    cr.create({
        "conclusion_id": f"cc_{uuid.uuid4().hex[:8]}",
        "run_id": run_id, "snapshot_id": snapshot_id,
        "type": "theme", "ordinal": 1,
        "title": "主题一", "summary": "主题摘要",
        "salience": "high", "evidence_status": "has_evidence",
    })
    # citation 通过 conclusion_id → run_id 关联（SQL 间接删）


def _make_report_file(engine, run_id, report_id=None):
    rid = report_id or f"rep_{uuid.uuid4().hex[:8]}"
    tmpf = tempfile.NamedTemporaryFile(suffix=".html", delete=False)
    tmpf.write("<html>test</html>".encode())
    tmpf.close()
    SqlReportRepository(engine).create({
        "report_id": rid, "run_id": run_id, "snapshot_id": "snap_placeholder",
        "format": "html", "file_path": tmpf.name,
        "file_sha256": "r" * 64, "data_source_type": "db_only",
        "contains_masked_pii": 0, "created_at": time.time(),
    })
    return tmpf.name


# ================================================================
# Tests
# ================================================================

class TestPreviewDelete:

    def test_preview_session_counts(self, engine, app_and_client):
        _, client = app_and_client
        sid = _make_session(engine)
        bid = _make_import_batch(engine, sid, total=10, accepted=8, rejected=2)
        _make_comments(engine, sid, bid, n=5)
        rid, _ = _make_run(engine, sid)

        r = client.post("/api/v1/data/preview", params={"scope": "session", "session_id": sid})
        assert r.status_code == 200
        data = r.json()
        assert data["scope"] == "session"
        assert data["counts"]["import_batches"] == 1
        assert data["counts"]["comments"] == 5
        assert data["counts"]["runs"] == 1
        assert data["counts"]["run_chunks"] == 2
        assert data["counts"]["snapshots"] == 1

    def test_preview_session_not_found(self, app_and_client):
        _, client = app_and_client
        r = client.post("/api/v1/data/preview", params={"scope": "session", "session_id": "S_Nonexist"})
        assert r.status_code == 400

    def test_preview_all_counts(self, engine, app_and_client):
        _, client = app_and_client
        for _ in range(2):
            sid = _make_session(engine)
            bid = _make_import_batch(engine, sid)
            _make_comments(engine, sid, bid, n=3)
            _make_run(engine, sid)

        r = client.post("/api/v1/data/preview", params={"scope": "all"})
        assert r.status_code == 200
        data = r.json()
        assert data["scope"] == "all"
        assert data["counts"]["sessions"] == 2
        assert data["counts"]["comments"] == 6


class TestDeleteExecution:

    def test_delete_session_success(self, engine, app_and_client):
        _, client = app_and_client
        sid = _make_session(engine)
        bid = _make_import_batch(engine, sid)
        _make_comments(engine, sid, bid, n=5)
        rid, _ = _make_run(engine, sid)

        r = client.post("/api/v1/data/delete", params={
            "scope": "session", "session_id": sid, "confirm": "true",
        })
        assert r.status_code == 200
        data = r.json()
        assert data["status"] == "completed"
        assert data["audit_id"]

        # Session 应该已不存在
        assert SqlSessionRepository(engine).get(sid) is None
        assert SqlRunRepository(engine).count_by_session(sid) == 0

    def test_delete_session_does_not_affect_other_session(self, engine, app_and_client):
        _, client = app_and_client
        sid1 = _make_session(engine, sid="S_A")
        sid2 = _make_session(engine, sid="S_B")
        _make_import_batch(engine, sid1)
        _make_import_batch(engine, sid2)

        r = client.post("/api/v1/data/delete", params={
            "scope": "session", "session_id": sid1, "confirm": "true",
        })
        assert r.status_code == 200

        # sid2 仍在
        assert SqlSessionRepository(engine).get(sid2) is not None
        assert len(SqlImportBatchRepository(engine).list_by_session(sid2)) == 1

    def test_delete_session_report_file_deleted(self, engine, app_and_client):
        _, client = app_and_client
        sid = _make_session(engine)
        rid, sid_snap = _make_run(engine, sid)
        fpath = _make_report_file(engine, rid)

        assert os.path.isfile(fpath), "报告文件应该存在"
        r = client.post("/api/v1/data/delete", params={
            "scope": "session", "session_id": sid, "confirm": "true",
        })
        assert r.status_code == 200
        assert not os.path.isfile(fpath), "报告文件应该已被删除"

    def test_delete_session_file_failure_dislosed(self, engine, app_and_client, tmp_path):
        """报告文件删不掉（改成目录） → audit artifact_paths_left 记录。"""
        _, client = app_and_client
        sid = _make_session(engine)
        rid, _ = _make_run(engine, sid)

        # 报告文件路径指向一个目录 → os.remove 会失败
        dir_path = str(tmp_path / "fake_report.html")
        os.makedirs(dir_path, exist_ok=True)
        SqlReportRepository(engine).create({
            "report_id": "rep_fail", "run_id": rid, "snapshot_id": "snap_x",
            "format": "html", "file_path": dir_path,
            "file_sha256": "r" * 64, "data_source_type": "db_only",
            "contains_masked_pii": 0, "created_at": time.time(),
        })

        r = client.post("/api/v1/data/delete", params={
            "scope": "session", "session_id": sid, "confirm": "true",
        })
        assert r.status_code == 200
        data = r.json()
        assert data["status"] == "partial"
        assert len(data["report_files_failed"]) >= 1

        # 审计记录也有残留
        audit = SqlDeletionAuditRepository(engine).list_recent(limit=1)[0]
        assert audit["status"] == "partial"
        assert "artifact_paths_left" in audit and audit["artifact_paths_left"]

    def test_delete_requires_confirm(self, engine, app_and_client):
        _, client = app_and_client
        sid = _make_session(engine)

        r = client.post("/api/v1/data/delete", params={
            "scope": "session", "session_id": sid, "confirm": "false",
        })
        assert r.status_code == 200  # 不是 400——返回 preview + confirm_required
        assert r.json()["confirm_required"] is True
        assert SqlSessionRepository(engine).get(sid) is not None  # 数据没删

    def test_delete_nonexistent_session_400(self, app_and_client):
        _, client = app_and_client
        r = client.post("/api/v1/data/delete", params={
            "scope": "session", "session_id": "nonexist", "confirm": "true",
        })
        assert r.status_code == 400

    def test_delete_all_preserves_audit_records(self, engine, app_and_client):
        _, client = app_and_client
        # 先造 2 个 session
        for _ in range(2):
            sid = _make_session(engine)
            _make_import_batch(engine, sid)
            _make_run(engine, sid)

        # 造一个已有审计（在 delete all 之前）
        SqlDeletionAuditRepository(engine).create({
            "scope": "session", "session_id": "old", "counts_json": {"runs": 1},
            "status": "completed", "requested_at": time.time() - 100,
        })

        r = client.post("/api/v1/data/delete", params={
            "scope": "all", "confirm": "true",
        })
        assert r.status_code == 200
        data = r.json()
        assert data["status"] == "completed"

        # 所有 session 都没了
        from sqlalchemy import select, func
        with engine.connect() as _c:
            n = _c.execute(select(func.count()).select_from(dbm.sessions)).scalar_one()
        assert n == 0
        with engine.connect() as conn:
            sessions = conn.execute(sa.select(dbm.sessions.c.session_id)).all()
        assert len(sessions) == 0

        # 审计记录 **保留**（之前的 + 这次）
        audits = SqlDeletionAuditRepository(engine).list_recent(limit=50)
        assert len(audits) == 2  # 旧的 + 新的
        old_audit_ids = {a["delete_id"] for a in audits}
        assert len(old_audit_ids) == 2

    def test_delete_all_counts_everything(self, engine, app_and_client):
        """scope=all 删光所有业务表 + 报告文件。"""
        _, client = app_and_client
        for _ in range(3):
            sid = _make_session(engine)
            _make_import_batch(engine, sid)
            _make_comments(engine, sid, sid, n=2)
            rid, _ = _make_run(engine, sid)
            _make_report_file(engine, rid)

        r = client.post("/api/v1/data/delete", params={
            "scope": "all", "confirm": "true",
        })
        assert r.status_code == 200
        assert r.json()["status"] == "completed"

        # 所有业务表 count 应该是 0
        with engine.connect() as conn:
            for tbl in [dbm.sessions, dbm.comments, dbm.runs, dbm.run_chunks,
                        dbm.snapshots, dbm.conclusions, dbm.citations,
                        dbm.reports, dbm.import_batches]:
                cnt = conn.execute(sa.select(sa.func.count()).select_from(tbl)).scalar_one()
                assert cnt == 0, f"{tbl.name} 应该为空，实际 {cnt}"


class TestAuditRecords:

    def test_audit_list_recent_ordered(self, engine, app_and_client):
        _, client = app_and_client
        for i in range(3):
            sid = _make_session(engine)
            client.post("/api/v1/data/delete", params={
                "scope": "session", "session_id": sid, "confirm": "true",
            })

        r = client.get("/api/v1/data/audits")
        assert r.status_code == 200
        audits = r.json()
        assert len(audits) == 3
        # 倒序：最新的在最前
        times = [a["requested_at"] for a in audits]
        assert times == sorted(times, reverse=True)

    def test_audit_get_detail(self, engine, app_and_client):
        _, client = app_and_client
        sid = _make_session(engine)
        r = client.post("/api/v1/data/delete", params={
            "scope": "session", "session_id": sid, "confirm": "true",
        })
        audit_id = r.json()["audit_id"]

        r2 = client.get(f"/api/v1/data/audits/{audit_id}")
        assert r2.status_code == 200
        assert r2.json()["delete_id"] == audit_id
        assert r2.json()["session_id"] == sid
        assert r2.json()["status"] == "completed"

    def test_audit_get_missing_404(self, app_and_client):
        _, client = app_and_client
        r = client.get("/api/v1/data/audits/nonexistent")
        assert r.status_code == 404
