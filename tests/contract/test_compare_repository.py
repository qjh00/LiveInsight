"""DEV-32 T3：compare_* 四表仓储契约测试（内存 SQLite，走真实迁移建表）。

覆盖：
  - compare_runs：create / get / update_status / find_by_request_id（幂等）/ list_by_room
  - compare_run_inputs：批量写入 + 按 ordinal 升序读回
  - compare_conclusions：批量写入（自动生成 id）+ 按 ordinal 读回
  - compare_citations：写入 + 按结论 / 按 run 读回
  - 启动恢复：list_running + mark_interrupted_running
  - 外键：compare_run_inputs/conclusions/citations 引用不存在的 compare_run_id → 失败
"""
from __future__ import annotations

import time
import uuid

import pytest


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _engine(tmp_path):
    from liveinsight.adapters.db.engine import create_engine
    from liveinsight.adapters.db.migrations import upgrade_to_head
    from tests.conftest import make_settings

    settings = make_settings(tmp_path)
    upgrade_to_head(settings)
    return create_engine(settings)


def _repo(tmp_path):
    from liveinsight.adapters.db.compare_repository import SqlCompareRepository

    return SqlCompareRepository(_engine(tmp_path))


def _run_record(cid: str, room_id: str = "room1", status: str = "queued") -> dict:
    now = time.time()
    return {
        "compare_run_id": cid,
        "room_id": room_id,
        "status": status,
        "compare_question": None,
        # request_id 唯一（部分唯一索引）；幂等/重复测试会显式覆盖此字段
        "request_id": f"req-{cid}",
        "started_at": now,
        "created_at": now,
    }


class TestCompareRuns:
    def test_create_get_update(self, tmp_path):
        repo = _repo(tmp_path)
        cid = _new_id("cmp")
        repo.create_run(_run_record(cid))
        got = repo.get_run(cid)
        assert got is not None
        assert got["compare_run_id"] == cid
        assert got["status"] == "queued"
        assert got["room_id"] == "room1"

        repo.update_run_status(cid, "succeeded", {"finished_at": 999.0, "duration_ms": 120, "summary": "对比完成"})
        got2 = repo.get_run(cid)
        assert got2["status"] == "succeeded"
        assert got2["duration_ms"] == 120
        assert got2["summary"] == "对比完成"

    def test_get_missing_returns_none(self, tmp_path):
        assert _repo(tmp_path).get_run("nope") is None

    def test_find_by_request_id_idempotency(self, tmp_path):
        repo = _repo(tmp_path)
        cid = _new_id("cmp")
        rec = _run_record(cid)
        rec["request_id"] = "cmp:abc123"
        repo.create_run(rec)
        found = repo.find_by_request_id("cmp:abc123")
        assert found is not None and found["compare_run_id"] == cid
        assert repo.find_by_request_id("cmp:other") is None

    def test_duplicate_request_id_rejected(self, tmp_path):
        from sqlalchemy.exc import IntegrityError

        repo = _repo(tmp_path)
        rec = _run_record(_new_id("cmp"))
        rec["request_id"] = "cmp:dup"
        repo.create_run(rec)
        rec2 = _run_record(_new_id("cmp"))
        rec2["request_id"] = "cmp:dup"
        with pytest.raises(IntegrityError):
            repo.create_run(rec2)

    def test_list_by_room(self, tmp_path):
        repo = _repo(tmp_path)
        repo.create_run(_run_record(_new_id("cmp"), room_id="roomA"))
        repo.create_run(_run_record(_new_id("cmp"), room_id="roomA"))
        repo.create_run(_run_record(_new_id("cmp"), room_id="roomB"))
        assert len(repo.list_by_room("roomA")) == 2
        assert len(repo.list_by_room("roomB")) == 1


class TestCompareInputs:
    def test_add_and_list_ordered(self, tmp_path):
        from liveinsight.adapters.db.repositories import SqlSessionRepository
        from liveinsight.domain.models import Session

        engine = _engine(tmp_path)
        repo = _repo(tmp_path)
        # compare_run_inputs 外键依赖 sessions，先建场次
        srepo = SqlSessionRepository(engine)
        now = time.time()
        srepo.create(Session(session_id="ses_a", name="A", platform="douyin", created_at=now, updated_at=now))
        srepo.create(Session(session_id="ses_b", name="B", platform="douyin", created_at=now, updated_at=now))
        cid = _new_id("cmp")
        repo.create_run(_run_record(cid))
        inputs = [
            {"ordinal": 1, "session_id": "ses_b", "session_name": "B",
             "theme_run_id": "run_b", "snapshot_id": "snap_b", "coverage_json": "{}", "comment_count": 5},
            {"ordinal": 0, "session_id": "ses_a", "session_name": "A",
             "theme_run_id": "run_a", "snapshot_id": "snap_a", "coverage_json": "{}", "comment_count": 10},
        ]
        repo.add_inputs(cid, inputs)
        rows = repo.list_inputs(cid)
        assert [r["ordinal"] for r in rows] == [0, 1]
        assert rows[0]["session_id"] == "ses_a"
        assert rows[1]["theme_run_id"] == "run_b"

    def test_inputs_foreign_key_rejects_unknown_run(self, tmp_path):
        from sqlalchemy.exc import IntegrityError

        repo = _repo(tmp_path)
        with pytest.raises(IntegrityError):
            repo.add_inputs("cmp_ghost", [
                {"ordinal": 0, "session_id": "ses_a", "session_name": "A", "comment_count": 1}
            ])


class TestCompareConclusionsAndCitations:
    def test_add_conclusions_then_citations(self, tmp_path):
        repo = _repo(tmp_path)
        cid = _new_id("cmp")
        repo.create_run(_run_record(cid))

        ids = repo.add_conclusions(cid, [
            {"ordinal": 0, "category": "common", "label": "物流", "summary": "都在问发货",
             "evidence_status": "sufficient", "created_at": time.time()},
            {"ordinal": 1, "category": "appeared", "label": "新问题", "summary": "后场出现",
             "evidence_status": "sufficient", "created_at": time.time()},
        ])
        assert len(ids) == 2

        concs = repo.list_conclusions(cid)
        assert [c["ordinal"] for c in concs] == [0, 1]
        assert concs[0]["category"] == "common"

        repo.add_citations(ids[0], [
            {"source_session_id": "ses_a", "selection_key": "c000001",
             "status": "valid", "reason": None, "comment_excerpt": "发货了吗", "checked_at": time.time()},
            {"source_session_id": "ses_b", "selection_key": "c000009",
             "status": "invalid", "reason": "越界", "comment_excerpt": None, "checked_at": time.time()},
        ])
        cites = repo.list_citations_by_conclusion(ids[0])
        assert len(cites) == 2
        statuses = {c["selection_key"]: c["status"] for c in cites}
        assert statuses["c000001"] == "valid"
        assert statuses["c000009"] == "invalid"

        # 按 run 聚合读回（报告/API 用）
        by_run = repo.list_citations_by_run(cid)
        assert len(by_run) == 2

    def test_conclusions_foreign_key_rejects_unknown_run(self, tmp_path):
        from sqlalchemy.exc import IntegrityError

        repo = _repo(tmp_path)
        with pytest.raises(IntegrityError):
            repo.add_conclusions("cmp_ghost", [
                {"ordinal": 0, "category": "common", "label": "x", "summary": "y",
                 "evidence_status": "sufficient", "created_at": time.time()}
            ])


class TestStartupRecovery:
    def test_list_running_and_mark_interrupted(self, tmp_path):
        repo = _repo(tmp_path)
        cid_running = _new_id("cmp")
        cid_done = _new_id("cmp")
        repo.create_run(_run_record(cid_running, status="running"))
        repo.create_run(_run_record(cid_done, status="succeeded"))

        running = repo.list_running()
        assert len(running) == 1
        assert running[0]["compare_run_id"] == cid_running

        n = repo.mark_interrupted_running()
        assert n == 1
        assert repo.get_run(cid_running)["status"] == "interrupted"
        assert repo.get_run(cid_done)["status"] == "succeeded"
        # 幂等：再次标记无 running
        assert repo.mark_interrupted_running() == 0
