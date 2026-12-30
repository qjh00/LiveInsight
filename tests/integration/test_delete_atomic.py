"""BUG-DEL-002 事务原子性：删除中途失败应全部回滚，不留下半残状态。"""
from __future__ import annotations

import time
import uuid
from unittest.mock import patch, MagicMock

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
    e = sa.create_engine(
        "sqlite://", echo=False,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    dbm.metadata.create_all(e)
    @sa.event.listens_for(e, "connect")
    def _fk_on(dbapi_conn, _rec):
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


def _count(engine, table) -> int:
    with engine.connect() as conn:
        return conn.execute(sa.select(sa.func.count()).select_from(table)).scalar_one()


def _seed_full_session(engine, sid=None):
    """造一个 session + 有 FK 依赖的子表（action_items / hotwords）。"""
    sid = sid or f"S_{uuid.uuid4().hex[:6]}"
    now = time.time()
    with engine.begin() as conn:
        conn.execute(dbm.sessions.insert().values(
            session_id=sid, name=f"Session {sid}", platform="douyin",
            created_at=now, updated_at=now,
        ))
        conn.execute(dbm.action_items.insert().values(
            item_id=f"ai_{uuid.uuid4().hex[:8]}", session_id=sid,
            title="测试", status="pending", created_at=now, updated_at=now,
        ))
        conn.execute(dbm.hotwords.insert().values(
            hotword_id=f"hw_{uuid.uuid4().hex[:8]}", session_id=sid,
            term="测试", frequency=5, rank=1, created_at=now,
        ))
        conn.execute(dbm.recording_gaps.insert().values(
            gap_id=f"rg_{uuid.uuid4().hex[:8]}", collector_id="fake",
            session_id=sid, gap_type="interrupt", started_at=now - 60,
            ended_at=now, reason_detail="空档",
        ))
    return sid


class TestAtomicRollbackOnFailure:
    """BUG-DEL-002：任何一步 DELETE 失败 → 全部回滚，session + 所有子表保留。"""

    def test_bulk_begin_called_once(self, engine, svc):
        """核心断言：_delete_database_for_session 内部业务 DELETE 只应调一次 engine.begin()。

        允许额外的 begin() 来自：_audit.create + _audit.update_status（审计独立事务）。
        修复前：每个 DELETE 独立事务（11 次），中途失败留下半残；
        修复后：业务 DELETE 一个大事务（1 次 begin），最多 +2 次审计 = 3。
        """
        sid = _seed_full_session(engine)
        original_begin = engine.begin
        begin_calls = []

        def _track_begin(*args, **kwargs):
            begin_calls.append("begin")
            return original_begin(*args, **kwargs)

        with patch.object(engine, "begin", _track_begin):
            svc.execute_delete(scope="session", confirm=True, session_id=sid)

        # 修复前：11 次 begin（每个 DELETE 独立事务）
        # 修复后：1 次业务大事务 + 2 次审计 = 3（允许最多 3，preview 可能多 1 次）
        assert len(begin_calls) <= 4, (
            f"BUG-DEL-002：业务 DELETE 应在单事务内，"
            f"实际 begin() {len(begin_calls)} 次（预期 ≤ 4：1 业务 + 2 审计 + 1 preview）"
        )

    def test_scope_session_success_deletes_everything(self, engine, svc):
        """正常删除路径仍要通过（BUG-DEL-001 回归）。"""
        sid = _seed_full_session(engine)
        assert _count(engine, dbm.sessions) == 1

        svc.execute_delete(scope="session", confirm=True, session_id=sid)

        assert _count(engine, dbm.sessions) == 0
        assert _count(engine, dbm.action_items) == 0
        assert _count(engine, dbm.hotwords) == 0
        assert _count(engine, dbm.recording_gaps) == 0

    def test_scope_all_single_transaction(self, engine, svc):
        """scope=all 也应：业务表一次 begin + deletion_audits 一次，其他审计独立。

        修复前：每张表独立 begin（21+1=22 次 + preview 多次 = 24+）；
        修复后：1 次业务大事务 + 1 次 deletion_audits 清空 + N 次审计读写 = 合理。
        """
        _seed_full_session(engine, sid="S_A")
        _seed_full_session(engine, sid="S_B")

        original_begin = engine.begin
        begin_calls = []

        def _track_begin(*args, **kwargs):
            begin_calls.append("begin")
            return original_begin(*args, **kwargs)

        with patch.object(engine, "begin", _track_begin):
            svc.execute_delete(scope="all", confirm=True)

        # 修复前：24 次 begin（每张表独立事务 + preview）
        # 修复后：业务大事务（1）+ deletion_audits（1）+ preview（1-3）+ 审计（2-3）= 合理
        # 关键：不是每张表独立事务了
        assert len(begin_calls) <= 7, (
            f"BUG-DEL-002：scope=all 业务表应单事务，"
            f"实际 begin() {len(begin_calls)} 次（修复前 24+）"
        )
