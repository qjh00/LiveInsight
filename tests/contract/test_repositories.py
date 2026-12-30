"""仓储契约测试：针对端口行为，可替换实现不破坏上层（架构 §8.5）。"""
from __future__ import annotations

import time
import uuid

import pytest

from liveinsight.domain.models import (
    CommentEvent,
    ImportBatch,
    Run,
    Session,
    Snapshot,
    SnapshotComment,
)
from tests.conftest import make_settings


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _make_engine_and_settings(tmp_path):
    from liveinsight.adapters.db.engine import create_engine
    from liveinsight.adapters.db.migrations import upgrade_to_head

    settings = make_settings(tmp_path)
    upgrade_to_head(settings)
    engine = create_engine(settings)
    return engine, settings


def _make_session(session_id: str | None = None, name: str = "测试场次") -> Session:
    now = time.time()
    return Session(
        session_id=session_id or _new_id("ses"),
        name=name,
        platform="douyin",
        created_at=now,
        updated_at=now,
    )


def _make_comment(
    channel_id: str = "room_1",
    content: str = "你好",
    occurred_at: float = 1000.0,
    message_id: str | None = None,
    author_id: str = "u1",
) -> CommentEvent:
    return CommentEvent(
        source="douyin_csv",
        source_type="live_comment",
        channel_id=channel_id,
        author_name="小明",
        content=content,
        occurred_at=occurred_at,
        message_id=message_id,
        author_id=author_id,
    )


def _ensure_batch(engine, session_id: str, batch_id: str = "batch_1") -> None:
    """comments.batch_id 外键依赖 import_batches，插入评论前先建批次。"""
    from liveinsight.adapters.db.repositories import SqlImportBatchRepository

    SqlImportBatchRepository(engine).create(
        ImportBatch(
            batch_id=batch_id,
            session_id=session_id,
            source_type="authorized_csv",
            status="completed",
            imported_at=time.time(),
        )
    )


def _ensure_run(engine, session_id: str, run_id: str) -> None:
    """snapshots.run_id 外键依赖 runs，建快照前先建运行。"""
    from liveinsight.adapters.db.repositories import SqlRunRepository

    SqlRunRepository(engine).create(
        Run(
            run_id=run_id,
            session_id=session_id,
            run_type="theme_analysis",
            status="succeeded",
            started_at=time.time(),
        )
    )


class TestSessionAliasRepository:
    """REQ-30-01 场次别名仓储与引用解析契约。"""

    def _repo(self, tmp_path):
        from liveinsight.adapters.db.repositories import SqlSessionRepository

        engine, _ = _make_engine_and_settings(tmp_path)
        return SqlSessionRepository(engine)

    def _create(self, repo, session_id: str, alias: str | None, name: str = "别名场次"):
        now = time.time()
        return repo.create(Session(
            session_id=session_id, name=name, platform="douyin",
            created_at=now, updated_at=now, alias=alias,
        ))

    def test_create_and_get_by_alias(self, tmp_path):
        repo = self._repo(tmp_path)
        self._create(repo, "ses_alias_001", "d12")
        got = repo.get_by_alias("d12")
        assert got is not None and got.session_id == "ses_alias_001"
        assert got.alias == "d12"

    def test_resolve_ref_by_id_and_alias_case_insensitive(self, tmp_path):
        from liveinsight.application.sessions import resolve_session_ref

        repo = self._repo(tmp_path)
        self._create(repo, "ses_alias_002", "d12")
        assert resolve_session_ref(repo, "ses_alias_002").session_id == "ses_alias_002"
        assert resolve_session_ref(repo, "D12").session_id == "ses_alias_002"
        assert resolve_session_ref(repo, "  d12  ").session_id == "ses_alias_002"
        assert resolve_session_ref(repo, "不存在") is None
        assert resolve_session_ref(repo, "") is None

    def test_alias_update_rename_and_clear(self, tmp_path):
        repo = self._repo(tmp_path)
        self._create(repo, "ses_alias_003", "old")
        repo.update("ses_alias_003", {"alias": "new"})
        assert repo.get("ses_alias_003").alias == "new"
        assert repo.get_by_alias("old") is None
        repo.update("ses_alias_003", {"alias": None})
        assert repo.get("ses_alias_003").alias is None

    def test_duplicate_alias_rejected_by_db_unique_index(self, tmp_path):
        from sqlalchemy.exc import IntegrityError

        repo = self._repo(tmp_path)
        self._create(repo, "ses_alias_004", "dup")
        with pytest.raises(IntegrityError):
            self._create(repo, "ses_alias_005", "dup")

    def test_multiple_null_alias_allowed(self, tmp_path):
        """SQLite 唯一索引允许多个 NULL：未设置别名的场次互不冲突。"""
        repo = self._repo(tmp_path)
        self._create(repo, "ses_alias_006", None)
        self._create(repo, "ses_alias_007", None)
        assert repo.get("ses_alias_006") is not None
        assert repo.get("ses_alias_007") is not None


class TestSessionRepository:
    def test_create_and_get(self, tmp_path):
        from liveinsight.adapters.db.repositories import SqlSessionRepository

        engine, _ = _make_engine_and_settings(tmp_path)
        repo = SqlSessionRepository(engine)
        session = _make_session()
        sid = repo.create(session)
        got = repo.get(sid)
        assert got is not None
        assert got.session_id == sid
        assert got.name == "测试场次"

    def test_get_missing_returns_none(self, tmp_path):
        from liveinsight.adapters.db.repositories import SqlSessionRepository

        engine, _ = _make_engine_and_settings(tmp_path)
        repo = SqlSessionRepository(engine)
        assert repo.get("nonexistent") is None

    def test_list_and_update_and_delete(self, tmp_path):
        from liveinsight.adapters.db.repositories import SqlSessionRepository

        engine, _ = _make_engine_and_settings(tmp_path)
        repo = SqlSessionRepository(engine)
        repo.create(_make_session(name="A"))
        repo.create(_make_session(name="B"))
        assert len(repo.list()) == 2
        first = repo.list()[0]
        updated = repo.update(first.session_id, {"name": "A-renamed"})
        assert updated.name == "A-renamed"
        deleted = repo.delete(first.session_id)
        assert deleted == 1
        assert len(repo.list()) == 1


class TestCommentRepository:
    def _setup(self, tmp_path, batch_id: str = "batch_1"):
        from liveinsight.adapters.db.repositories import (
            SqlCommentRepository,
            SqlSessionRepository,
        )

        engine, _ = _make_engine_and_settings(tmp_path)
        sid = SqlSessionRepository(engine).create(_make_session())
        _ensure_batch(engine, sid, batch_id)
        return engine, sid, SqlCommentRepository(engine)

    def test_insert_batch_returns_stats(self, tmp_path):
        _, sid, repo = self._setup(tmp_path)
        comments = [_make_comment(content=f"c{i}", occurred_at=1000.0 + i) for i in range(3)]
        stats = repo.insert_batch(sid, "batch_1", comments)
        assert stats.accepted == 3
        assert stats.inserted == 3
        assert stats.dedup == 0

    def test_within_batch_duplicates_collapsed(self, tmp_path):
        _, sid, repo = self._setup(tmp_path)
        c1 = _make_comment(message_id="m1", occurred_at=1000.0)
        c2 = _make_comment(message_id="m1", occurred_at=1000.0)
        stats = repo.insert_batch(sid, "batch_1", [c1, c2])
        assert stats.inserted == 1
        assert stats.dedup == 1

    def test_cross_batch_duplicates_collapsed(self, tmp_path):
        engine, sid, repo = self._setup(tmp_path, batch_id="batch_1")
        _ensure_batch(engine, sid, "batch_2")
        c = _make_comment(message_id="m1", occurred_at=1000.0)
        repo.insert_batch(sid, "batch_1", [c])
        stats = repo.insert_batch(sid, "batch_2", [c])
        assert stats.inserted == 0
        assert stats.dedup == 1

    def test_fetch_range_left_closed_right_open(self, tmp_path):
        _, sid, repo = self._setup(tmp_path)
        comments = [
            _make_comment(content=f"c{i}", occurred_at=float(t))
            for i, t in enumerate((10, 20, 30))
        ]
        repo.insert_batch(sid, "batch_1", comments)
        rows = repo.fetch_range(sid, 20.0, 30.0)  # [20, 30)
        contents = {r["content"] for r in rows}
        assert contents == {"c1"}  # 20 含，30 不含

    def test_count_range(self, tmp_path):
        _, sid, repo = self._setup(tmp_path)
        comments = [
            _make_comment(content=f"c{i}", occurred_at=float(t))
            for i, t in enumerate((10, 20, 30, 40))
        ]
        repo.insert_batch(sid, "batch_1", comments)
        assert repo.count_range(sid, 20.0, 40.0) == 2  # [20,40) → 20,30

    def test_min_max_time(self, tmp_path):
        _, sid, repo = self._setup(tmp_path)
        comments = [
            _make_comment(content=f"c{i}", occurred_at=float(t))
            for i, t in enumerate((10, 50))
        ]
        repo.insert_batch(sid, "batch_1", comments)
        lo, hi = repo.min_max_time(sid)
        assert lo == 10.0
        assert hi == 50.0

    def test_delete_by_session(self, tmp_path):
        _, sid, repo = self._setup(tmp_path)
        repo.insert_batch(sid, "batch_1", [_make_comment()])
        n = repo.delete_by_session(sid)
        assert n == 1
        assert repo.count_range(sid, None, None) == 0


class TestTransactionRollback:
    def test_failed_batch_leaves_no_partial_rows(self, tmp_path):
        """插入过程中外键失败应回滚，不留下半截数据（架构 §5.7）。"""
        from liveinsight.adapters.db.repositories import (
            SqlCommentRepository,
            SqlSessionRepository,
        )

        engine, _ = _make_engine_and_settings(tmp_path)
        sessions = SqlSessionRepository(engine)
        sid = sessions.create(_make_session())
        _ensure_batch(engine, sid, "b1")
        repo = SqlCommentRepository(engine)
        # 先插入一条合法评论（batch b1 存在）
        repo.insert_batch(sid, "b1", [_make_comment(content="ok", occurred_at=100.0)])
        before = repo.count_range(sid, None, None)
        # 用不存在的场次触发外键失败 → 应回滚，不新增
        with pytest.raises(Exception):
            repo.insert_batch("nonexistent_session", "b2", [_make_comment()])
        after = repo.count_range(sid, None, None)
        assert after == before


class TestRunRepository:
    def test_create_get_update_idempotency(self, tmp_path):
        from liveinsight.adapters.db.repositories import (
            SqlRunRepository,
            SqlSessionRepository,
        )

        engine, _ = _make_engine_and_settings(tmp_path)
        sessions = SqlSessionRepository(engine)
        sid = sessions.create(_make_session())
        repo = SqlRunRepository(engine)
        run = Run(
            run_id=_new_id("run"),
            session_id=sid,
            run_type="theme_analysis",
            status="running",
            started_at=time.time(),
            request_id="idem_1",
        )
        rid = repo.create(run)
        assert repo.get(rid) is not None
        assert repo.get(rid).status == "running"
        repo.update_status(rid, "succeeded", {"finished_at": time.time(), "duration_ms": 100})
        assert repo.get(rid).status == "succeeded"
        found = repo.find_by_idempotency("idem_1")
        assert found is not None and found.run_id == rid
        assert repo.find_by_idempotency("nope") is None


class TestSnapshotRepository:
    def test_create_get_resolve_unknown_key_excluded(self, tmp_path):
        from liveinsight.adapters.db.repositories import (
            SqlSessionRepository,
            SqlSnapshotRepository,
        )

        engine, _ = _make_engine_and_settings(tmp_path)
        sessions = SqlSessionRepository(engine)
        sid = sessions.create(_make_session())
        run_id = _new_id("run")
        _ensure_run(engine, sid, run_id)
        repo = SqlSnapshotRepository(engine)
        snap = Snapshot(
            snapshot_id=_new_id("snap"),
            session_id=sid,
            run_id=run_id,
            total_in_range=2,
            analyzed_count=2,
            truncated=0,
            sampling_policy="none",
            coverage_json="{}",
            payload_sha256="abc",
            created_at=time.time(),
        )
        comments = [
            SnapshotComment(
                snapshot_id=snap.snapshot_id,
                selection_key="c1",
                author_name_masked="用户A1B2",
                content="评论一",
                occurred_at=1000.0,
            ),
            SnapshotComment(
                snapshot_id=snap.snapshot_id,
                selection_key="c2",
                author_name_masked="用户C3D4",
                content="评论二",
                occurred_at=1001.0,
            ),
        ]
        snap_id = repo.create(snap, comments)
        assert repo.get(snap_id) is not None
        resolved = repo.resolve(snap_id, ["c1", "c_unknown"])
        assert "c1" in resolved
        assert "c_unknown" not in resolved
        assert resolved["c1"].content == "评论一"
