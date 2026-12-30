"""DEV-32 T4：对比前置查询能力的仓储层测试。

覆盖：
- SessionRepository.find_by_room_id：按房列场、未知房返回空、按 updated_at 倒序、limit。
- RunRepository.find_latest_succeeded_theme_by_session：取最近一条 succeeded 主题分析，
  跳过非 succeeded、跳过非 theme、跨场不串、无则 None。

注意：runs.session_id 是 NOT NULL 外键，插 run 前必须先建 session（与 T3 同坑）。
"""
from __future__ import annotations

import time

import pytest
import sqlalchemy as sa

from liveinsight.adapters.db import models as dbm
from liveinsight.adapters.db.repositories import SqlRunRepository, SqlSessionRepository
from liveinsight.domain.models import Run, Session


@pytest.fixture()
def engine():
    e = sa.create_engine("sqlite:///:memory:", echo=False)
    dbm.metadata.create_all(e)
    return e


@pytest.fixture()
def session_repo(engine):
    return SqlSessionRepository(engine)


@pytest.fixture()
def run_repo(engine):
    return SqlRunRepository(engine)


def _mk_session(session_id: str, name: str, room_id: str | None, updated_at: float) -> Session:
    return Session(
        session_id=session_id, name=name, platform="douyin", room_id=room_id,
        started_at=None, ended_at=None, note=None,
        created_at=updated_at, updated_at=updated_at, alias=None,
    )


class TestFindByRoomId:
    def test_只返回匹配房间且按updated_at倒序(self, session_repo):
        now = time.time()
        session_repo.create(_mk_session("s1", "场1", "ROOM-A", now - 30))
        session_repo.create(_mk_session("s2", "场2", "ROOM-A", now - 10))  # 最新
        session_repo.create(_mk_session("s3", "场3", "ROOM-B", now))
        got = session_repo.find_by_room_id("ROOM-A")
        assert [s.session_id for s in got] == ["s2", "s1"]
        assert all(s.room_id == "ROOM-A" for s in got)

    def test_未知房间返回空列表(self, session_repo):
        session_repo.create(_mk_session("s1", "场1", "ROOM-A", time.time()))
        assert session_repo.find_by_room_id("NOPE") == []

    def test_room_id为None的场次不会被任意过滤命中(self, session_repo):
        """空 room 不算同房间（BR-32-01）：传任意 room_id 都不命中 NULL 行。"""
        now = time.time()
        session_repo.create(_mk_session("s1", "场1", None, now))
        assert session_repo.find_by_room_id("ROOM-A") == []

    def test_可带limit(self, session_repo):
        now = time.time()
        for i in range(3):
            session_repo.create(_mk_session(f"s{i}", f"场{i}", "ROOM-A", now - i))
        got = session_repo.find_by_room_id("ROOM-A", limit=2)
        assert len(got) == 2
        assert got[0].session_id == "s0"  # updated_at 最大（now - 0）


class TestFindLatestSucceededThemeBySession:
    def test_取最近一条succeeded主题分析_跳过failed和qa(self, run_repo, session_repo):
        session_repo.create(_mk_session("S_A", "场", "R", time.time()))
        now = time.time()
        run_repo.create(Run(run_id="r1", session_id="S_A", run_type="theme_analysis",
                            status="succeeded", started_at=now - 30))
        run_repo.create(Run(run_id="r2", session_id="S_A", run_type="theme_analysis",
                            status="failed", started_at=now - 5))  # 最新但 failed → 跳过
        run_repo.create(Run(run_id="r3", session_id="S_A", run_type="theme_analysis",
                            status="succeeded", started_at=now - 20))
        run_repo.create(Run(run_id="r4", session_id="S_A", run_type="qa",
                            status="succeeded", started_at=now))  # qa → 跳过
        got = run_repo.find_latest_succeeded_theme_by_session("S_A")
        assert got is not None
        # succeeded theme 里 started_at 最大的是 r3 (now-20)，不是 r1 (now-30)
        assert got.run_id == "r3"

    def test_没有succeeded主题分析返回None(self, run_repo, session_repo):
        session_repo.create(_mk_session("S_A", "场", "R", time.time()))
        now = time.time()
        run_repo.create(Run(run_id="r1", session_id="S_A", run_type="theme_analysis",
                            status="failed", started_at=now))
        run_repo.create(Run(run_id="r2", session_id="S_A", run_type="qa",
                            status="succeeded", started_at=now + 1))
        assert run_repo.find_latest_succeeded_theme_by_session("S_A") is None

    def test_跨场不串(self, run_repo, session_repo):
        session_repo.create(_mk_session("S_A", "场A", "R", time.time()))
        session_repo.create(_mk_session("S_B", "场B", "R", time.time()))
        now = time.time()
        run_repo.create(Run(run_id="rA", session_id="S_A", run_type="theme_analysis",
                            status="succeeded", started_at=now))
        run_repo.create(Run(run_id="rB", session_id="S_B", run_type="theme_analysis",
                            status="succeeded", started_at=now + 10))
        got = run_repo.find_latest_succeeded_theme_by_session("S_A")
        assert got.run_id == "rA"
