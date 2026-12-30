"""DEV-32 T7：CompareAppService 核心编排测试（假模型，端到端）。

覆盖 UT-32-30~34 + 边界：
- 成功：submit→execute→succeeded，结论/引用落库，证据校验通过，prompt 指纹/attempts 记录
- 契约错误：fail-closed，run failed 且无半成品结论/引用
- 缺主题分析：拒绝且不创建 compare_run
- 幂等：相同输入返回同一 run
- 重试结果透传：gateway 返回 attempts=3 时 stage_ms 记录 3
- 非同房间 / 数量越界 / 未知场次 → 领域异常
- get_compare 聚合 + 覆盖率
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
import sqlalchemy as sa

from liveinsight.adapters.db import models as dbm
from liveinsight.adapters.db.compare_repository import SqlCompareRepository
from liveinsight.adapters.db.engine import create_engine
from liveinsight.adapters.db.migrations import upgrade_to_head
from liveinsight.adapters.db.repositories import (
    SqlCitationRepository,
    SqlConclusionRepository,
    SqlRunRepository,
    SqlSessionRepository,
    SqlSnapshotRepository,
)
from liveinsight.adapters.model_fake import FakeModelGateway
from liveinsight.adapters.prompt_loader import PromptLoader
from liveinsight.application.compare import CompareAppService
from liveinsight.application.evidence_service import EvidenceService
from liveinsight.domain.compare import (
    CompareNotFoundError,
    ComparePreconditionError,
    CompareValidationError,
)
from liveinsight.domain.model_contract import CompareMergeOutput, ModelCallResult, ModelErrorKind
from liveinsight.domain.models import Run, Session, Snapshot, SnapshotComment
from tests.conftest import make_settings

PROJECT_ROOT = Path(__file__).resolve().parents[2]


# ============================================================
# fixtures
# ============================================================

@pytest.fixture()
def engine(tmp_path):
    settings = make_settings(tmp_path)
    upgrade_to_head(settings)
    return create_engine(settings)


@pytest.fixture()
def session_repo(engine): return SqlSessionRepository(engine)
@pytest.fixture()
def run_repo(engine): return SqlRunRepository(engine)
@pytest.fixture()
def snapshot_repo(engine): return SqlSnapshotRepository(engine)
@pytest.fixture()
def conclusion_repo(engine): return SqlConclusionRepository(engine)
@pytest.fixture()
def citation_repo(engine): return SqlCitationRepository(engine)
@pytest.fixture()
def compare_repo(engine): return SqlCompareRepository(engine)
@pytest.fixture()
def evidence_svc(): return EvidenceService()
@pytest.fixture()
def fake_model(): return FakeModelGateway()
@pytest.fixture()
def prompt_loader(): return PromptLoader(PROJECT_ROOT)


@pytest.fixture()
def svc(compare_repo, session_repo, run_repo, snapshot_repo,
        conclusion_repo, citation_repo, evidence_svc, fake_model, prompt_loader):
    return CompareAppService(
        compare_repo=compare_repo,
        session_repo=session_repo,
        run_repo=run_repo,
        snapshot_repo=snapshot_repo,
        conclusion_repo=conclusion_repo,
        citation_repo=citation_repo,
        evidence_svc=evidence_svc,
        model_gateway=fake_model,
        prompt_loader=prompt_loader,
    )


def _seed_theme_session(engine, session_repo, run_repo, snapshot_repo,
                        conclusion_repo, citation_repo,
                        session_id, room_id, keys, themes):
    """预置：一场已完成 succeeded 主题分析（快照+评论+结论+有效引用）。"""
    now = time.time()
    session_repo.create(Session(
        session_id=session_id, name=f"场次{session_id}", platform="douyin",
        room_id=room_id, created_at=now, updated_at=now,
    ))
    snap_id = f"snap_{session_id}"
    run_id = f"run_{session_id}"
    # 1) run 先建（snapshot_id 留空）→ 2) 建快照（FK 指向 run）→ 3) 回填 run.snapshot_id
    run_repo.create(Run(
        run_id=run_id, session_id=session_id, run_type="theme_analysis",
        status="succeeded", started_at=now,
    ))
    snapshot_repo.create(
        Snapshot(snapshot_id=snap_id, session_id=session_id, run_id=run_id,
                 total_in_range=len(keys), analyzed_count=len(keys), truncated=0,
                 sampling_policy="none", coverage_json="{}", payload_sha256="x",
                 created_at=now),
        [SnapshotComment(snapshot_id=snap_id, selection_key=k,
                         author_name_masked="用户x", content=f"评论{k}", occurred_at=now + i)
         for i, k in enumerate(keys)],
    )
    with engine.begin() as conn:
        conn.execute(sa.update(dbm.runs).where(dbm.runs.c.run_id == run_id)
                     .values(snapshot_id=snap_id))
    for ordinal, th in enumerate(themes):
        cid = f"conc_{session_id}_{ordinal:03d}"
        conclusion_repo.create({
            "conclusion_id": cid, "run_id": run_id, "snapshot_id": snap_id,
            "type": "theme", "ordinal": ordinal, "title": th["label"],
            "summary": th["summary"], "salience": "medium",
            "evidence_status": "sufficient", "support_status": "unchecked", "created_at": now,
        })
        for k in th["valid_keys"]:
            citation_repo.create({
                "citation_id": f"cit_{cid[-8:]}_{k}", "conclusion_id": cid,
                "selection_key": k, "status": "valid", "reason": None, "checked_at": now,
            })


def _seed_two_sessions(engine, session_repo, run_repo, snapshot_repo,
                       conclusion_repo, citation_repo):
    _seed_theme_session(engine, session_repo, run_repo, snapshot_repo, conclusion_repo,
                        citation_repo, "ses_a", "ROOM-X",
                        keys=["c001", "c002"],
                        themes=[{"label": "尺码", "summary": "问尺码", "valid_keys": ["c001"]}])
    _seed_theme_session(engine, session_repo, run_repo, snapshot_repo, conclusion_repo,
                        citation_repo, "ses_b", "ROOM-X",
                        keys=["c003", "c004"],
                        themes=[{"label": "价格", "summary": "问价格", "valid_keys": ["c003"]}])


# ============================================================
# tests
# ============================================================

class TestCompareSuccess:
    def test_submit_then_execute_succeeded(self, svc, engine, session_repo, run_repo,
                                           snapshot_repo, conclusion_repo, citation_repo,
                                           compare_repo, prompt_loader):
        _seed_two_sessions(engine, session_repo, run_repo, snapshot_repo,
                           conclusion_repo, citation_repo)
        cid = svc.submit_compare(["ses_a", "ses_b"], compare_question="主题变化")
        assert cid.startswith("cmp_")
        run = svc.execute_compare(cid)
        assert run["status"] == "succeeded"
        assert run["summary"]  # fixture summary 已记录
        assert run["item_count"] == 2
        assert run["model_id"] == "fake"
        entry = prompt_loader.load("compare_merge")
        assert run["prompt_id"] == "compare_merge"
        assert run["prompt_version"] is not None
        assert int(run["prompt_version"]) == entry.version
        assert run["prompt_sha256"] == entry.sha256
        # 结论 + 引用落库
        conclusions = compare_repo.list_conclusions(cid)
        assert len(conclusions) == 2
        assert {c["category"] for c in conclusions} == {"common", "appeared"}
        citations = compare_repo.list_citations_by_run(cid)
        assert len(citations) >= 3  # fixture 引用 c001/c003/c004，全 valid
        assert all(c["status"] == "valid" for c in citations)

    def test_get_compare_聚合与覆盖率(self, svc, engine, session_repo, run_repo,
                                    snapshot_repo, conclusion_repo, citation_repo):
        _seed_two_sessions(engine, session_repo, run_repo, snapshot_repo,
                           conclusion_repo, citation_repo)
        cid = svc.submit_compare(["ses_a", "ses_b"])
        svc.execute_compare(cid)
        result = svc.get_compare(cid)
        assert result["compare_run"]["compare_run_id"] == cid
        assert {i["session_id"] for i in result["inputs"]} == {"ses_a", "ses_b"}
        # 覆盖率 = 各场快照评论数（ses_a 2 条、ses_b 2 条）
        assert result["coverage"]["ses_a"] == 2
        assert result["coverage"]["ses_b"] == 2
        assert len(result["conclusions"]) == 2
        # 每条结论带 citations
        assert all("citations" in c for c in result["conclusions"])


class TestCompareFailClosed:
    def test_契约错误_不持久化半成品(self, svc, engine, session_repo, run_repo,
                                   snapshot_repo, conclusion_repo, citation_repo,
                                   compare_repo, fake_model):
        _seed_two_sessions(engine, session_repo, run_repo, snapshot_repo,
                           conclusion_repo, citation_repo)
        fake_model.set_forced_error(ModelErrorKind.CONTRACT_ERROR)
        cid = svc.submit_compare(["ses_a", "ses_b"])
        run = svc.execute_compare(cid)
        assert run["status"] == "failed"
        assert run["error_kind"] == ModelErrorKind.CONTRACT_ERROR.value
        # fail-closed：无结论、无引用
        assert compare_repo.list_conclusions(cid) == []
        assert compare_repo.list_citations_by_run(cid) == []

    def test_缺主题分析_拒绝且不创建run(self, svc, engine, session_repo, run_repo,
                                      snapshot_repo, conclusion_repo, citation_repo,
                                      compare_repo):
        _seed_two_sessions(engine, session_repo, run_repo, snapshot_repo,
                           conclusion_repo, citation_repo)
        # ses_c 没有任何主题分析 run
        session_repo.create(Session(session_id="ses_c", name="空场", platform="douyin",
                                    room_id="ROOM-X", created_at=time.time(), updated_at=time.time()))
        with pytest.raises(ComparePreconditionError):
            svc.submit_compare(["ses_a", "ses_c"])
        assert compare_repo.list_by_room("ROOM-X") == []


class TestCompareIdempotency:
    def test_相同输入返回同一run(self, svc, engine, session_repo, run_repo,
                                snapshot_repo, conclusion_repo, citation_repo, compare_repo):
        _seed_two_sessions(engine, session_repo, run_repo, snapshot_repo,
                           conclusion_repo, citation_repo)
        cid1 = svc.submit_compare(["ses_a", "ses_b"])
        # 顺序不同但集合相同 → 同一幂等键
        cid2 = svc.submit_compare(["ses_b", "ses_a"])
        assert cid1 == cid2
        assert len(compare_repo.list_by_room("ROOM-X")) == 1


class TestCompareRetryRecording:
    def test_gateway重试结果透传记录attempts(self, engine, session_repo, run_repo,
                                           snapshot_repo, conclusion_repo, citation_repo,
                                           evidence_svc, prompt_loader, compare_repo):
        """重试机制在 gateway 内部；T7 只负责透传 result.attempts 到观测字段。"""
        _seed_two_sessions(engine, session_repo, run_repo, snapshot_repo,
                           conclusion_repo, citation_repo)

        class _RetryStub:
            def call_structured(self, prompt_text, output_schema, *, chunk_no=None,
                                chunk_count=None, prompt_id=None, prompt_version=None):
                return ModelCallResult(
                    success=True,
                    parsed=CompareMergeOutput(
                        summary="stub",
                        items=[{"category": "common", "label": "x", "summary": "y",
                                "evidence": [{"session_id": "ses_a", "selection_keys": ["c001"]}]}],
                    ),
                    error_kind=None, attempts=3, duration_ms=99, model_id="fake", fake=True,
                )

        svc = CompareAppService(
            compare_repo=compare_repo, session_repo=session_repo, run_repo=run_repo,
            snapshot_repo=snapshot_repo, conclusion_repo=conclusion_repo,
            citation_repo=citation_repo, evidence_svc=evidence_svc,
            model_gateway=_RetryStub(), prompt_loader=prompt_loader,
        )
        cid = svc.submit_compare(["ses_a", "ses_b"])
        run = svc.execute_compare(cid)
        assert run["status"] == "succeeded"
        # stage_ms_json 以 JSON 字符串存储（Text 列），消费方解析
        assert json.loads(run["stage_ms_json"])["model_attempts"] == 3


class TestCompareValidation:
    def test_非同房间拒绝(self, svc, engine, session_repo, run_repo, snapshot_repo,
                         conclusion_repo, citation_repo):
        _seed_two_sessions(engine, session_repo, run_repo, snapshot_repo,
                           conclusion_repo, citation_repo)
        _seed_theme_session(engine, session_repo, run_repo, snapshot_repo,
                            conclusion_repo, citation_repo, "ses_y", "ROOM-Y",
                            keys=["c100"], themes=[{"label": "L", "summary": "s", "valid_keys": ["c100"]}])
        with pytest.raises(CompareValidationError):
            svc.submit_compare(["ses_a", "ses_y"])

    @pytest.mark.parametrize("n", [1, 6])
    def test_场次数量越界(self, svc, n):
        with pytest.raises(CompareValidationError):
            svc.submit_compare([f"s{i}" for i in range(n)])

    def test_未知场次拒绝(self, svc, engine, session_repo):
        # 至少 2 场才过数量校验，然后命中未知场次
        with pytest.raises(ComparePreconditionError):
            svc.submit_compare(["nope1", "nope2"])

    def test_get_compare_未知id_404(self, svc):
        with pytest.raises(CompareNotFoundError):
            svc.get_compare("cmp_does_not_exist")
