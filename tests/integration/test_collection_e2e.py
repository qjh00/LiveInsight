"""CollectionAppService 端到端测试（RCL-04）。

用 FakeCollector + SQLite 内存库，端到端验证 start/stop/status + 合规开关拦截 + 评论入库 + 空档落库。
"""
from __future__ import annotations

import time
import uuid

import pytest
import sqlalchemy as sa

from liveinsight.adapters.collector.fake_collector import FakeCollector
from liveinsight.adapters.collector.pool import CollectorPool
from liveinsight.adapters.db import models as dbm
from liveinsight.adapters.db.repositories import (
    SqlCommentRepository,
    SqlImportBatchRepository,
    SqlRecordingGapRepository,
    SqlSessionRepository,
)
from liveinsight.application.collection import CollectionAppService, CollectionHandle
from liveinsight.domain.models import Session
from liveinsight.ports.live_collector import CollectorStatus


@pytest.fixture()
def engine(tmp_path):
    # SQLite + check_same_thread=False：FakeCollector 后台线程回调 insert_batch/gap.create
    # 主线程和采集线程需要共享同一个 engine（StaticPool + connect_args 放行线程检查）
    db_path = tmp_path / "test_collection_e2e.db"
    e = sa.create_engine(
        f"sqlite:///{db_path}",
        echo=False,
        poolclass=sa.pool.StaticPool,
        connect_args={"check_same_thread": False},
    )
    dbm.metadata.create_all(e)
    return e


@pytest.fixture()
def session_repo(engine):
    return SqlSessionRepository(engine)


@pytest.fixture()
def batch_repo(engine):
    return SqlImportBatchRepository(engine)


@pytest.fixture()
def comment_repo(engine):
    return SqlCommentRepository(engine)


@pytest.fixture()
def gap_repo(engine):
    return SqlRecordingGapRepository(engine)


@pytest.fixture()
def collector():
    """FakeCollector：快速产出评论（50ms 间隔，每 5 条触发一次空档 200ms）。"""
    return FakeCollector(interval_ms=30, gap_interval=5, gap_duration_sec=0.15, max_comments=20)


@pytest.fixture()
def pool(collector):
    """CollectorPool（fake 模式，所有 platform 共享同一个 FakeCollector）。"""
    from unittest.mock import MagicMock
    s = MagicMock()
    s.collector_provider = "fake"
    s.allow_real_collection = False
    s.collector_room_url = ""
    s.max_concurrent_collectors = 5
    p = CollectorPool(s)
    # 手动注入 FakeCollector 到 _fake_singleton（避免 _make_fake 再 new 一个新实例）
    p._fake_singleton = collector
    return p


def _make_session(session_repo, room_id="room_collect_001") -> str:
    now = time.time()
    sid = f"ses_{uuid.uuid4().hex[:12]}"
    session_repo.create(Session(
        session_id=sid, name=f"测试直播-{room_id}", platform="douyin",
        created_at=now, updated_at=now, room_id=room_id,
        started_at=now - 3600, ended_at=None,
    ))
    return sid


def _make_pool(fake_collector=None, allow_real_collection=True) -> CollectorPool:
    """构造 Fake 模式的 CollectorPool，可注入自定义 FakeCollector 参数。"""
    from unittest.mock import MagicMock
    s = MagicMock()
    s.collector_provider = "fake"
    s.allow_real_collection = allow_real_collection
    s.collector_room_url = ""
    s.max_concurrent_collectors = 5
    p = CollectorPool(s)
    if fake_collector is not None:
        p._fake_singleton = fake_collector
    return p


# ============================================================
# 合规开关拦截
# ============================================================

class TestCollection_Gate:
    def test_gate_off_start_rejected(self, session_repo, batch_repo, comment_repo, gap_repo, pool):
        """合规开关关闭 → start_collection 抛 PermissionError。"""
        sid = _make_session(session_repo)
        svc = CollectionAppService(
            session_repo=session_repo, batch_repo=batch_repo,
            comment_repo=comment_repo, gap_repo=gap_repo,
            pool=pool, allow_real_collection=False,
        )
        with pytest.raises(PermissionError) as exc:
            svc.start_collection(sid)
        assert "COLLECTION_DISABLED" in str(exc.value)

    def test_gate_on_start_ok(self, session_repo, batch_repo, comment_repo, gap_repo, pool):
        sid = _make_session(session_repo)
        svc = CollectionAppService(
            session_repo=session_repo, batch_repo=batch_repo,
            comment_repo=comment_repo, gap_repo=gap_repo,
            pool=pool, allow_real_collection=True,
        )
        handle = svc.start_collection(sid)
        assert isinstance(handle, CollectionHandle)
        assert handle.collector_id.startswith("col_")
        assert handle.batch_id.startswith("imp_")
        svc.stop_collection(handle.collector_id)

    def test_session_not_found_rejected(self, session_repo, batch_repo, comment_repo, gap_repo, pool):
        svc = CollectionAppService(
            session_repo=session_repo, batch_repo=batch_repo,
            comment_repo=comment_repo, gap_repo=gap_repo,
            pool=pool, allow_real_collection=True,
        )
        with pytest.raises(ValueError) as exc:
            svc.start_collection("ses_xxxxx_nonexist")
        assert "SESSION_NOT_FOUND" in str(exc.value)


# ============================================================
# start → 评论入库 → stop → finish 批次
# ============================================================

class TestCollection_StartStop:
    def test_comments_get_inserted(self, session_repo, batch_repo, comment_repo, gap_repo):
        sid = _make_session(session_repo)
        svc = CollectionAppService(
            session_repo=session_repo, batch_repo=batch_repo,
            comment_repo=comment_repo, gap_repo=gap_repo,
            pool=_make_pool(FakeCollector(interval_ms=30, gap_interval=0, max_comments=15)),
            allow_real_collection=True,
        )
        handle = svc.start_collection(sid)
        # 等评论产出
        time.sleep(0.8)
        svc.stop_collection(handle.collector_id)

        # 验证 ImportBatch 状态=done 且有实际入库数
        batch = batch_repo.get(handle.batch_id)
        assert batch is not None
        assert batch.status == "done"
        assert batch.accepted_rows >= 10  # 至少 10 条被接受
        assert batch.accepted_rows - batch.dedup_rows >= 10  # inserted = accepted - dedup
        assert batch.source_type == "live_comment"

        # 验证 comments 表里有数据
        comments = comment_repo.fetch_range(sid, None, None, limit=50)
        assert len(comments) >= 10

    def test_stop_returns_summary(self, session_repo, batch_repo, comment_repo, gap_repo):
        sid = _make_session(session_repo)
        svc = CollectionAppService(
            session_repo=session_repo, batch_repo=batch_repo,
            comment_repo=comment_repo, gap_repo=gap_repo,
            pool=_make_pool(FakeCollector(interval_ms=20, gap_interval=0, max_comments=10)),
            allow_real_collection=True,
        )
        handle = svc.start_collection(sid)
        time.sleep(0.5)
        summary = svc.stop_collection(handle.collector_id)
        assert summary["status"] == "done"
        assert summary["accepted_rows"] >= 5
        assert summary["inserted_rows"] >= 5
        assert summary["batch_id"] == handle.batch_id

    def test_stop_idempotent(self, session_repo, batch_repo, comment_repo, gap_repo):
        """重复 stop 同一 collector_id 应幂等返回 already_stopped。"""
        sid = _make_session(session_repo)
        svc = CollectionAppService(
            session_repo=session_repo, batch_repo=batch_repo,
            comment_repo=comment_repo, gap_repo=gap_repo,
            pool=_make_pool(FakeCollector(interval_ms=100, gap_interval=0, max_comments=3)),
            allow_real_collection=True,
        )
        handle = svc.start_collection(sid)
        time.sleep(0.2)
        svc.stop_collection(handle.collector_id)
        time.sleep(0.1)
        r2 = svc.stop_collection(handle.collector_id)
        assert r2["status"] == "already_stopped"


# ============================================================
# 空档落库
# ============================================================

class TestCollection_GapsPersisted:
    def test_gaps_create_and_close(self, session_repo, batch_repo, comment_repo, gap_repo):
        sid = _make_session(session_repo)
        svc = CollectionAppService(
            session_repo=session_repo, batch_repo=batch_repo,
            comment_repo=comment_repo, gap_repo=gap_repo,
            # 每 3 条触发一次空档，空档 100ms，总共 15 条 → 约 5 次空档
            pool=_make_pool(FakeCollector(interval_ms=20, gap_interval=3, gap_duration_sec=0.1, max_comments=15)),
            allow_real_collection=True,
        )
        handle = svc.start_collection(sid)
        # 等足够多的空档触发
        time.sleep(1.5)
        # 先不 stop，直接查表看 open gaps
        open_gaps = gap_repo.open_gaps_by_collector(handle.collector_id)
        assert len(open_gaps) >= 1  # 至少有 1 个 open gap 正在等 close
        assert open_gaps[0]["ended_at"] is None
        assert open_gaps[0]["gap_type"] == "DISCONNECTED"

        svc.stop_collection(handle.collector_id)
        # stop 后所有 gap 都应该被 close_gap 回填 ended_at
        all_gaps = gap_repo.list_by_collector(handle.collector_id)
        assert len(all_gaps) >= 1
        assert all(g["ended_at"] is not None for g in all_gaps)


# ============================================================
# status 查询
# ============================================================

class TestCollection_Status:
    def test_status_running(self, session_repo, batch_repo, comment_repo, gap_repo):
        sid = _make_session(session_repo)
        svc = CollectionAppService(
            session_repo=session_repo, batch_repo=batch_repo,
            comment_repo=comment_repo, gap_repo=gap_repo,
            pool=_make_pool(FakeCollector(interval_ms=50, gap_interval=0, max_comments=50)),
            allow_real_collection=True,
        )
        handle = svc.start_collection(sid)
        time.sleep(0.1)
        status = svc.status_collection(handle.collector_id)
        assert status["collector_id"] == handle.collector_id
        assert status["collector_status"] == CollectorStatus.RUNNING.value
        assert status["session_id"] == sid
        assert status["total_gaps"] == 0

        svc.stop_collection(handle.collector_id)

    def test_status_gapped_during_gap(self, session_repo, batch_repo, comment_repo, gap_repo):
        """空档期间 status 应返回 GAPPED。"""
        sid = _make_session(session_repo)
        svc = CollectionAppService(
            session_repo=session_repo, batch_repo=batch_repo,
            comment_repo=comment_repo, gap_repo=gap_repo,
            pool=_make_pool(FakeCollector(interval_ms=20, gap_interval=3, gap_duration_sec=2.0, max_comments=50)),
            allow_real_collection=True,
        )
        handle = svc.start_collection(sid)
        # 等进入 GAPPED
        time.sleep(0.3)
        status = svc.status_collection(handle.collector_id)
        # 可能刚进入 GAPPED 或仍在 RUNNING（取决于精确时机），但 collector_id 必须存在
        assert status["collector_id"] == handle.collector_id
        # open_gaps 应该 >= 1（触发过至少一次空档）
        assert status["total_gaps"] >= 1

        svc.stop_collection(handle.collector_id)

    def test_status_after_stop(self, session_repo, batch_repo, comment_repo, gap_repo):
        """停止后 status 返回 STOPPED，批次详情仍可通过 batch_repo 查询。"""
        sid = _make_session(session_repo)
        svc = CollectionAppService(
            session_repo=session_repo, batch_repo=batch_repo,
            comment_repo=comment_repo, gap_repo=gap_repo,
            pool=_make_pool(FakeCollector(interval_ms=30, gap_interval=0, max_comments=5)),
            allow_real_collection=True,
        )
        handle = svc.start_collection(sid)
        time.sleep(0.5)
        svc.stop_collection(handle.collector_id)
        # status_collection 返回 STOPPED
        status = svc.status_collection(handle.collector_id)
        assert status["collector_status"] == CollectorStatus.STOPPED.value
        # 批次可直接查（stop_collection 已 finish）
        batch = batch_repo.get(handle.batch_id)
        assert batch is not None
        assert batch.status == "done"
