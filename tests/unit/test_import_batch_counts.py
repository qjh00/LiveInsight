"""DEV-43 R-43-01：SqlImportBatchRepository.count_by_sessions 批量计数单测（D-43-1 口径 min(total, 200)）。"""
from __future__ import annotations

import time
import uuid

import pytest
import sqlalchemy as sa
from sqlalchemy import event

from liveinsight.adapters.db import models as dbm
from liveinsight.adapters.db.repositories import SqlImportBatchRepository
from liveinsight.domain.models import ImportBatch


@pytest.fixture()
def engine():
    e = sa.create_engine("sqlite:///:memory:", echo=False)
    dbm.metadata.create_all(e)
    return e


def _seed_batches(engine, sid: str, n: int) -> None:
    repo = SqlImportBatchRepository(engine)
    now = time.time()
    for i in range(n):
        repo.create(ImportBatch(
            batch_id=f"bat_{uuid.uuid4().hex[:12]}", session_id=sid, source_type="csv_upload",
            status="done", imported_at=now + i, total_rows=1, accepted_rows=1,
            dedup_rows=0, rejected_rows=0, file_name=f"f{i}.csv",
        ))


def _count_sql(engine, fn):
    n = {"n": 0}

    def before(conn, cursor, statement, parameters, context, executemany):
        n["n"] += 1

    event.listen(engine, "before_cursor_execute", before)
    try:
        result = fn()
    finally:
        event.remove(engine, "before_cursor_execute", before)
    return result, n["n"]


class TestCountBySessions:
    def test_mixed_sessions_counts_and_missing_key(self, engine):
        repo = SqlImportBatchRepository(engine)
        _seed_batches(engine, "ses_a", 3)
        _seed_batches(engine, "ses_b", 1)
        out = repo.count_by_sessions(["ses_a", "ses_b", "ses_none"])
        assert out.get("ses_a") == 3
        assert out.get("ses_b") == 1
        assert "ses_none" not in out  # 无批次：调用方按 0 处理

    def test_cap_min_total_cap_200_boundary(self, engine):
        repo = SqlImportBatchRepository(engine)
        for sid, n in (("ses_199", 199), ("ses_200", 200), ("ses_201", 201), ("ses_250", 250)):
            _seed_batches(engine, sid, n)
        out = repo.count_by_sessions(["ses_199", "ses_200", "ses_201", "ses_250"], cap=200)
        assert out["ses_199"] == 199
        assert out["ses_200"] == 200
        assert out["ses_201"] == 200
        assert out["ses_250"] == 200
        # 与旧实现 list_by_session(limit=200) 长度逐场一致
        for sid in ("ses_199", "ses_200", "ses_201", "ses_250"):
            assert out[sid] == len(repo.list_by_session(sid, limit=200))

    def test_custom_cap(self, engine):
        repo = SqlImportBatchRepository(engine)
        _seed_batches(engine, "ses_x", 10)
        assert repo.count_by_sessions(["ses_x"], cap=3) == {"ses_x": 3}

    def test_empty_and_duplicate_ids_no_sql(self, engine):
        repo = SqlImportBatchRepository(engine)
        out_empty, n1 = _count_sql(engine, lambda: repo.count_by_sessions([]))
        out_blank, n2 = _count_sql(engine, lambda: repo.count_by_sessions(["", None]))
        assert out_empty == {}
        assert out_blank == {}
        assert (n1, n2) == (0, 0)
        _seed_batches(engine, "ses_dup", 2)
        out_dup, n_dup = _count_sql(engine, lambda: repo.count_by_sessions(["ses_dup", "ses_dup"]))
        assert out_dup == {"ses_dup": 2}
        assert n_dup == 1  # 去重后仅一条聚合 SQL
