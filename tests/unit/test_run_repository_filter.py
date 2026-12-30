"""DEV-17 RunRepository 列表筛选方法测试。"""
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


class TestRunRepositoryFilter:
    """list_all / list_by_session_with_filter / count_* 4 个新方法。"""

    def _insert_runs(self, run_repo):
        """造 5 条 run：混合 session / run_type / status / 时间。"""
        now = time.time()
        def mk(i, session, run_type, status, offset):
            return Run(
                run_id=f"r{i}", session_id=session, run_type=run_type,
                status=status, started_at=now + offset,
            )
        run_repo.create(mk(1, "S_A", "theme", "succeeded", 10))
        run_repo.create(mk(2, "S_A", "theme", "failed",   5))
        run_repo.create(mk(3, "S_A", "qa",     "succeeded", 20))
        run_repo.create(mk(4, "S_B", "theme",  "running",  15))
        run_repo.create(mk(5, "S_B", "qa",     "queued",   25))

    def test_list_all_ordered_by_started_at_desc(self, run_repo):
        self._insert_runs(run_repo)
        items = run_repo.list_all()
        assert len(items) == 5
        # 倒序：started_at 最大的（offset=25）在最前
        assert items[0].run_id == "r5"
        assert items[-1].run_id == "r2"  # offset=5 最小

    def test_list_all_filter_by_run_type(self, run_repo):
        self._insert_runs(run_repo)
        items = run_repo.list_all(run_type="theme")
        assert len(items) == 3
        assert {r.run_id for r in items} == {"r1", "r2", "r4"}

    def test_list_all_filter_by_status(self, run_repo):
        self._insert_runs(run_repo)
        items = run_repo.list_all(status="succeeded")
        assert len(items) == 2
        assert {r.run_id for r in items} == {"r1", "r3"}

    def test_list_all_pagination(self, run_repo):
        self._insert_runs(run_repo)
        page1 = run_repo.list_all(limit=2, offset=0)
        page2 = run_repo.list_all(limit=2, offset=2)
        assert len(page1) == 2
        assert len(page2) == 2
        # 不重叠
        assert {r.run_id for r in page1} & {r.run_id for r in page2} == set()

    def test_list_by_session_with_filter(self, run_repo):
        self._insert_runs(run_repo)
        # S_A 有 3 条（r1 theme+success, r2 theme+failed, r3 qa+success）
        items = run_repo.list_by_session_with_filter("S_A")
        assert len(items) == 3
        # S_A + theme → 2 条
        items2 = run_repo.list_by_session_with_filter("S_A", run_type="theme")
        assert len(items2) == 2
        # S_A + theme + succeeded → 1 条
        items3 = run_repo.list_by_session_with_filter("S_A", run_type="theme", status="succeeded")
        assert len(items3) == 1
        assert items3[0].run_id == "r1"

    def test_count_methods(self, run_repo):
        self._insert_runs(run_repo)
        assert run_repo.count_all() == 5
        assert run_repo.count_all(run_type="theme") == 3
        assert run_repo.count_all(status="failed") == 1
        assert run_repo.count_by_session("S_A") == 3
        assert run_repo.count_by_session("S_B") == 2
