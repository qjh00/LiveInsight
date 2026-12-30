"""DEV-17 运行记录 API 集成测试。"""
from __future__ import annotations

import time
import uuid

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from liveinsight.adapters.db import models as dbm
from liveinsight.adapters.db.repositories import (
    SqlConclusionRepository,
    SqlReportRepository,
    SqlRunRepository,
    SqlSnapshotRepository,
)
from liveinsight.adapters.db.run_chunk_repository import SqlRunChunkRepository
from liveinsight.application.runs import RunRecordService
from liveinsight.domain.models import Run, Snapshot


@pytest.fixture()
def engine():
    from sqlalchemy.pool import StaticPool
    e = sa.create_engine(
        "sqlite://",  # 空路径 = 完全内存 DB
        echo=False,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    dbm.metadata.create_all(e)
    return e


@pytest.fixture()
def app_and_svc(engine):
    """构造最小化 app（只有 run_record_service）+ client。"""
    from fastapi import FastAPI
    from liveinsight.api.routes_runs import router

    app = FastAPI()
    app.include_router(router)

    svc = RunRecordService(
        run_repo=SqlRunRepository(engine),
        chunk_repo=SqlRunChunkRepository(engine),
        snap_repo=SqlSnapshotRepository(engine),
        report_repo=SqlReportRepository(engine),
        analysis_app=None,  # retry 测试单独注入
        qa_app=None,
    )
    app.state.run_record_service = svc

    # 模板：简单处理 page 端点（测试时可设为 None，page 端点会 500——跳过）
    app.state.templates = None
    app.state.engine = engine

    return app, svc, engine


@pytest.fixture()
def client(app_and_svc):
    app, _, _ = app_and_svc
    return TestClient(app)


def _make_run(repo, **overrides) -> Run:
    defaults = dict(
        run_id=f"run_{uuid.uuid4().hex[:8]}",
        session_id="S_Test",
        run_type="theme",
        status="succeeded",
        started_at=time.time(),
        prompt_id="prompt_theme.v1",
        prompt_version="v1",
        prompt_sha256="a" * 64,
        model_id="fake-default",
        chunk_count=3,
        snapshot_id=f"snap_{uuid.uuid4().hex[:8]}",
        total_in_range=100,
        analyzed_count=95,
    )
    defaults.update(overrides)
    run = Run(**defaults)
    repo.create(run)
    return run


def _make_chunks(chunk_repo, run_id, fail_no=None):
    chunks = []
    for i in range(1, 4):
        chunks.append({
            "run_id": run_id, "chunk_no": i,
            "from_at": 1000.0 * i, "to_at": 1000.0 * (i + 1),
            "comment_count": 33,
        })
    chunk_repo.create_many(run_id, chunks)
    if fail_no:
        chunk_repo.upsert_status(run_id, fail_no, "failed", error_kind="MODEL_UNAVAILABLE")


def _make_snapshot(snap_repo, run):
    snap = Snapshot(
        snapshot_id=run.snapshot_id, session_id=run.session_id,
        run_id=run.run_id, total_in_range=run.total_in_range or 100,
        analyzed_count=run.analyzed_count or 95, truncated=0, sampling_policy="full",
        coverage_json='{"comment_count":95,"empty_spans":[]}',
        payload_sha256="snapsha" + run.run_id[-6:],
        created_at=time.time(), from_at=None, to_at=None,
    )
    snap_repo.create(snap, comments=[])


def _make_report(report_repo, run):
    report_repo.create({
        "report_id": f"rep_{uuid.uuid4().hex[:8]}",
        "run_id": run.run_id, "snapshot_id": run.snapshot_id,
        "format": "html", "file_path": f"/tmp/{run.run_id}.html",
        "file_sha256": "r" * 64, "data_source_type": "db_only",
        "contains_masked_pii": 0, "created_at": time.time(),
    })


class TestRunsListAPI:

    def test_list_all_default_pagination(self, client, engine):
        run_repo = SqlRunRepository(engine)
        for i in range(3):
            _make_run(run_repo, status="succeeded")

        r = client.get("/api/v1/runs")
        assert r.status_code == 200
        data = r.json()
        assert len(data["items"]) == 3
        assert data["total"] == 3
        assert data["limit"] == 50  # 默认值
        assert data["offset"] == 0

    def test_list_filter_by_session(self, client, engine):
        run_repo = SqlRunRepository(engine)
        _make_run(run_repo, session_id="S_A")
        _make_run(run_repo, session_id="S_A")
        _make_run(run_repo, session_id="S_B")

        r = client.get("/api/v1/runs", params={"session_id": "S_A"})
        assert r.status_code == 200
        assert r.json()["total"] == 2
        assert all(it["session_id"] == "S_A" for it in r.json()["items"])

    def test_list_filter_by_status_and_type(self, client, engine):
        run_repo = SqlRunRepository(engine)
        _make_run(run_repo, run_type="theme", status="succeeded")
        _make_run(run_repo, run_type="theme", status="failed")
        _make_run(run_repo, run_type="qa", status="succeeded")

        r = client.get("/api/v1/runs", params={"run_type": "theme", "status": "failed"})
        assert r.status_code == 200
        assert r.json()["total"] == 1
        assert r.json()["items"][0]["status"] == "failed"

    def test_list_ordered_desc(self, client, engine):
        run_repo = SqlRunRepository(engine)
        runs = [
            _make_run(run_repo, started_at=time.time() + i * 10)
            for i in range(3)
        ]
        r = client.get("/api/v1/runs")
        items = r.json()["items"]
        starts = [it["started_at"] for it in items]
        assert starts == sorted(starts, reverse=True)


class TestRunsDetailAPI:

    def test_detail_aggregates_five_tables(self, client, engine):
        run_repo = SqlRunRepository(engine)
        chunk_repo = SqlRunChunkRepository(engine)
        snap_repo = SqlSnapshotRepository(engine)
        report_repo = SqlReportRepository(engine)

        run = _make_run(run_repo, status="failed", error_kind="MAP_CHUNK_FAILED", error_stage="map")
        _make_chunks(chunk_repo, run.run_id, fail_no=2)
        _make_snapshot(snap_repo, run)
        _make_report(report_repo, run)

        r = client.get(f"/api/v1/runs/{run.run_id}")
        assert r.status_code == 200
        d = r.json()

        # run 基础
        assert d["run"]["run_id"] == run.run_id
        assert d["run"]["status"] == "failed"
        assert d["run"]["error_kind"] == "MAP_CHUNK_FAILED"
        assert d["run"]["prompt_id"] == "prompt_theme.v1"

        # chunks
        assert len(d["chunks"]) == 3
        failed = [c for c in d["chunks"] if c["status"] == "failed"]
        assert len(failed) == 1
        assert failed[0]["chunk_no"] == 2

        # snapshot
        assert d["snapshot"] is not None
        assert d["snapshot"]["total_in_range"] == 100

        # reports
        assert len(d["reports"]) == 1
        assert d["reports"][0]["format"] == "html"

    def test_detail_missing_run_404(self, client):
        r = client.get("/api/v1/runs/nonexistent_xyz")
        assert r.status_code == 404


class TestRunsDiagnosticAPI:

    def test_diagnostic_is_sanitized(self, client, engine):
        run_repo = SqlRunRepository(engine)
        chunk_repo = SqlRunChunkRepository(engine)
        report_repo = SqlReportRepository(engine)

        run = _make_run(run_repo, status="failed", error_kind="MAP_CHUNK_FAILED")
        _make_chunks(chunk_repo, run.run_id, fail_no=2)
        _make_report(report_repo, run)

        r = client.get(f"/api/v1/runs/{run.run_id}/diagnostic")
        assert r.status_code == 200
        info = r.json()

        # 脱敏：关键禁止字段
        run_section = info["run"]
        for forbidden in ["content", "summary", "author_name", "selection_key", "file_path", "coverage_json"]:
            assert forbidden not in run_section, f"诊断输出泄露了 {forbidden}"

        # chunk 里必须有失败块号
        failed_chunks = [c for c in info["chunks"] if c.get("status") == "failed"]
        assert len(failed_chunks) >= 1
        assert failed_chunks[0]["chunk_no"] == 2

        # 元数据必须存在（prompt_id / model_id / error_kind）
        assert run_section["prompt_id"]
        assert run_section["model_id"]
        assert run_section["error_kind"] == "MAP_CHUNK_FAILED"

    def test_diagnostic_missing_run_404(self, client):
        r = client.get("/api/v1/runs/nonexistent/diagnostic")
        assert r.status_code == 404


class TestRunsRetryAPI:

    @pytest.mark.parametrize("run_type", ["theme", "theme_analysis"])
    def test_retry_theme_produces_new_run_id(self, app_and_svc, engine, run_type):
        from liveinsight.application.runs import RunRecordService
        from fastapi import FastAPI
        from liveinsight.api.routes_runs import router

        # 造一个 AnalysisAppService stub（只需要 submit_theme_analysis 返回新 run_id）
        class _FakeAnalysisApp:
            def __init__(self):
                self.calls = []
                self.executed = []
            def submit_theme_analysis(self, session_id, from_at, to_at, request_id=None):
                self.calls.append((session_id, from_at, to_at, request_id))
                return f"new_run_{uuid.uuid4().hex[:8]}"
            def execute_run(self, run_id):
                self.executed.append(run_id)

        app = FastAPI()
        app.include_router(router)
        fake_app = _FakeAnalysisApp()

        run_repo = SqlRunRepository(engine)
        run = _make_run(run_repo, run_type=run_type, status="failed", session_id="S_Retry")

        svc = RunRecordService(
            run_repo=run_repo,
            chunk_repo=SqlRunChunkRepository(engine),
            snap_repo=SqlSnapshotRepository(engine),
            report_repo=SqlReportRepository(engine),
            analysis_app=fake_app,
        )
        app.state.run_record_service = svc
        app.state.templates = None

        client = TestClient(app)
        r = client.post(f"/api/v1/runs/{run.run_id}/retry")
        assert r.status_code == 200
        data = r.json()
        assert data["old_run_id"] == run.run_id
        assert data["new_run_id"] != run.run_id
        assert data["new_run_id"].startswith("new_run_")

        # 原 run 仍然存在
        assert run_repo.get(run.run_id) is not None
        assert len(fake_app.calls) == 1
        session_id, from_at, to_at, request_id = fake_app.calls[0]
        assert (session_id, from_at, to_at) == (run.session_id, run.from_at, run.to_at)
        assert request_id.startswith(f"retry:{run.run_id}:")
        assert fake_app.executed == [data["new_run_id"]]

    def test_retry_qa_not_implemented(self, app_and_svc, engine):
        from liveinsight.application.runs import RunRecordService
        from fastapi import FastAPI
        from liveinsight.api.routes_runs import router

        app = FastAPI()
        app.include_router(router)
        run_repo = SqlRunRepository(engine)
        run = _make_run(run_repo, run_type="qa", status="succeeded")

        svc = RunRecordService(
            run_repo=run_repo,
            chunk_repo=SqlRunChunkRepository(engine),
            snap_repo=SqlSnapshotRepository(engine),
            report_repo=SqlReportRepository(engine),
        )
        app.state.run_record_service = svc
        app.state.templates = None

        client = TestClient(app)
        r = client.post(f"/api/v1/runs/{run.run_id}/retry")
        assert r.status_code == 400  # NotImplementedError → 400

    def test_retry_missing_run_404(self, client):
        r = client.post("/api/v1/runs/nonexistent/retry")
        assert r.status_code == 404
