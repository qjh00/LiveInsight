"""DEV-31 T5：QAAppService.submit_qa 线程归属 + 同线程幂等（先红后绿）。

覆盖（specs/dev-31-multi-turn-qa.md §六 + §三 规则 1/6/7）：
  - test_submit_idempotent_same_question_in_thread：同线程同问题哈希重复提交（queued/running）
    → 返回已有 run_id（A-31-01-4）
  - test_submit_different_question_not_blocked：同线程不同问题 → 新建 run（互不阻塞语义不变）
  - test_submit_persists_thread_fields：thread_id/turn_no/question 落库（T6 可观测）
  - test_submit_thread_depth_limit：第 11 轮拒绝（ThreadDepthError，A-31-01-7）
  - test_submit_depth_full_same_question_still_idempotent：满 10 轮时同问题幂等重提
    不算新轮次，返回已有 run（规则 7 优先于规则 6 的重叠口径）

用内存 SQLite + metadata.create_all（与 test_run_repository_thread.py 同模式）；
submit_qa 只依赖 run_repo，其余依赖传 None。
"""
from __future__ import annotations

import pytest
import sqlalchemy as sa

from liveinsight.adapters.db import models as dbm
from liveinsight.adapters.db.repositories import SqlRunRepository
from liveinsight.application.qa import QAAppService
from liveinsight.domain.qa_rules import ThreadDepthError


@pytest.fixture()
def engine():
    e = sa.create_engine("sqlite:///:memory:", echo=False)
    dbm.metadata.create_all(e)
    return e


@pytest.fixture()
def run_repo(engine):
    return SqlRunRepository(engine)


@pytest.fixture()
def svc(run_repo) -> QAAppService:
    return QAAppService(
        run_repo=run_repo,
        snapshot_repo=None,
        comment_repo=None,
        run_chunk_repo=None,
        conclusion_repo=None,
        citation_repo=None,
        pipeline=None,
    )


SESSION = "ses_thread01"


class TestSubmitThread:
    def test_submit_idempotent_same_question_in_thread(self, svc, run_repo):
        """同线程同问题哈希重复提交（queued/running）→ 返回已有 run_id，不重复建 run。"""
        rid1 = svc.submit_qa(
            session_id=SESSION, from_at=None, to_at=None, question="价格怎么样？"
        )
        rid2 = svc.submit_qa(
            session_id=SESSION, from_at=None, to_at=None, question="价格怎么样？"
        )
        assert rid1 == rid2, "同线程同问题重复提交必须短路返回已有 run"
        runs = run_repo.list_by_session(SESSION)
        assert len(runs) == 1, "幂等短路不应创建第二个 run"

    def test_submit_different_question_not_blocked(self, svc, run_repo):
        """同线程不同问题 → 各自新建 run，互不阻塞（原语义不变）。"""
        rid1 = svc.submit_qa(
            session_id=SESSION, from_at=None, to_at=None, question="价格怎么样？"
        )
        rid2 = svc.submit_qa(
            session_id=SESSION, from_at=None, to_at=None, question="尺码怎么选？"
        )
        assert rid1 != rid2
        r1, r2 = run_repo.get(rid1), run_repo.get(rid2)
        assert r1.thread_id and r2.thread_id == r1.thread_id, "同场次同范围应延续线程"
        assert (r1.turn_no, r2.turn_no) == (1, 2)

    def test_submit_persists_thread_fields(self, svc, run_repo):
        """首轮：thread_id 前缀 thr_、turn_no=1、question 原文落库。"""
        rid = svc.submit_qa(
            session_id=SESSION, from_at=100.0, to_at=200.0, question="观众最关心什么？"
        )
        run = run_repo.get(rid)
        assert run.thread_id.startswith("thr_")
        assert run.turn_no == 1
        assert run.question == "观众最关心什么？"

    def test_submit_thread_depth_limit(self, svc):
        """第 11 轮提交 → ThreadDepthError，提示开新线程（A-31-01-7）。"""
        for i in range(10):
            svc.submit_qa(
                session_id=SESSION, from_at=None, to_at=None,
                question=f"第{i + 1}轮的问题内容",
            )
        with pytest.raises(ThreadDepthError) as exc:
            svc.submit_qa(
                session_id=SESSION, from_at=None, to_at=None, question="第11轮的问题内容"
            )
        assert "新线程" in str(exc.value)

    def test_submit_depth_full_same_question_still_idempotent(self, svc, run_repo):
        """满 10 轮时同问题幂等重提（仍在跑）→ 返回已有 run，不按第 11 轮拒绝。"""
        for i in range(9):
            svc.submit_qa(
                session_id=SESSION, from_at=None, to_at=None,
                question=f"第{i + 1}轮的问题内容",
            )
        rid10 = svc.submit_qa(
            session_id=SESSION, from_at=None, to_at=None, question="第10轮的问题内容"
        )
        rid_again = svc.submit_qa(
            session_id=SESSION, from_at=None, to_at=None, question="第10轮的问题内容"
        )
        assert rid_again == rid10, "规则 7 幂等短路优先于规则 6 深度拒绝"
