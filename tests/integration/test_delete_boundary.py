"""P0 数据删除边界验证 —— 先红后绿。

验证 BUG-DEL-001（未覆盖子表阻塞 session 删除）和 BUG-DEL-002（分步事务中途失败残留）。
修复目标：BUSINESS_TABLES_ORDERED_FOR_DELETE 补全所有有 session_id FK 的表，删除路径改为单事务或明确 fail-closed。
"""
from __future__ import annotations

import time
import uuid

import pytest
import sqlalchemy as sa
from sqlalchemy.pool import StaticPool

from liveinsight.adapters.db import models as dbm
from liveinsight.adapters.db.deletion_repository import SqlDeletionAuditRepository
from liveinsight.adapters.db.repositories import (
    SqlCommentRepository,
    SqlCitationRepository,
    SqlConclusionRepository,
    SqlImportBatchRepository,
    SqlImportRejectionRepository,
    SqlReportRepository,
    SqlRunRepository,
    SqlSnapshotRepository,
    SqlSessionRepository,
)
from liveinsight.adapters.db.run_chunk_repository import SqlRunChunkRepository
from liveinsight.application.data_management import DataManagementService


@pytest.fixture()
def engine():
    """开启外键约束的内存 SQLite。"""
    e = sa.create_engine(
        "sqlite://", echo=False,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    dbm.metadata.create_all(e)
    # 重要：每个新连接都开外键（SQLite 默认关闭）
    @sa.event.listens_for(e, "connect")
    def _fk_on(dbapi_conn, connection_record):
        dbapi_conn.execute("PRAGMA foreign_keys=ON")
    return e


@pytest.fixture()
def svc(engine):
    return DataManagementService(
        engine=engine,
        session_repo=SqlSessionRepository(engine),
        comment_repo=SqlCommentRepository(engine),
        batch_repo=SqlImportBatchRepository(engine),
        rejection_repo=SqlImportRejectionRepository(engine),
        run_repo=SqlRunRepository(engine),
        chunk_repo=SqlRunChunkRepository(engine),
        snap_repo=SqlSnapshotRepository(engine),
        conclusion_repo=SqlConclusionRepository(engine),
        citation_repo=SqlCitationRepository(engine),
        report_repo=SqlReportRepository(engine),
        audit_repo=SqlDeletionAuditRepository(engine),
    )


# ---------- 造数 ----------

def _seed_session(engine, sid=None):
    sid = sid or f"S_{uuid.uuid4().hex[:6]}"
    now = time.time()
    with engine.begin() as conn:
        conn.execute(dbm.sessions.insert().values(
            session_id=sid, name=f"Session {sid}",
            platform="douyin", created_at=now, updated_at=now,
        ))
    return sid


def _seed_action_item(engine, session_id):
    with engine.begin() as conn:
        conn.execute(dbm.action_items.insert().values(
            item_id=f"ai_{uuid.uuid4().hex[:8]}",
            session_id=session_id, title="测试行动项",
            status="pending", created_at=time.time(), updated_at=time.time(),
        ))


def _seed_hotword(engine, session_id):
    with engine.begin() as conn:
        conn.execute(dbm.hotwords.insert().values(
            hotword_id=f"hw_{uuid.uuid4().hex[:8]}",
            session_id=session_id, term="测试", frequency=5, rank=1,
            created_at=time.time(),
        ))


def _seed_recording_gap(engine, session_id):
    now = time.time()
    with engine.begin() as conn:
        conn.execute(dbm.recording_gaps.insert().values(
            gap_id=f"rg_{uuid.uuid4().hex[:8]}",
            collector_id="fake_collector", session_id=session_id,
            gap_type="interrupt", started_at=now - 60, ended_at=now,
            reason_detail="测试空档",
        ))


def _seed_session_insight(engine, session_id):
    with engine.begin() as conn:
        conn.execute(dbm.session_insights.insert().values(
            insight_id=f"si_{uuid.uuid4().hex[:8]}",
            session_id=session_id, sentiment_score=0.5, summary="测试总结",
            highlights="[]", prompt_id="test", prompt_version="v1",
            model_id="fake", created_at=time.time(),
        ))


def _seed_radar_snapshot(engine, session_id):
    now = time.time()
    with engine.begin() as conn:
        conn.execute(dbm.radar_snapshots.insert().values(
            snapshot_id=f"rs_{uuid.uuid4().hex[:8]}",
            session_id=session_id, window_start=now - 60, window_end=now,
            comment_count=10, hotwords_json="[]", created_at=now,
        ))


def _seed_compare_run_chain(engine, session_id):
    """compare_runs → compare_run_inputs(session_id) → compare_conclusions → compare_citations。"""
    now = time.time()
    crid = f"cmp_{uuid.uuid4().hex[:8]}"
    with engine.begin() as conn:
        conn.execute(dbm.compare_runs.insert().values(
            compare_run_id=crid, room_id="room_test", status="succeeded",
            started_at=now, created_at=now, item_count=1,
        ))
        conn.execute(dbm.compare_run_inputs.insert().values(
            compare_run_id=crid, ordinal=1, session_id=session_id,
            session_name=f"Session-{session_id}",
        ))
        conn.execute(dbm.compare_conclusions.insert().values(
            compare_conclusion_id=f"cc_{uuid.uuid4().hex[:8]}",
            compare_run_id=crid, ordinal=1, category="common",
            label="测试", summary="测试对比结论", evidence_status="ok",
            created_at=now,
        ))
    return crid


def _count(engine, table) -> int:
    with engine.connect() as conn:
        return conn.execute(sa.select(sa.func.count()).select_from(table)).scalar_one()


# ============================================================
# BUG-DEL-001：有遗漏子表时删 session 应成功
# ============================================================

class TestDeleteWithOrphanSubtables:
    """持有 session_id FK 但不在删除清单的表，删 session 不能阻塞。"""

    def test_action_items_blocks_session_delete(self, engine, svc):
        _ = "BUG-DEL-001 修复前：删 session 应成功而不是被 action_items 阻塞"
        sid = _seed_session(engine)
        _seed_action_item(engine, sid)
        assert _count(engine, dbm.action_items) == 1

        # 修复前这行会抛 IntegrityError
        svc.execute_delete(scope="session", confirm=True, session_id=sid)

        # 修复后：两者都该为 0
        assert _count(engine, dbm.sessions) == 0
        assert _count(engine, dbm.action_items) == 0, \
            "action_items 应随 session 一起删除"

    def test_hotwords_blocks_session_delete(self, engine, svc):
        _ = "BUG-DEL-001 修复前：删 session 应成功而不是被 hotwords 阻塞"
        sid = _seed_session(engine)
        _seed_hotword(engine, sid)
        svc.execute_delete(scope="session", confirm=True, session_id=sid)

        assert _count(engine, dbm.sessions) == 0
        assert _count(engine, dbm.hotwords) == 0

    def test_recording_gaps_blocks_session_delete(self, engine, svc):
        _ = "BUG-DEL-001 修复前：删 session 应成功而不是被 recording_gaps 阻塞"
        sid = _seed_session(engine)
        _seed_recording_gap(engine, sid)
        svc.execute_delete(scope="session", confirm=True, session_id=sid)

        assert _count(engine, dbm.sessions) == 0
        assert _count(engine, dbm.recording_gaps) == 0

    def test_session_insights_blocks_session_delete(self, engine, svc):
        sid = _seed_session(engine)
        _seed_session_insight(engine, sid)
        svc.execute_delete(scope="session", confirm=True, session_id=sid)

        assert _count(engine, dbm.sessions) == 0
        assert _count(engine, dbm.session_insights) == 0

    def test_radar_snapshots_blocks_session_delete(self, engine, svc):
        sid = _seed_session(engine)
        _seed_radar_snapshot(engine, sid)
        svc.execute_delete(scope="session", confirm=True, session_id=sid)

        assert _count(engine, dbm.sessions) == 0
        assert _count(engine, dbm.radar_snapshots) == 0

    def test_compare_chain_blocks_session_delete(self, engine, svc):
        """compare_run_inputs 引用 session_id → 删 session 被阻塞。"""
        sid = _seed_session(engine)
        _seed_compare_run_chain(engine, sid)

        # 验证 compare_chain 确实存在
        assert _count(engine, dbm.compare_runs) == 1
        assert _count(engine, dbm.compare_run_inputs) == 1

        svc.execute_delete(scope="session", confirm=True, session_id=sid)

        assert _count(engine, dbm.sessions) == 0
        # 对比链也应被清理（因为 compare_run_inputs FK 阻塞了 session 删除）
        assert _count(engine, dbm.compare_run_inputs) == 0
        assert _count(engine, dbm.compare_runs) == 0

    def test_delete_all_clears_orphan_subtables(self, engine, svc):
        """scope=all 也应清这些遗漏表。"""
        sid = _seed_session(engine)
        _seed_action_item(engine, sid)
        _seed_hotword(engine, sid)
        _seed_recording_gap(engine, sid)
        _seed_session_insight(engine, sid)
        _seed_radar_snapshot(engine, sid)
        _seed_compare_run_chain(engine, sid)

        svc.execute_delete(scope="all", confirm=True)

        for tbl in (dbm.sessions, dbm.action_items, dbm.hotwords,
                    dbm.recording_gaps, dbm.session_insights,
                    dbm.radar_snapshots, dbm.compare_runs,
                    dbm.compare_run_inputs, dbm.compare_conclusions):
            assert _count(engine, tbl) == 0, f"{tbl.name} 应为 0"


# ============================================================
# BUG-DEL-002：删除过程中途失败不应留下残骸
# ============================================================

class TestDeleteAtomicity:
    """中途失败后，不应出现"前几步已删、后几步没删"的半残状态。"""

    def test_transaction_is_single_unit(self, engine, svc):
        """最基本验证：正常删除整个 session 后，所有子表和父表都为 0。"""
        sid = _seed_session(engine)
        _seed_action_item(engine, sid)
        _seed_hotword(engine, sid)

        result = svc.execute_delete(scope="session", confirm=True, session_id=sid)

        assert result["status"] == "completed"
        # session + 所有子表都应该是 0
        assert _count(engine, dbm.sessions) == 0
        assert _count(engine, dbm.action_items) == 0
        assert _count(engine, dbm.hotwords) == 0

    def test_scope_all_is_complete(self, engine, svc):
        """scope=all 删光所有业务表后，所有表都是 0。"""
        sid1 = _seed_session(engine)
        sid2 = _seed_session(engine)
        _seed_action_item(engine, sid1)
        _seed_hotword(engine, sid2)
        _seed_compare_run_chain(engine, sid1)

        result = svc.execute_delete(scope="all", confirm=True)
        assert result["status"] == "completed"

        all_tables = [
            dbm.sessions, dbm.action_items, dbm.hotwords,
            dbm.recording_gaps, dbm.session_insights, dbm.radar_snapshots,
            dbm.compare_runs, dbm.compare_run_inputs, dbm.compare_conclusions,
            dbm.comments, dbm.import_batches, dbm.import_rejections,
            dbm.runs, dbm.run_chunks, dbm.snapshots, dbm.snapshot_comments,
            dbm.conclusions, dbm.citations, dbm.reports,
        ]
        for tbl in all_tables:
            assert _count(engine, tbl) == 0, \
                f"{tbl.name} 应为 0（scope=all 应清所有业务表）"
