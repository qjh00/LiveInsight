"""DEV-27 T3（UX-01）后台执行 + 状态机 + 进度 + 启动恢复 测试。

覆盖规格 §8.1：
  1. 提交接口立即返回 QUEUED 视图，执行进后台任务（响应先于执行）
  2. get_progress 返回完成块数/总块数 + 阶段
  3. 启动恢复：超时 RUNNING/QUEUED → FAILED(RUN_INTERRUPTED)，新鲜的不动
  4. 后台任务未捕获异常 → run 落 FAILED（不永久停留 RUNNING）
"""
from __future__ import annotations

import time
import uuid

import pytest
import sqlalchemy as sa

from liveinsight.adapters.db import models as dbm
from liveinsight.adapters.db.repositories import SqlRunRepository
from liveinsight.adapters.db.run_chunk_repository import SqlRunChunkRepository
from liveinsight.domain.models import Run
from liveinsight.domain.run_state import RunErrorKind, RunStatus


@pytest.fixture()
def engine():
    from sqlalchemy.pool import StaticPool
    e = sa.create_engine(
        "sqlite://", echo=False,
        connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    dbm.metadata.create_all(e)
    return e


def _make_run(repo: SqlRunRepository, **overrides) -> Run:
    defaults = dict(
        run_id=f"run_{uuid.uuid4().hex[:8]}",
        session_id="S_T3",
        run_type="theme_analysis",
        status="queued",
        started_at=time.time(),
        prompt_id="theme_map",
        prompt_version="v4",
        prompt_sha256="b" * 64,
        model_id="fake-default",
    )
    defaults.update(overrides)
    run = Run(**defaults)
    repo.create(run)
    return run


class TestSubmitReturnsBeforeExecute:
    def test_submit_route_returns_queued_and_schedules_background(self):
        from fastapi import BackgroundTasks
        from liveinsight.api.routes_analyses import ThemeAnalysisSubmit, submit_theme_analysis

        class StubService:
            def __init__(self):
                self.executed = []

            def submit_theme_analysis(self, session_id, from_at, to_at, request_id=None):
                return "run_stub"

            def execute_run(self, run_id):
                self.executed.append(run_id)

            def get_run(self, run_id):
                return Run(
                    run_id=run_id, session_id="S", run_type="theme_analysis",
                    status="queued", started_at=time.time(),
                )

            def mark_run_failed(self, run_id, detail):
                pass

        svc = StubService()
        bt = BackgroundTasks()
        body = ThemeAnalysisSubmit(session_id="S")

        view = submit_theme_analysis(body, background_tasks=bt, service=svc)

        # 响应先于执行：返回 QUEUED，后台任务已登记但未跑
        assert view.status == "queued"
        assert svc.executed == []
        assert len(bt.tasks) == 1
        # 手动执行后台任务 → 才会调 execute_run
        t = bt.tasks[0]
        t.func(*t.args, **t.kwargs)
        assert svc.executed == ["run_stub"]


class TestProgress:
    def test_progress_counts_and_stage(self, engine):
        from liveinsight.application.analysis import AnalysisAppService

        run_repo = SqlRunRepository(engine)
        chunk_repo = SqlRunChunkRepository(engine)
        run = _make_run(run_repo, status="running", chunk_count=3)
        chunk_repo.create_many(run.run_id, [
            {"run_id": run.run_id, "chunk_no": i, "from_at": float(i), "to_at": float(i + 1), "comment_count": 10}
            for i in range(1, 4)
        ])
        chunk_repo.upsert_status(run.run_id, 1, "succeeded")
        chunk_repo.upsert_status(run.run_id, 2, "succeeded")

        svc = AnalysisAppService(
            run_repo=run_repo, snapshot_repo=None, comment_repo=None,
            run_chunk_repo=chunk_repo, conclusion_repo=None, citation_repo=None,
            pipeline=None,
        )
        prog = svc.get_progress(run.run_id)
        assert prog["done_chunks"] == 2
        assert prog["total_chunks"] == 3
        assert prog["stage"] == "map"

        chunk_repo.upsert_status(run.run_id, 3, "succeeded")
        prog2 = svc.get_progress(run.run_id)
        assert prog2["stage"] == "reduce"  # Map 全完成、run 未终态 → Reduce 阶段

    def test_progress_queued_stage(self, engine):
        from liveinsight.application.analysis import AnalysisAppService

        run_repo = SqlRunRepository(engine)
        chunk_repo = SqlRunChunkRepository(engine)
        run = _make_run(run_repo, status="queued")
        svc = AnalysisAppService(
            run_repo=run_repo, snapshot_repo=None, comment_repo=None,
            run_chunk_repo=chunk_repo, conclusion_repo=None, citation_repo=None,
            pipeline=None,
        )
        assert svc.get_progress(run.run_id)["stage"] == "queued"


class TestStaleRunRecovery:
    def test_stale_running_and_queued_marked_interrupted(self, engine):
        from liveinsight.application.analysis import recover_stale_runs

        run_repo = SqlRunRepository(engine)
        stale_running = _make_run(run_repo, status="running", started_at=time.time() - 700)
        stale_queued = _make_run(run_repo, status="queued", started_at=time.time() - 700)
        fresh = _make_run(run_repo, status="running", started_at=time.time())

        n = recover_stale_runs(run_repo, max_age_seconds=600)

        assert n == 2
        got = run_repo.get(stale_running.run_id)
        # DEV-27 实现对齐既有状态机：中断用 RunStatus.INTERRUPTED（规格 §8.1.5 语义），前端已支持
        assert got.status == RunStatus.INTERRUPTED.value
        assert got.error_kind == RunErrorKind.RUN_INTERRUPTED.value
        assert run_repo.get(stale_queued.run_id).status == RunStatus.INTERRUPTED.value
        # 新鲜运行不受影响
        assert run_repo.get(fresh.run_id).status == "running"

    def test_recovery_does_not_touch_terminal(self, engine):
        from liveinsight.application.analysis import recover_stale_runs

        run_repo = SqlRunRepository(engine)
        done = _make_run(run_repo, status="succeeded", started_at=time.time() - 700)
        n = recover_stale_runs(run_repo, max_age_seconds=600)
        assert n == 0
        assert run_repo.get(done.run_id).status == "succeeded"


class TestSafeExecute:
    def test_uncaught_exception_marks_failed(self, engine):
        from liveinsight.application.analysis import AnalysisAppService, safe_execute

        run_repo = SqlRunRepository(engine)
        run = _make_run(run_repo, status="running")

        svc = AnalysisAppService(
            run_repo=run_repo, snapshot_repo=None, comment_repo=None,
            run_chunk_repo=SqlRunChunkRepository(engine),
            conclusion_repo=None, citation_repo=None, pipeline=None,
        )

        def boom(run_id):
            raise RuntimeError("worker crashed")

        svc.execute_run = boom  # type: ignore
        safe_execute(svc, run.run_id)

        got = run_repo.get(run.run_id)
        assert got.status == RunStatus.FAILED.value
        assert got.error_kind == RunErrorKind.UNKNOWN.value
        assert "worker crashed" in (got.error_detail_masked or "")
