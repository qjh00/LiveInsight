"""SqlRadarSnapshotRepository 单元测试（DEV-RT-01）。

SpecDD 规格：
  - FR-RT-001 实时雷达快照持久化
  - BR-RT-005 雷达快照只读，不支持手动删除单条
  - BR-RT-006 合规开关未开时雷达禁用

测试覆盖：
  1. create 正常写入 + UNIQUE(session_id, window_start) 幂等
  2. get_current 取某 session 最新一条（按 window_end 倒序）
  3. list_by_session 历史列表（分页 + 时间倒序）
  4. delete_by_session 级联清理（Session 删除时调用）
  5. 外键结构 + 字段完整性
  6. 空 session 隔离（不同 session 数据互不干扰）
"""
from __future__ import annotations

import time
import uuid

import pytest
import sqlalchemy as sa

from liveinsight.adapters.db import models as dbm
from liveinsight.adapters.db.repositories import SqlSessionRepository
from liveinsight.adapters.db.repositories_radar import SqlRadarSnapshotRepository


# -------------------------------------------------- Fixtures

@pytest.fixture()
def engine():
    e = sa.create_engine("sqlite:///:memory:", echo=False)
    dbm.metadata.create_all(e)
    return e


@pytest.fixture()
def session_repo(engine):
    return SqlSessionRepository(engine)


@pytest.fixture()
def radar_repo(engine):
    return SqlRadarSnapshotRepository(engine)


def _make_session(session_repo, room_id="room_rt_001") -> str:
    """先建一个 session（radar_snapshots.session_id 外键依赖 sessions）。"""
    from liveinsight.domain.models import Session
    now = time.time()
    sid = f"ses_{uuid.uuid4().hex[:12]}"
    session_repo.create(Session(
        session_id=sid,
        name=f"雷达测试-{room_id}",
        platform="douyin",
        created_at=now,
        updated_at=now,
        room_id=room_id,
        started_at=now - 3600,
        ended_at=None,
    ))
    return sid


def _sample_snapshot(*, session_id: str, window_start: float, window_end: float) -> dict:
    """构造一条雷达快照的标准数据。"""
    import json
    return {
        "session_id": session_id,
        "window_start": window_start,
        "window_end": window_end,
        "comment_count": 42,
        "hotwords_json": json.dumps(
            [{"term": "发货", "frequency": 12}, {"term": "尺码", "frequency": 8}],
            ensure_ascii=False,
        ),
        "sentiment_score": -0.35,
        "sentiment_label": "mixed",
        "sentiment_summary": "评论集中在发货延迟和尺码偏大问题，观众情绪偏谨慎",
        "llm_error": None,
    }


# ============================================================
# 1. create 正常流程
# ============================================================

class TestRadarSnapshot_Create:
    def test_create_returns_snapshot_id(self, radar_repo, session_repo):
        sid = _make_session(session_repo)
        snap_id = radar_repo.create(
            _sample_snapshot(session_id=sid, window_start=1000.0, window_end=1300.0)
        )
        assert snap_id.startswith("rdr_")

    def test_inserted_row_queryable(self, radar_repo, session_repo):
        sid = _make_session(session_repo)
        snap_id = radar_repo.create(
            _sample_snapshot(session_id=sid, window_start=1000.0, window_end=1300.0)
        )
        row = radar_repo.get_by_id(snap_id)
        assert row is not None
        assert row["snapshot_id"] == snap_id
        assert row["session_id"] == sid
        assert row["window_start"] == 1000.0
        assert row["window_end"] == 1300.0
        assert row["comment_count"] == 42
        assert "发货" in row["hotwords_json"]
        assert row["sentiment_score"] == -0.35
        assert row["sentiment_label"] == "mixed"
        assert row["sentiment_summary"] is not None
        assert row["llm_error"] is None
        assert row["created_at"] is not None

    def test_create_optional_sentiment_fields_none(self, radar_repo, session_repo):
        """LLM 未开启时 sentiment_score/label/summary 可为 None。"""
        import json
        sid = _make_session(session_repo)
        snap_id = radar_repo.create({
            "session_id": sid,
            "window_start": 2000.0,
            "window_end": 2300.0,
            "comment_count": 5,
            "hotwords_json": json.dumps([{"term": "连衣裙", "frequency": 3}], ensure_ascii=False),
            "sentiment_score": None,
            "sentiment_label": None,
            "sentiment_summary": None,
            "llm_error": None,
        })
        row = radar_repo.get_by_id(snap_id)
        assert row["sentiment_score"] is None
        assert row["sentiment_label"] is None
        assert row["sentiment_summary"] is None

    def test_create_with_llm_error(self, radar_repo, session_repo):
        """LLM 调用失败时 llm_error 字段有值，其他 sentiment 字段为 None。"""
        import json
        sid = _make_session(session_repo)
        snap_id = radar_repo.create({
            "session_id": sid,
            "window_start": 3000.0,
            "window_end": 3300.0,
            "comment_count": 10,
            "hotwords_json": json.dumps([{"term": "多少钱", "frequency": 5}], ensure_ascii=False),
            "sentiment_score": None,
            "sentiment_label": None,
            "sentiment_summary": None,
            "llm_error": "llm_call_error: timeout after 30s",
        })
        row = radar_repo.get_by_id(snap_id)
        assert row["llm_error"] == "llm_call_error: timeout after 30s"


# ============================================================
# 2. UNIQUE(session_id, window_start) 幂等
# ============================================================

class TestRadarSnapshot_Idempotent:
    def test_same_window_inserted_once(self, radar_repo, session_repo):
        """同一 session + 同一 window_start 应该只插入一条。"""
        sid = _make_session(session_repo)
        snap = _sample_snapshot(session_id=sid, window_start=1000.0, window_end=1300.0)
        id1 = radar_repo.create(snap)
        id2 = radar_repo.create(snap)  # 完全相同的 window_start
        # UNIQUE 约束下第二次应该静默跳过或返回已有 ID
        # 我们的实现策略：ON CONFLICT DO NOTHING，返回第一次的 ID
        assert id1 == id2
        # 列表里只有一条
        rows = radar_repo.list_by_session(sid)
        assert len(rows) == 1

    def test_different_windows_separate_rows(self, radar_repo, session_repo):
        """同一 session + 不同 window_start 应该各插一条。"""
        sid = _make_session(session_repo)
        snap1 = _sample_snapshot(session_id=sid, window_start=1000.0, window_end=1300.0)
        snap2 = _sample_snapshot(session_id=sid, window_start=1300.0, window_end=1600.0)
        radar_repo.create(snap1)
        radar_repo.create(snap2)
        rows = radar_repo.list_by_session(sid)
        assert len(rows) == 2


# ============================================================
# 3. get_current 最新快照
# ============================================================

class TestRadarSnapshot_GetCurrent:
    def test_get_current_returns_latest(self, radar_repo, session_repo):
        sid = _make_session(session_repo)
        # 先插一条旧的
        radar_repo.create(
            _sample_snapshot(session_id=sid, window_start=1000.0, window_end=1300.0)
        )
        # 再插一条新的
        radar_repo.create(
            _sample_snapshot(session_id=sid, window_start=2000.0, window_end=2300.0)
        )
        current = radar_repo.get_current(sid)
        assert current is not None
        assert current["window_end"] == 2300.0  # 最新那条

    def test_get_current_empty_session(self, radar_repo, session_repo):
        sid = _make_session(session_repo)
        # 没有任何快照
        current = radar_repo.get_current(sid)
        assert current is None

    def test_get_current_session_isolation(self, radar_repo, session_repo):
        """不同 session 之间互不干扰。"""
        sid1 = _make_session(session_repo, room_id="room_A")
        sid2 = _make_session(session_repo, room_id="room_B")
        radar_repo.create(
            _sample_snapshot(session_id=sid1, window_start=1000.0, window_end=1300.0)
        )
        # sid2 没数据
        assert radar_repo.get_current(sid2) is None


# ============================================================
# 4. list_by_session 历史列表
# ============================================================

class TestRadarSnapshot_List:
    def test_list_returns_time_desc_order(self, radar_repo, session_repo):
        sid = _make_session(session_repo)
        radar_repo.create(
            _sample_snapshot(session_id=sid, window_start=1000.0, window_end=1300.0)
        )
        radar_repo.create(
            _sample_snapshot(session_id=sid, window_start=2000.0, window_end=2300.0)
        )
        radar_repo.create(
            _sample_snapshot(session_id=sid, window_start=1500.0, window_end=1800.0)
        )
        rows = radar_repo.list_by_session(sid)
        # 按 window_end 倒序
        assert [r["window_end"] for r in rows] == [2300.0, 1800.0, 1300.0]

    def test_list_pagination(self, radar_repo, session_repo):
        sid = _make_session(session_repo)
        for i in range(15):
            radar_repo.create(
                _sample_snapshot(
                    session_id=sid,
                    window_start=1000.0 + i * 300,
                    window_end=1300.0 + i * 300,
                )
            )
        # 第一页 5 条
        page1 = radar_repo.list_by_session(sid, limit=5, offset=0)
        assert len(page1) == 5
        # 第二页 5 条
        page2 = radar_repo.list_by_session(sid, limit=5, offset=5)
        assert len(page2) == 5
        # 最后一页 5 条
        page3 = radar_repo.list_by_session(sid, limit=5, offset=10)
        assert len(page3) == 5
        # 没有重叠
        all_ids = {r["snapshot_id"] for r in page1 + page2 + page3}
        assert len(all_ids) == 15

    def test_list_empty_session(self, radar_repo, session_repo):
        sid = _make_session(session_repo)
        assert radar_repo.list_by_session(sid) == []


# ============================================================
# 5. delete_by_session 级联清理
# ============================================================

class TestRadarSnapshot_Delete:
    def test_delete_removes_all_for_session(self, radar_repo, session_repo):
        sid1 = _make_session(session_repo, room_id="del_A")
        sid2 = _make_session(session_repo, room_id="del_B")
        # sid1 插 3 条
        for i in range(3):
            radar_repo.create(
                _sample_snapshot(
                    session_id=sid1,
                    window_start=1000.0 + i * 300,
                    window_end=1300.0 + i * 300,
                )
            )
        # sid2 插 2 条
        for i in range(2):
            radar_repo.create(
                _sample_snapshot(
                    session_id=sid2,
                    window_start=2000.0 + i * 300,
                    window_end=2300.0 + i * 300,
                )
            )
        # 删除 sid1
        deleted = radar_repo.delete_by_session(sid1)
        assert deleted == 3
        # sid1 空了
        assert radar_repo.list_by_session(sid1) == []
        # sid2 不受影响
        assert len(radar_repo.list_by_session(sid2)) == 2

    def test_delete_empty_session_returns_zero(self, radar_repo, session_repo):
        sid = _make_session(session_repo)
        assert radar_repo.delete_by_session(sid) == 0
        assert radar_repo.delete_by_session("ses_xxxxx_nonexist") == 0
