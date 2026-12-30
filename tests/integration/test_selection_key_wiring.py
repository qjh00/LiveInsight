"""selection_key 管线接线回归测试（真实模型暴露缺陷，先红后绿）。

背景（2026-12-10 真机暴露）：提示词里每条评论挂 `"selection_key"` 标签，
但 analysis.py / qa.py 传给管线的评论字典缺 selection_key →
prompt_assembler 回退用 comment_id 顶替（标签与值错位）→
真实模型如实引用 comment_id → 证据校验比对快照短键（c000001 式）全判非法
→ 永远"证据不足"、引用全 invalid。假模型夹具写死 c000001 式键，掩盖了断点。

本文件用"回声管线"（忠实引用所见之键，等价于真实模型行为）复现该缺陷，
断言两条链路（主题分析 / 问答）：
  1. 传给管线的每条评论字典必须带 selection_key（c000001 式，与快照一致）；
  2. 模型回声引用后落库的 citations 全部 valid。
"""
from __future__ import annotations

import re
import time

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import Engine

from liveinsight.adapters.db.repositories import (
    SqlCitationRepository,
    SqlConclusionRepository,
    SqlRunRepository,
    SqlSnapshotRepository,
)
from liveinsight.adapters.db.run_chunk_repository import SqlRunChunkRepository
from liveinsight.application.analysis import AnalysisAppService, AnalysisSettings
from liveinsight.application.analysis_pipeline import AnalysisResult
from liveinsight.application.evidence_service import EvidenceService
from liveinsight.application.qa import QAAppService

SELECTION_KEY_RE = re.compile(r"^c\d{6}$")


# ============================================================
# 替身：回声管线（忠实引用提示词里看到的键，等价真实模型行为）
# ============================================================

class EchoPipeline:
    """记录收到的评论字典；返回"引用所见之键"的 Map/Reduce 输出。"""

    def __init__(self) -> None:
        self.captured: list[list[dict]] = []

    # DEV-34 RAG：兼容 AnalysisPipeline 的新接口（空实现）
    def set_history_context(self, history: str) -> None:
        self._history = history

    # 提示词层看到的键（prompt_assembler 的取值顺序：selection_key 优先，回退 comment_id）
    @staticmethod
    def _seen_keys(comments: list[dict]) -> list[str]:
        return [c.get("selection_key") or c.get("comment_id", "?") for c in comments]

    def run_theme_analysis(self, snapshot_id, snapshot_comments, **kwargs) -> AnalysisResult:
        self.captured.append(list(snapshot_comments))
        keys = self._seen_keys(snapshot_comments)
        return self._result(snapshot_id, keys, kind="theme")

    def run_qa_analysis(self, snapshot_id, snapshot_comments, question, **kwargs) -> AnalysisResult:
        self.captured.append(list(snapshot_comments))
        keys = self._seen_keys(snapshot_comments)
        return self._result(snapshot_id, keys, kind="qa", question=question)

    def _result(self, snapshot_id, keys, kind, question="") -> AnalysisResult:
        cited = keys[:3]
        if kind == "theme":
            item = {"theme_id": "t1", "label": "价格", "summary": "s", "evidence_keys": cited}
            map_out = [{"chunk_id": 1, "themes": [item]}]
            reduce_out = {"themes": [item]}
        else:
            item = {"question": question, "answer_summary": "A", "evidence_keys": cited}
            map_out = [{"chunk_id": 1, "answers": [item]}]
            reduce_out = {"answers": [item]}
        return AnalysisResult(
            success=True,
            snapshot_id=snapshot_id,
            chunk_plan=None,
            map_outputs=map_out,
            reduce_output=reduce_out,
            model_id="echo-model",
            failed_stage=None,
            error_kind=None,
            error_detail=None,
            duration_ms=1,
            fake=True,
        )


class FakeCommentRepository:
    """内存评论仓储：comment_id 刻意用 c_ 前缀 12 位十六进制（真实格式），与 c000001 短键可区分。"""

    def __init__(self, count: int = 30) -> None:
        base = time.time() - 3600 * 24
        self._comments = [
            {
                "comment_id": f"c_{i+1:012x}",
                "session_id": "SessKey1",
                "author_name_masked": f"用户{i%5}",
                "content": f"评论内容 {i+1}",
                "occurred_at": base + i * 30,
                "message_id": f"msg_{i+1}",
                "channel_id": "chan_key1",
                "author_id": f"u{i%5}",
                "source": "mock",
                "source_type": "mock",
            }
            for i in range(count)
        ]
        self._from_at = base
        self._to_at = base + count * 30 + 60

    def count_range(self, session_id, from_at, to_at) -> int:
        return len(self._comments)

    def fetch_range(self, session_id, from_at, to_at) -> list[dict]:
        return [dict(c) for c in self._comments]


# ============================================================
# fixtures
# ============================================================

@pytest.fixture()
def engine() -> Engine:
    e = sa.create_engine("sqlite:///:memory:", echo=False)
    from liveinsight.adapters.db import models as dbm
    dbm.metadata.create_all(e)
    return e


@pytest.fixture()
def repos(engine):
    return {
        "run_repo": SqlRunRepository(engine),
        "run_chunk_repo": SqlRunChunkRepository(engine),
        "snapshot_repo": SqlSnapshotRepository(engine),
        "conclusion_repo": SqlConclusionRepository(engine),
        "citation_repo": SqlCitationRepository(engine),
    }


@pytest.fixture()
def comments() -> FakeCommentRepository:
    return FakeCommentRepository(count=30)


@pytest.fixture()
def echo_pipeline() -> EchoPipeline:
    return EchoPipeline()


@pytest.fixture()
def settings() -> AnalysisSettings:
    return AnalysisSettings(
        max_range_comments=5000, chunk_target=1000, chunk_cap=1200, chunk_max=20
    )


def _citations(repos, run_id) -> list[dict]:
    out: list[dict] = []
    for c in repos["conclusion_repo"].list_by_run(run_id):
        out.extend(repos["citation_repo"].list_by_conclusion(c["conclusion_id"]))
    return out


# ============================================================
# 主题分析链路
# ============================================================

class TestThemeSelectionKeyWiring:
    def test_theme_pipeline_receives_snapshot_selection_keys(
        self, repos, comments, echo_pipeline, settings
    ):
        svc = AnalysisAppService(
            run_repo=repos["run_repo"],
            snapshot_repo=repos["snapshot_repo"],
            comment_repo=comments,
            run_chunk_repo=repos["run_chunk_repo"],
            conclusion_repo=repos["conclusion_repo"],
            citation_repo=repos["citation_repo"],
            pipeline=echo_pipeline,
            evidence_svc=EvidenceService(),
            settings=settings,
        )
        run_id = svc.submit_theme_analysis(
            session_id="SessKey1", from_at=comments._from_at, to_at=comments._to_at
        )
        svc.execute_run(run_id)

        seen = [c for chunk in echo_pipeline.captured for c in chunk]
        assert seen, "管线必须收到评论字典"
        for c in seen:
            key = c.get("selection_key")
            assert key and SELECTION_KEY_RE.match(key), (
                f"传给管线的评论缺 c000001 式 selection_key，实际：{key!r}"
            )

    def test_theme_citations_valid_when_model_echoes_shown_keys(
        self, repos, comments, echo_pipeline, settings
    ):
        svc = AnalysisAppService(
            run_repo=repos["run_repo"],
            snapshot_repo=repos["snapshot_repo"],
            comment_repo=comments,
            run_chunk_repo=repos["run_chunk_repo"],
            conclusion_repo=repos["conclusion_repo"],
            citation_repo=repos["citation_repo"],
            pipeline=echo_pipeline,
            evidence_svc=EvidenceService(),
            settings=settings,
        )
        run_id = svc.submit_theme_analysis(
            session_id="SessKey1", from_at=comments._from_at, to_at=comments._to_at
        )
        run = svc.execute_run(run_id)
        assert run.status == "succeeded"

        citations = _citations(repos, run_id)
        assert citations, "必须落库引用"
        bad = [c for c in citations if c.get("status") != "valid"]
        assert not bad, f"模型如实引用所见之键时引用必须全部 valid，实际非法：{bad}"


# ============================================================
# 问答链路
# ============================================================

class TestQASelectionKeyWiring:
    def test_qa_pipeline_receives_snapshot_selection_keys(
        self, repos, comments, echo_pipeline, settings
    ):
        svc = QAAppService(
            run_repo=repos["run_repo"],
            snapshot_repo=repos["snapshot_repo"],
            comment_repo=comments,
            run_chunk_repo=repos["run_chunk_repo"],
            conclusion_repo=repos["conclusion_repo"],
            citation_repo=repos["citation_repo"],
            pipeline=echo_pipeline,
            evidence_svc=EvidenceService(),
            settings=settings,
        )
        run_id = svc.submit_qa(
            session_id="SessKey1",
            from_at=comments._from_at,
            to_at=comments._to_at,
            question="观众最关心什么",
        )
        svc.execute_run(run_id, question="观众最关心什么")

        seen = [c for chunk in echo_pipeline.captured for c in chunk]
        assert seen, "管线必须收到评论字典"
        for c in seen:
            key = c.get("selection_key")
            assert key and SELECTION_KEY_RE.match(key), (
                f"传给管线的评论缺 c000001 式 selection_key，实际：{key!r}"
            )

    def test_qa_citations_valid_when_model_echoes_shown_keys(
        self, repos, comments, echo_pipeline, settings
    ):
        svc = QAAppService(
            run_repo=repos["run_repo"],
            snapshot_repo=repos["snapshot_repo"],
            comment_repo=comments,
            run_chunk_repo=repos["run_chunk_repo"],
            conclusion_repo=repos["conclusion_repo"],
            citation_repo=repos["citation_repo"],
            pipeline=echo_pipeline,
            evidence_svc=EvidenceService(),
            settings=settings,
        )
        run_id = svc.submit_qa(
            session_id="SessKey1",
            from_at=comments._from_at,
            to_at=comments._to_at,
            question="观众最关心什么",
        )
        run = svc.execute_run(run_id, question="观众最关心什么")
        assert run.status == "succeeded"

        citations = _citations(repos, run_id)
        assert citations, "必须落库引用"
        bad = [c for c in citations if c.get("status") != "valid"]
        assert not bad, f"模型如实引用所见之键时引用必须全部 valid，实际非法：{bad}"
