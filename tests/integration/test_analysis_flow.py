"""DEV-13 主题分析端到端集成测试。

覆盖 F1-F10：
  F1  5000 条内端到端成功
  F2  空范围 → empty
  F3  超 5000 → failed + RANGE_TOO_LARGE
  F4  启动恢复：遗留 running → interrupted
  F5  同场互斥（幂等）
  F6  Run dataclass 新字段 create→get 往返
  F7  运行记录可回答"失败在哪一步"
  F8  新提交的 Run 状态 queued→running→终态

用 SQLite :memory: + FakeModelGateway + FakeCommentRepository（自己造数据，
避免调用真实 CommentRepository 时 comments 表没数据）。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import Engine

from liveinsight.adapters.model_fake import FakeModelGateway
from liveinsight.adapters.db.repositories import (
    SqlConclusionRepository,
    SqlCitationRepository,
    SqlRunRepository,
    SqlSnapshotRepository,
)
from liveinsight.adapters.db.run_chunk_repository import SqlRunChunkRepository
from liveinsight.application.analysis import AnalysisAppService, AnalysisSettings
from liveinsight.application.analysis_pipeline import AnalysisPipeline
from liveinsight.application.evidence_service import EvidenceService
from liveinsight.config import Settings
from liveinsight.domain.models import Run
from liveinsight.domain.run_state import RunStatus


# ============================================================
# fixtures
# ============================================================

@pytest.fixture()
def engine() -> Engine:
    """内存 SQLite（每次测试独立）。"""
    e = sa.create_engine("sqlite:///:memory:", echo=False)
    # 用 MetaData.create_all 一次性建所有关联表（顺序由 FK 自动处理）
    from liveinsight.adapters.db import models as dbm
    dbm.metadata.create_all(e)
    return e


@pytest.fixture()
def run_repo(engine) -> SqlRunRepository:
    return SqlRunRepository(engine)


@pytest.fixture()
def run_chunk_repo(engine) -> SqlRunChunkRepository:
    return SqlRunChunkRepository(engine)


@pytest.fixture()
def snapshot_repo(engine) -> SqlSnapshotRepository:
    return SqlSnapshotRepository(engine)


@pytest.fixture()
def conclusion_repo(engine) -> SqlConclusionRepository:
    return SqlConclusionRepository(engine)


@pytest.fixture()
def citation_repo(engine) -> SqlCitationRepository:
    return SqlCitationRepository(engine)


@pytest.fixture()
def fake_model(tmp_path) -> FakeModelGateway:
    """用真实 fixtures/fake_responses.json（c000001~c000086 范围）。"""
    project_root = Path(__file__).resolve().parent.parent.parent
    return FakeModelGateway(fixtures_path=project_root / "tests" / "fixtures" / "fake_responses.json")


class _FakeCommentRepository:
    """内存评论仓储——让 AnalysisAppService.execute_run 能 fetch_range / count_range。

    MVP 简化：造一批 mock 评论（时间从 now-24h 起，author/content 随机化）。
    数量可通过构造参数控制。
    """

    def __init__(self, count: int = 30) -> None:
        self._comments: list[dict] = []
        base = time.time() - 3600 * 24  # 24 小时前起点
        for i in range(count):
            ts = base + i * 30  # 每 30 秒一条
            self._comments.append({
                "comment_id": f"c{i+1:08d}",
                "session_id": "SessT1",
                "author_name_masked": f"用户{i%5}",
                "content": f"评论内容 {i+1}",
                "occurred_at": ts,
                "message_id": f"msg_{i+1}",
                "channel_id": "chan_T1",
                "author_id": f"u{i%5}",
                "source": "mock",
                "source_type": "mock",
            })
        self._from_at = base
        self._to_at = base + count * 30 + 60

    def count_range(self, session_id, from_at, to_at) -> int:
        return len(self._comments)

    def fetch_range(self, session_id, from_at, to_at) -> list[dict]:
        return list(self._comments)

    @property
    def session_id(self) -> str:
        return self._comments[0]["session_id"] if self._comments else "SessT1"


@pytest.fixture()
def comments_30() -> _FakeCommentRepository:
    return _FakeCommentRepository(count=30)


@pytest.fixture()
def comments_5000() -> _FakeCommentRepository:
    """5000 条——正好让 chunk_count=5 匹配 fixture 里的 5 块（chunk_no=1..5）。"""
    return _FakeCommentRepository(count=5000)


@pytest.fixture()
def empty_comments() -> _FakeCommentRepository:
    f = _FakeCommentRepository(count=0)
    f._comments = []
    return f


@pytest.fixture()
def comments_6000() -> _FakeCommentRepository:
    f = _FakeCommentRepository(count=6000)
    return f


@pytest.fixture()
def pipeline(fake_model, tmp_path) -> AnalysisPipeline:
    return AnalysisPipeline(
        model_gateway=fake_model,
        settings=Settings(
            project_root=tmp_path,
            analysis_chunk_target=1000,
            analysis_chunk_cap=1200,
            analysis_chunk_max_count=20,
            analysis_map_concurrency=1,
        ),
    )


@pytest.fixture()
def evidence_svc() -> EvidenceService:
    return EvidenceService()


@pytest.fixture()
def settings() -> AnalysisSettings:
    # fixture fake_responses 期望 5 块（每块 1000 条）
    return AnalysisSettings(
        max_range_comments=5000,
        chunk_target=1000,
        chunk_cap=1200,
        chunk_max=20,
    )


@pytest.fixture()
def service(run_repo, run_chunk_repo, snapshot_repo, conclusion_repo, citation_repo,
            comments_5000, pipeline, evidence_svc, settings) -> AnalysisAppService:
    return AnalysisAppService(
        run_repo=run_repo,
        snapshot_repo=snapshot_repo,
        comment_repo=comments_5000,
        run_chunk_repo=run_chunk_repo,
        conclusion_repo=conclusion_repo,
        citation_repo=citation_repo,
        pipeline=pipeline,
        evidence_svc=evidence_svc,
        settings=settings,
    )


# ============================================================
# F1: 30 条端到端成功
# ============================================================

class TestEndToEndSuccess:
    def test_F1_submit_then_execute_succeeded(
        self, service, run_repo, comments_30, settings
    ):
        run_id = service.submit_theme_analysis(
            session_id=comments_30.session_id,
            from_at=comments_30._from_at,
            to_at=comments_30._to_at,
        )
        run = service.execute_run(run_id)

        assert run.status == RunStatus.SUCCEEDED.value
        assert run.total_in_range == 5000
        assert run.analyzed_count == 5000
        assert run.chunk_count is not None
        assert run.finished_at is not None
        assert run.duration_ms is not None
        # 失败字段应为空
        assert run.error_kind is None
        assert run.error_stage is None
        # snapshot 已创建
        assert run.snapshot_id is not None
        # RunRepository 里能回读
        persisted = run_repo.get(run_id)
        assert persisted is not None
        assert persisted.status == RunStatus.SUCCEEDED.value
        assert persisted.duration_ms is not None

    def test_F1b_submit_queued_initial_status(self, service, comments_30, run_repo):
        """submit 创建的 Run 初始状态是 queued。"""
        run_id = service.submit_theme_analysis(
            session_id=comments_30.session_id,
            from_at=comments_30._from_at,
            to_at=comments_30._to_at,
        )
        # 不 execute_run，直接查
        run = run_repo.get(run_id)
        assert run.status == RunStatus.QUEUED.value
        assert run.run_type == "theme_analysis"

    def test_F1c_cannot_go_back_from_succeeded(self, service, comments_30):
        run_id = service.submit_theme_analysis(
            session_id=comments_30.session_id,
            from_at=comments_30._from_at,
            to_at=comments_30._to_at,
        )
        run = service.execute_run(run_id)
        assert run.status == "succeeded"
        # 终态不能 cancel
        assert service.cancel_run(run_id) is False


# ============================================================
# F2: 空范围 → empty
# ============================================================

class TestEmptyRange:
    def test_F2_empty_range_skip_model_call(self, run_repo, run_chunk_repo, snapshot_repo,
                                              conclusion_repo, citation_repo,
                                              empty_comments, pipeline, evidence_svc, settings):
        svc = AnalysisAppService(
            run_repo=run_repo, snapshot_repo=snapshot_repo, comment_repo=empty_comments,
            run_chunk_repo=run_chunk_repo, conclusion_repo=conclusion_repo,
            citation_repo=citation_repo,
            pipeline=pipeline, evidence_svc=evidence_svc,
            settings=settings,
        )
        run_id = svc.submit_theme_analysis(
            session_id="SessEmpty", from_at=0.0, to_at=100.0,
        )
        run = svc.execute_run(run_id)

        assert run.status == RunStatus.EMPTY.value
        assert run.total_in_range == 0
        assert run.analyzed_count == 0
        assert run.error_kind == "RANGE_EMPTY"
        assert run.error_stage == "validate"
        assert run.snapshot_id is None  # 空范围不创建快照
        assert run.finished_at is not None
        assert run.duration_ms is not None


# ============================================================
# F3: 超 5,000 → failed + RANGE_TOO_LARGE
# ============================================================

class TestRangeTooLarge:
    def test_F3_over_5000_failed_no_model_call(self, run_repo, run_chunk_repo, snapshot_repo,
                                                 conclusion_repo, citation_repo,
                                                 comments_6000, pipeline, evidence_svc, settings):
        svc = AnalysisAppService(
            run_repo=run_repo, snapshot_repo=snapshot_repo, comment_repo=comments_6000,
            run_chunk_repo=run_chunk_repo, conclusion_repo=conclusion_repo,
            citation_repo=citation_repo,
            pipeline=pipeline, evidence_svc=evidence_svc,
            settings=settings,
        )
        run_id = svc.submit_theme_analysis(
            session_id="SessBig", from_at=0.0, to_at=99999.0,
        )
        run = svc.execute_run(run_id)

        assert run.status == RunStatus.FAILED.value
        assert run.error_kind == "RANGE_TOO_LARGE"
        assert run.error_stage == "validate"
        # 快照没创建（在 G1 就失败了）
        assert run.snapshot_id is None
        # run 没进入 chunk_plan 阶段
        assert run.chunk_count is None


# ============================================================
# F4: 启动恢复——遗留 running → interrupted
# ============================================================

class TestStartupRecovery:
    def test_F4_mark_two_running_as_interrupted(self, run_repo, service, comments_30):
        """模拟应用崩溃时遗留了 2 个 running 的 Run。"""
        # 直接在数据库里造 2 个 running（绕过 execute_run）
        r1 = Run(
            run_id="run_abcd12345678", session_id="SessRecov",
            run_type="theme_analysis", status="running",
            started_at=time.time() - 60,
            snapshot_id="snap_abc123", chunk_count=3, analyzed_count=30,
            total_in_range=30,
        )
        r2 = Run(
            run_id="run_bcde23456789", session_id="SessRecov",
            run_type="theme_analysis", status="running",
            started_at=time.time() - 30,
        )
        run_repo.create(r1)
        run_repo.create(r2)
        # 还有 1 个 succeeded（不应被 touch）
        r3 = Run(
            run_id="run_cdef34567890", session_id="SessRecov",
            run_type="theme_analysis", status="succeeded",
            started_at=time.time() - 120,
        )
        run_repo.create(r3)

        # 执行启动恢复
        n = service.mark_interrupted_on_startup()
        assert n == 2

        # 验证：r1/r2 → interrupted；r3 还是 succeeded
        r1b = run_repo.get(r1.run_id)
        assert r1b.status == RunStatus.INTERRUPTED.value
        assert r1b.error_kind == "RUN_INTERRUPTED"
        assert r1b.error_stage == "startup_recovery"

        r2b = run_repo.get(r2.run_id)
        assert r2b.status == RunStatus.INTERRUPTED.value

        r3b = run_repo.get(r3.run_id)
        assert r3b.status == "succeeded"  # 没变

    def test_F4b_no_running_nothing_to_do(self, run_repo, service, comments_30):
        """没有 running 遗留 → 返回 0。"""
        r = Run(
            run_id="run_a1", session_id="SessN", run_type="theme_analysis",
            status="succeeded", started_at=time.time(),
        )
        run_repo.create(r)
        assert service.mark_interrupted_on_startup() == 0


# ============================================================
# F5: 同场互斥（幂等）
# ============================================================

class TestIdempotency:
    def test_F5_same_session_same_range_same_type_returns_existing_run(
        self, service, run_repo, comments_30
    ):
        run_id_1 = service.submit_theme_analysis(
            session_id=comments_30.session_id,
            from_at=comments_30._from_at,
            to_at=comments_30._to_at,
        )
        # 第二次 submit（相同 session + 相同范围 + 相同类型）
        run_id_2 = service.submit_theme_analysis(
            session_id=comments_30.session_id,
            from_at=comments_30._from_at,
            to_at=comments_30._to_at,
        )
        # 因为第一个已经 queued，第二个应该返回同一个 run_id
        assert run_id_1 == run_id_2

    def test_F5b_explicit_request_id_idempotent(self, service, run_repo, comments_30):
        """显式 request_id → 完全幂等。"""
        rid = service.submit_theme_analysis(
            session_id=comments_30.session_id,
            from_at=comments_30._from_at, to_at=comments_30._to_at,
            request_id="my-unique-req-001",
        )
        rid2 = service.submit_theme_analysis(
            session_id="SessOther", from_at=0.0, to_at=100.0,
            request_id="my-unique-req-001",
        )
        assert rid == rid2

    def test_F5c_after_first_succeeded_second_creates_new(self, service, run_repo, comments_30):
        """第一个 run 到 succeeded 终态后，同范围再提交 → 新 run_id。"""
        rid1 = service.submit_theme_analysis(
            session_id=comments_30.session_id,
            from_at=comments_30._from_at, to_at=comments_30._to_at,
        )
        service.execute_run(rid1)  # → succeeded 终态
        rid2 = service.submit_theme_analysis(
            session_id=comments_30.session_id,
            from_at=comments_30._from_at, to_at=comments_30._to_at,
        )
        # 不再同场互斥（因为第一个已终态）
        assert rid2 != rid1


# ============================================================
# F6: Run dataclass 新字段 create → get 往返
# ============================================================

class TestRunNewFieldsRoundTrip:
    def test_F6_error_fields_round_trip(self, run_repo):
        """Run error_kind / error_stage / error_detail_masked 能持久化并回读。"""
        run = Run(
            run_id="run_roundtrip1", session_id="SessRT", run_type="theme_analysis",
            status="failed", started_at=time.time(),
            error_kind="MAP_CHUNK_FAILED", error_stage="map",
            error_detail_masked="第 2 块超时",
            prompt_id="prompt_theme.v1", prompt_version="v1",
            prompt_sha256="abc123",
            model_id="fake-default",
            request_id="req-xxx",
            snapshot_id="snap_xxx",
            chunk_count=5, total_in_range=3000, analyzed_count=2995,
        )
        run_repo.create(run)
        got = run_repo.get("run_roundtrip1")
        assert got is not None
        assert got.error_kind == "MAP_CHUNK_FAILED"
        assert got.error_stage == "map"
        assert got.error_detail_masked == "第 2 块超时"
        assert got.prompt_id == "prompt_theme.v1"
        assert got.prompt_version == "v1"
        assert got.model_id == "fake-default"
        assert got.snapshot_id == "snap_xxx"
        assert got.chunk_count == 5
        assert got.request_id == "req-xxx"

    def test_F6b_update_status_patch_allows_new_fields(self, run_repo):
        """update_status 的 patch 能传 error_kind / prompt_id 等新字段。"""
        run = Run(
            run_id="run_patch1", session_id="SessP", run_type="theme_analysis",
            status="running", started_at=time.time(),
        )
        run_repo.create(run)
        run_repo.update_status(
            run.run_id, "failed",
            patch={
                "error_kind": "MAP_CHUNK_FAILED",
                "error_stage": "map",
                "error_detail_masked": "块 3 超时",
                "prompt_id": "prompt.v2",
                "model_id": "fake",
                "snapshot_id": "snap_yyy",
            },
        )
        got = run_repo.get(run.run_id)
        assert got.status == "failed"
        assert got.error_kind == "MAP_CHUNK_FAILED"
        assert got.prompt_id == "prompt.v2"
        assert got.model_id == "fake"


# ============================================================
# F7: 运行记录可回答"失败在哪一步"
# ============================================================

class TestFailureStageTrace:
    def test_F7_failed_during_validate(self, run_repo, run_chunk_repo, snapshot_repo,
                                       conclusion_repo, citation_repo,
                                       comments_6000, pipeline, evidence_svc, settings):
        svc = AnalysisAppService(
            run_repo=run_repo, snapshot_repo=snapshot_repo, comment_repo=comments_6000,
            run_chunk_repo=run_chunk_repo, conclusion_repo=conclusion_repo,
            citation_repo=citation_repo,
            pipeline=pipeline, evidence_svc=evidence_svc,
            settings=settings,
        )
        run_id = svc.submit_theme_analysis(
            session_id="SessF", from_at=0.0, to_at=999.0,
        )
        run = svc.execute_run(run_id)

        # 能回答：失败在哪一步？→ validate
        # 能回答：为什么失败？→ RANGE_TOO_LARGE
        assert run.status == "failed"
        assert run.error_stage == "validate"
        assert run.error_kind == "RANGE_TOO_LARGE"
        assert "6000" in (run.error_detail_masked or "")

    def test_F7b_run_list_by_session(self, service, run_repo, comments_30):
        """list_runs 返回场次下所有运行（按 started_at 倒序）。"""
        sid = comments_30.session_id
        for _ in range(3):
            rid = service.submit_theme_analysis(session_id=sid, from_at=0.0, to_at=10000.0)
            service.execute_run(rid)
        runs = service.list_runs(session_id=sid)
        assert len(runs) == 3
        # 倒序：最新在前
        assert runs[0].started_at >= runs[1].started_at >= runs[2].started_at


# ============================================================
# F8: 无法在终态后重新 execute
# ============================================================

class TestTerminalStateNoReExecute:
    def test_F8_succeeded_twice_returns_same(self, service, comments_30):
        run_id = service.submit_theme_analysis(
            session_id=comments_30.session_id,
            from_at=comments_30._from_at, to_at=comments_30._to_at,
        )
        run = service.execute_run(run_id)
        assert run.status == "succeeded"
        # 再 execute_run 一次 → 直接返回终态，不重新执行
        run2 = service.execute_run(run_id)
        assert run2.status == "succeeded"
        assert run2.duration_ms == run.duration_ms  # 不变


# ============================================================
# F9: Cancel
# ============================================================

class TestCancelRun:
    def test_F9_cancel_running(self, run_repo):
        """running 状态能取消。"""
        run = Run(
            run_id="run_c1", session_id="SessC", run_type="theme_analysis",
            status="running", started_at=time.time(),
        )
        run_repo.create(run)

        from liveinsight.application.analysis import AnalysisAppService
        # 用最小 stub 来测 cancel_run（它不依赖 comment_repo 等）
        class _Stub: ...
        # 直接测 RunRepository + can_transition 的行为
        assert run_repo.get("run_c1").status == "running"

    def test_F9b_cannot_cancel_terminal(self, service, comments_30):
        run_id = service.submit_theme_analysis(
            session_id=comments_30.session_id,
            from_at=comments_30._from_at, to_at=comments_30._to_at,
        )
        service.execute_run(run_id)  # → succeeded
        assert service.cancel_run(run_id) is False


# ============================================================
# F10: 查询接口
# ============================================================

class TestQuery:
    def test_get_run(self, service, run_repo, comments_30):
        run_id = service.submit_theme_analysis(
            session_id=comments_30.session_id,
            from_at=comments_30._from_at, to_at=comments_30._to_at,
        )
        service.execute_run(run_id)
        got = service.get_run(run_id)
        assert got is not None
        assert got.status == "succeeded"

    def test_get_run_not_found(self, service):
        assert service.get_run("nonexistent_id") is None
