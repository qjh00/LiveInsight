"""DEV-31 T5：QAAppService 追问执行编排集成测试（先红后绿）。

覆盖（specs/dev-31-multi-turn-qa.md §六）：
  - test_execute_followup_reuses_first_snapshot：turn_no≥2 复用线程首轮快照，不新建快照
  - test_execute_followup_snapshot_missing_degrades：首轮快照被删 → 降级独立单轮
    （重新冻结快照 + 不编造上下文），不抛异常（§四）
  - test_execute_context_passed_to_pipeline：追问执行时 pipeline 收到
    conversation_context（含上轮问题与回答摘要）
  - test_evidence_keys_stay_in_current_snapshot：模型输出跨快照证据键 → 校验拦截，
    标记证据不足，不删结论（A-31-01-3）

fixture 模式与 test_qa_flow.py 一致（内存 SQLite + FakeModelGateway）。
"""
from __future__ import annotations

import time
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import Engine

from liveinsight.adapters.model_fake import FakeModelGateway
from liveinsight.adapters.db import models as dbm
from liveinsight.adapters.db.repositories import (
    SqlConclusionRepository,
    SqlCitationRepository,
    SqlRunRepository,
    SqlSnapshotRepository,
)
from liveinsight.adapters.db.run_chunk_repository import SqlRunChunkRepository
from liveinsight.application.analysis_pipeline import AnalysisPipeline
from liveinsight.application.analysis import AnalysisSettings
from liveinsight.application.evidence_service import EvidenceService
from liveinsight.application.qa import QAAppService
from liveinsight.config import Settings
from liveinsight.domain.run_state import RunStatus


# ============================================================
# fixtures（与 test_qa_flow.py 同模式）
# ============================================================

@pytest.fixture()
def engine() -> Engine:
    e = sa.create_engine("sqlite:///:memory:", echo=False)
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
def fake_model() -> FakeModelGateway:
    project_root = Path(__file__).resolve().parent.parent.parent
    return FakeModelGateway(fixtures_path=project_root / "tests" / "fixtures" / "fake_responses.json")


class _FakeCommentRepository:
    """内存评论仓储（与 test_qa_flow.py 一致）。"""
    def __init__(self, count: int = 30) -> None:
        self._comments: list[dict] = []
        base = time.time() - 3600 * 24
        for i in range(count):
            ts = base + i * 30
            self._comments.append({
                "comment_id": f"c{i+1:08d}",
                "session_id": "SessTH1",
                "author_name_masked": f"用户{i%5}",
                "content": f"评论内容 {i+1}",
                "occurred_at": ts,
                "message_id": f"msg_{i+1}",
                "channel_id": "chan_TH1",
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
        return self._comments[0]["session_id"] if self._comments else "SessTH1"


@pytest.fixture()
def comments_30() -> _FakeCommentRepository:
    return _FakeCommentRepository(count=30)


@pytest.fixture()
def comments_2() -> _FakeCommentRepository:
    """2 条评论 → 快照 key 集合 {c000001, c000002}，fake fixture 的越界键可触发拦截。"""
    return _FakeCommentRepository(count=2)


@pytest.fixture()
def qa_pipeline(fake_model) -> AnalysisPipeline:
    return AnalysisPipeline(
        model_gateway=fake_model,
        settings=Settings(
            analysis_chunk_target=1000,
            analysis_chunk_cap=1200,
            analysis_chunk_max_count=20,
            analysis_map_concurrency=1,
        ),
    )


@pytest.fixture()
def qa_settings() -> AnalysisSettings:
    return AnalysisSettings(
        max_range_comments=5000,
        chunk_target=1000,
        chunk_cap=1200,
        chunk_max=20,
    )


def _make_service(run_repo, run_chunk_repo, snapshot_repo, conclusion_repo,
                  citation_repo, comment_repo, pipeline, settings) -> QAAppService:
    return QAAppService(
        run_repo=run_repo,
        snapshot_repo=snapshot_repo,
        comment_repo=comment_repo,
        run_chunk_repo=run_chunk_repo,
        conclusion_repo=conclusion_repo,
        citation_repo=citation_repo,
        pipeline=pipeline,
        evidence_svc=EvidenceService(),
        settings=settings,
    )


@pytest.fixture()
def qa_service(run_repo, run_chunk_repo, snapshot_repo, conclusion_repo, citation_repo,
               comments_30, qa_pipeline, qa_settings) -> QAAppService:
    return _make_service(
        run_repo, run_chunk_repo, snapshot_repo, conclusion_repo, citation_repo,
        comments_30, qa_pipeline, qa_settings,
    )


Q1 = "观众最关心什么？"
Q2 = "那价格问题呢？"


def _ask_and_execute(svc, comment_repo, question):
    rid = svc.submit_qa(
        session_id=comment_repo.session_id,
        from_at=comment_repo._from_at,
        to_at=comment_repo._to_at,
        question=question,
    )
    return rid, svc.execute_run(rid, question=question)


# ============================================================
# 1. 追问复用首轮快照（§三 规则 5）
# ============================================================

class TestFollowupReusesFirstSnapshot:
    def test_execute_followup_reuses_first_snapshot(
        self, qa_service, comments_30, engine
    ):
        rid1, run1 = _ask_and_execute(qa_service, comments_30, Q1)
        assert run1.status == RunStatus.SUCCEEDED.value
        snap1 = run1.snapshot_id
        assert snap1 is not None

        rid2, run2 = _ask_and_execute(qa_service, comments_30, Q2)
        assert run2.status == RunStatus.SUCCEEDED.value
        assert run2.snapshot_id == snap1, "追问必须复用线程首轮快照"
        assert run2.thread_id == run1.thread_id
        assert run2.turn_no == 2

        # 未新建快照记录
        with engine.connect() as conn:
            n = conn.execute(
                sa.select(sa.func.count()).select_from(dbm.metadata.tables["snapshots"])
            ).scalar()
        assert n == 1, f"追问不应重建快照，当前快照数 {n}"


# ============================================================
# 2. 首轮快照被删 → 降级独立单轮（§四）
# ============================================================

class TestFollowupSnapshotMissingDegrades:
    def test_execute_followup_snapshot_missing_degrades(
        self, qa_service, comments_30, engine, monkeypatch
    ):
        rid1, run1 = _ask_and_execute(qa_service, comments_30, Q1)
        assert run1.status == RunStatus.SUCCEEDED.value
        snap1 = run1.snapshot_id

        # 模拟首轮快照被删除
        with engine.begin() as conn:
            conn.execute(sa.delete(dbm.metadata.tables["snapshot_comments"]))
            conn.execute(sa.delete(dbm.metadata.tables["snapshots"]))

        captured: dict = {}
        orig = qa_service._pipeline.run_qa_analysis

        def spy(*args, **kwargs):
            captured.update(kwargs)
            return orig(*args, **kwargs)
        monkeypatch.setattr(qa_service._pipeline, "run_qa_analysis", spy)

        rid2, run2 = _ask_and_execute(qa_service, comments_30, Q2)
        assert run2.status == RunStatus.SUCCEEDED.value, "降级不应抛异常/失败"
        assert run2.snapshot_id is not None and run2.snapshot_id != snap1, (
            "快照缺失应降级重新冻结快照"
        )
        assert captured.get("conversation_context", None) == "", (
            "降级时不编造上下文（conversation_context 必须为空）"
        )


# ============================================================
# 3. 上下文透传 pipeline（§三 规则 3/4）
# ============================================================

class TestContextPassedToPipeline:
    def test_execute_context_passed_to_pipeline(
        self, qa_service, comments_30, conclusion_repo, monkeypatch
    ):
        rid1, run1 = _ask_and_execute(qa_service, comments_30, Q1)
        assert run1.status == RunStatus.SUCCEEDED.value
        summary1 = conclusion_repo.list_by_run(rid1)[0]["summary"]

        captured: dict = {}
        orig = qa_service._pipeline.run_qa_analysis

        def spy(*args, **kwargs):
            captured.update(kwargs)
            return orig(*args, **kwargs)
        monkeypatch.setattr(qa_service._pipeline, "run_qa_analysis", spy)

        rid2, run2 = _ask_and_execute(qa_service, comments_30, Q2)
        assert run2.status == RunStatus.SUCCEEDED.value

        ctx = captured.get("conversation_context", "")
        assert "【第1轮】" in ctx, "上下文应含第 1 轮轮次块"
        assert Q1 in ctx, "上下文应含上轮问题"
        assert summary1 in ctx, "上下文应含上轮回答摘要"
        assert Q2 not in ctx, "本轮问题不应进入自己的上下文"
        assert "【第2轮】" not in ctx


# ============================================================
# 4. 证据键必须来自本轮快照（A-31-01-3）
# ============================================================

class TestEvidenceKeysStayInCurrentSnapshot:
    def test_evidence_keys_stay_in_current_snapshot(
        self, run_repo, run_chunk_repo, snapshot_repo, conclusion_repo,
        citation_repo, comments_2, qa_pipeline, qa_settings
    ):
        svc = _make_service(
            run_repo, run_chunk_repo, snapshot_repo, conclusion_repo, citation_repo,
            comments_2, qa_pipeline, qa_settings,
        )
        rid1, run1 = _ask_and_execute(svc, comments_2, Q1)
        assert run1.status == RunStatus.SUCCEEDED.value

        rid2, run2 = _ask_and_execute(svc, comments_2, Q2)
        assert run2.status == RunStatus.SUCCEEDED.value

        # 本轮快照（复用首轮）key 集合：2 条评论 → c000001, c000002
        snap_keys = {"c000001", "c000002"}
        concs = conclusion_repo.list_by_run(rid2)
        assert concs, "校验拦截不删除结论"

        all_cits = []
        for c in concs:
            all_cits.extend(citation_repo.list_by_conclusion(c["conclusion_id"]))

        # 拦截确定性：不存在指向快照外的 valid 引用
        for cit in all_cits:
            if cit["status"] == "valid":
                assert cit["selection_key"] in snap_keys, (
                    f"valid 引用越出本轮快照: {cit['selection_key']}"
                )

        # fake fixture 的越界键（如 c000003/c000040）确实出现过且被标记 invalid
        assert any(cit["status"] == "invalid" for cit in all_cits), (
            "跨快照证据键应被显式标记 invalid"
        )
        # 全部键越界的回答 → 标记证据不足（insufficient）
        assert any(c["evidence_status"] == "insufficient" for c in concs), (
            "无有效证据的回答应标记证据不足"
        )
