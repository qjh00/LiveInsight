"""DEV-31 T3：runs 线程字段读写 + 线程判定查询仓储测试（先红后绿）。

覆盖（specs/dev-31-multi-turn-qa.md §三 规则 1/3/9）：
  - Run 创建/读取携带 thread_id / turn_no / question（旧数据三字段为 None）
  - find_latest_qa_in_scope：同场次同范围最近一条 QA run（任意状态，含 failed）
  - list_by_thread：线程内全部 run 按 turn_no 升序（上下文组装用）

用内存 SQLite + metadata.create_all（与 test_run_repository_filter.py 同模式）。
"""
from __future__ import annotations

import time

import pytest
import sqlalchemy as sa

from liveinsight.adapters.db import models as dbm
from liveinsight.adapters.db.repositories import SqlRunRepository
from liveinsight.domain.models import Run


@pytest.fixture()
def engine():
    e = sa.create_engine("sqlite:///:memory:", echo=False)
    dbm.metadata.create_all(e)
    return e


@pytest.fixture()
def run_repo(engine):
    return SqlRunRepository(engine)


def _run(run_id: str, session: str, run_type: str, status: str, offset: float,
         from_at=None, to_at=None, thread_id=None, turn_no=None, question=None) -> Run:
    return Run(
        run_id=run_id, session_id=session, run_type=run_type, status=status,
        started_at=time.time() + offset,
        from_at=from_at, to_at=to_at,
        thread_id=thread_id, turn_no=turn_no, question=question,
    )


class TestRunThreadFields:
    def test_create_get_roundtrip_thread_fields(self, run_repo):
        """thread_id/turn_no/question 落库后读回一致。"""
        run_repo.create(_run(
            "r1", "S_A", "qa", "queued", 0,
            thread_id="thr_abc123def456", turn_no=3, question="那价格问题呢",
        ))
        got = run_repo.get("r1")
        assert got.thread_id == "thr_abc123def456"
        assert got.turn_no == 3
        assert got.question == "那价格问题呢"

    def test_legacy_run_thread_fields_default_none(self, run_repo):
        """旧数据（不带线程字段）→ 三字段为 None，不报错。"""
        run_repo.create(_run("r0", "S_A", "theme", "succeeded", 0))
        got = run_repo.get("r0")
        assert got.thread_id is None
        assert got.turn_no is None
        assert got.question is None


class TestFindLatestQaInScope:
    def test_returns_latest_qa_in_same_scope(self, run_repo):
        """同场次同范围多条 QA run → 返回最近一条（started_at 最大）。"""
        run_repo.create(_run("r1", "S_A", "qa", "succeeded", 10,
                             thread_id="thr_a", turn_no=1))
        run_repo.create(_run("r2", "S_A", "qa", "failed", 20,
                             thread_id="thr_a", turn_no=2))
        got = run_repo.find_latest_qa_in_scope("S_A", None, None)
        assert got is not None
        assert got.run_id == "r2"

    def test_includes_non_succeeded_runs(self, run_repo):
        """线程判定口径：failed/empty 等非终态成功的 run 也延续线程归属。"""
        run_repo.create(_run("r1", "S_A", "qa", "failed", 10,
                             thread_id="thr_a", turn_no=1))
        got = run_repo.find_latest_qa_in_scope("S_A", None, None)
        assert got is not None and got.run_id == "r1"

    def test_scope_mismatch_excluded(self, run_repo):
        """场次/范围不同 → 不命中。"""
        run_repo.create(_run("r1", "S_A", "qa", "succeeded", 10,
                             from_at=100.0, to_at=200.0, thread_id="thr_a"))
        assert run_repo.find_latest_qa_in_scope("S_B", 100.0, 200.0) is None
        assert run_repo.find_latest_qa_in_scope("S_A", 100.0, 300.0) is None
        assert run_repo.find_latest_qa_in_scope("S_A", None, None) is None

    def test_none_range_matches_only_none_range(self, run_repo):
        """双 None 范围只与双 None 命中，不与具体范围混用。"""
        run_repo.create(_run("r1", "S_A", "qa", "succeeded", 10, thread_id="thr_a"))
        run_repo.create(_run("r2", "S_A", "qa", "succeeded", 20,
                             from_at=100.0, to_at=200.0, thread_id="thr_b"))
        got = run_repo.find_latest_qa_in_scope("S_A", None, None)
        assert got is not None and got.run_id == "r1"

    def test_theme_runs_excluded(self, run_repo):
        """只看 run_type=qa；主题分析不参与线程判定。"""
        run_repo.create(_run("r1", "S_A", "theme", "succeeded", 10))
        assert run_repo.find_latest_qa_in_scope("S_A", None, None) is None

    def test_no_run_returns_none(self, run_repo):
        assert run_repo.find_latest_qa_in_scope("S_A", None, None) is None


class TestListByThread:
    def test_returns_runs_ordered_by_turn_no_asc(self, run_repo):
        """线程内全部 run 按 turn_no 升序（上下文组装口径）。"""
        run_repo.create(_run("r3", "S_A", "qa", "succeeded", 30,
                             thread_id="thr_a", turn_no=3, question="q3"))
        run_repo.create(_run("r1", "S_A", "qa", "succeeded", 10,
                             thread_id="thr_a", turn_no=1, question="q1"))
        run_repo.create(_run("r2", "S_A", "qa", "failed", 20,
                             thread_id="thr_a", turn_no=2, question="q2"))
        runs = run_repo.list_by_thread("thr_a")
        assert [r.run_id for r in runs] == ["r1", "r2", "r3"]
        assert [r.question for r in runs] == ["q1", "q2", "q3"]

    def test_other_threads_excluded(self, run_repo):
        run_repo.create(_run("r1", "S_A", "qa", "succeeded", 10,
                             thread_id="thr_a", turn_no=1))
        run_repo.create(_run("r2", "S_A", "qa", "succeeded", 20,
                             thread_id="thr_b", turn_no=1))
        runs = run_repo.list_by_thread("thr_a")
        assert [r.run_id for r in runs] == ["r1"]

    def test_unknown_thread_returns_empty(self, run_repo):
        assert run_repo.list_by_thread("thr_none") == []
