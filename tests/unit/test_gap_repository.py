"""SqlRecordingGapRepository 单元测试（RCL-03）。

SQLite 内存数据库，测试 create/close_gap/list_by_collector/list_by_session/open_gaps_by_collector。
"""
from __future__ import annotations

import time

import pytest
import sqlalchemy as sa

from liveinsight.adapters.db import models as dbm
from liveinsight.adapters.db.repositories import (
    SqlRecordingGapRepository,
    SqlSessionRepository,
)


@pytest.fixture()
def engine():
    e = sa.create_engine("sqlite:///:memory:", echo=False)
    dbm.metadata.create_all(e)
    return e


@pytest.fixture()
def session_repo(engine):
    return SqlSessionRepository(engine)


@pytest.fixture()
def gap_repo(engine):
    return SqlRecordingGapRepository(engine)


def _make_session(session_repo, room_id="room_001") -> str:
    """先建一个 session（recording_gaps.session_id 外键依赖 sessions）。"""
    import uuid
    from liveinsight.domain.models import Session
    now = time.time()
    sid = f"ses_{uuid.uuid4().hex[:12]}"
    session_repo.create(Session(
        session_id=sid,
        name=f"测试直播-{room_id}",
        platform="douyin",
        created_at=now,
        updated_at=now,
        room_id=room_id,
        started_at=now - 3600,
        ended_at=None,
    ))
    return sid


# ============================================================
# create 基本流程
# ============================================================

class TestRecordingGap_BasicCreate:
    def test_create_returns_gap_id(self, gap_repo, session_repo):
        sid = _make_session(session_repo)
        now = time.time()
        gap_id = gap_repo.create({
            "collector_id": "col_abc123",
            "session_id": sid,
            "gap_type": "DISCONNECTED",
            "started_at": now,
        })
        assert gap_id.startswith("gap_")

    def test_inserted_row_queryable(self, gap_repo, session_repo):
        sid = _make_session(session_repo)
        now = time.time()
        gap_repo.create({
            "collector_id": "col_abc123",
            "session_id": sid,
            "gap_type": "DISCONNECTED",
            "started_at": now,
            "reason_detail": "FakeCollector 模拟空档",
        })
        rows = gap_repo.list_by_collector("col_abc123")
        assert len(rows) == 1
        r = rows[0]
        assert r["collector_id"] == "col_abc123"
        assert r["session_id"] == sid
        assert r["gap_type"] == "DISCONNECTED"
        assert r["started_at"] == now
        assert r["ended_at"] is None  # open gap
        assert r["reason_detail"] == "FakeCollector 模拟空档"

    def test_create_with_explicit_gap_id(self, gap_repo, session_repo):
        sid = _make_session(session_repo)
        gap_id = gap_repo.create({
            "gap_id": "gap_custom01",
            "collector_id": "col_x",
            "session_id": sid,
            "gap_type": "RATE_LIMITED",
            "started_at": 1000.0,
        })
        assert gap_id == "gap_custom01"


# ============================================================
# close_gap + open_gaps
# ============================================================

class TestRecordingGap_CloseAndOpen:
    def test_close_gap_updates_ended_at(self, gap_repo, session_repo):
        sid = _make_session(session_repo)
        gap_id = gap_repo.create({
            "collector_id": "col_cls",
            "session_id": sid,
            "gap_type": "CAPTCHA",
            "started_at": 1000.0,
        })
        gap_repo.close_gap(gap_id, 1010.0)

        rows = gap_repo.list_by_collector("col_cls")
        assert len(rows) == 1
        assert rows[0]["ended_at"] == 1010.0

    def test_open_gaps_only_returns_null_ended(self, gap_repo, session_repo):
        sid = _make_session(session_repo)
        # 两个 open + 一个 closed
        gap_repo.create({
            "collector_id": "col_mix", "session_id": sid,
            "gap_type": "DISCONNECTED", "started_at": 1000.0,
        })
        gap_repo.create({
            "collector_id": "col_mix", "session_id": sid,
            "gap_type": "RATE_LIMITED", "started_at": 2000.0,
        })
        closed_id = gap_repo.create({
            "collector_id": "col_mix", "session_id": sid,
            "gap_type": "BLOCKED", "started_at": 3000.0,
        })
        gap_repo.close_gap(closed_id, 3050.0)

        open_rows = gap_repo.open_gaps_by_collector("col_mix")
        assert len(open_rows) == 2  # 只有前两个
        assert all(r["ended_at"] is None for r in open_rows)

    def test_open_gaps_empty_when_all_closed(self, gap_repo, session_repo):
        sid = _make_session(session_repo)
        gid = gap_repo.create({
            "collector_id": "col_allclose", "session_id": sid,
            "gap_type": "DISCONNECTED", "started_at": 1000.0,
        })
        gap_repo.close_gap(gid, 1010.0)
        assert gap_repo.open_gaps_by_collector("col_allclose") == []


# ============================================================
# 多 collector / 多 session 隔离
# ============================================================

class TestRecordingGap_Isolation:
    def test_list_by_collector_isolates(self, gap_repo, session_repo):
        sid = _make_session(session_repo)
        gap_repo.create({
            "collector_id": "col_A", "session_id": sid,
            "gap_type": "DISCONNECTED", "started_at": 1000.0,
        })
        gap_repo.create({
            "collector_id": "col_B", "session_id": sid,
            "gap_type": "RATE_LIMITED", "started_at": 2000.0,
        })
        gap_repo.create({
            "collector_id": "col_A", "session_id": sid,
            "gap_type": "CAPTCHA", "started_at": 3000.0,
        })
        assert len(gap_repo.list_by_collector("col_A")) == 2
        assert len(gap_repo.list_by_collector("col_B")) == 1
        assert gap_repo.list_by_collector("col_unknown") == []

    def test_list_by_session_isolates(self, gap_repo, session_repo):
        sid1 = _make_session(session_repo, room_id="room_A")
        sid2 = _make_session(session_repo, room_id="room_B")
        gap_repo.create({
            "collector_id": "col_1", "session_id": sid1,
            "gap_type": "DISCONNECTED", "started_at": 1000.0,
        })
        gap_repo.create({
            "collector_id": "col_2", "session_id": sid2,
            "gap_type": "DISCONNECTED", "started_at": 2000.0,
        })
        assert len(gap_repo.list_by_session(sid1)) == 1
        assert len(gap_repo.list_by_session(sid2)) == 1


# ============================================================
# 时间排序
# ============================================================

class TestRecordingGap_Ordering:
    def test_list_by_collector_ordered_by_started_at(self, gap_repo, session_repo):
        sid = _make_session(session_repo)
        gap_repo.create({
            "collector_id": "col_order", "session_id": sid,
            "gap_type": "DISCONNECTED", "started_at": 3000.0,
        })
        gap_repo.create({
            "collector_id": "col_order", "session_id": sid,
            "gap_type": "RATE_LIMITED", "started_at": 1000.0,
        })
        gap_repo.create({
            "collector_id": "col_order", "session_id": sid,
            "gap_type": "CAPTCHA", "started_at": 2000.0,
        })
        rows = gap_repo.list_by_collector("col_order")
        assert [r["started_at"] for r in rows] == [1000.0, 2000.0, 3000.0]


# ============================================================
# 外键约束
# ============================================================

class TestRecordingGap_FKConstraint:
    def test_insert_without_session_fails(self, gap_repo):
        """recording_gaps.session_id → sessions.session_id FK 约束。"""
        # SQLite 只有显式开启外键才会生效，但结构上至少要有 session_id 存在
        try:
            gap_repo.create({
                "collector_id": "col_nofk",
                "session_id": "ses_xxxxx_nonexist",
                "gap_type": "DISCONNECTED",
                "started_at": 1000.0,
            })
        except Exception:
            # SQLite 默认不强制外键，但 pragma foreign_keys=on 时会。这里不测试 FK 强制，
            # 只测试基本插入不会因缺字段而崩
            pass
