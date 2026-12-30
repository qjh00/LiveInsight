"""DEV-41：只读聚合新增仓储方法单测（SqlSnapshotRepository.resolve_many / min_max_time）。"""
from __future__ import annotations

import time
import uuid

import pytest
import sqlalchemy as sa

from liveinsight.adapters.db import models as dbm
from liveinsight.adapters.db.repositories import (
    SqlRunRepository,
    SqlSessionRepository,
    SqlSnapshotRepository,
)
from liveinsight.domain.models import Run, Session, Snapshot, SnapshotComment


@pytest.fixture()
def engine():
    e = sa.create_engine("sqlite:///:memory:", echo=False)
    dbm.metadata.create_all(e)
    return e


def _seed(engine):
    now = time.time()
    sid = f"ses_{uuid.uuid4().hex[:8]}"
    SqlSessionRepository(engine).create(Session(
        session_id=sid, name="快照测试场", platform="douyin",
        created_at=now, updated_at=now,
    ))
    repo = SqlSnapshotRepository(engine)
    snap_ids: list[str] = []
    for idx, keys in enumerate((("c000001", "c000002"), ("c000010",))):
        run_id = f"run_{uuid.uuid4().hex[:8]}"
        SqlRunRepository(engine).create(Run(
            run_id=run_id, session_id=sid, run_type="theme_analysis",
            status="succeeded", started_at=now,
        ))
        snap_id = f"snap_{uuid.uuid4().hex[:8]}"
        repo.create(
            Snapshot(snapshot_id=snap_id, session_id=sid, run_id=run_id,
                     total_in_range=len(keys), analyzed_count=len(keys), truncated=0,
                     sampling_policy="none", coverage_json="{}", payload_sha256="x",
                     created_at=now),
            [SnapshotComment(snapshot_id=snap_id, selection_key=k,
                             author_name_masked="用户x", content=f"原文{k}",
                             occurred_at=now + idx * 100 + i)
             for i, k in enumerate(keys)],
        )
        snap_ids.append(snap_id)
    return sid, repo, snap_ids


def test_resolve_many_跨快照一次查询返回原文(engine):
    sid, repo, snap_ids = _seed(engine)
    snap_a, snap_b = snap_ids[0], snap_ids[1]
    out = repo.resolve_many({snap_a: ["c000001", "c000002", "c999999"], snap_b: ["c000010"]})
    assert set(out.keys()) == {(snap_a, "c000001"), (snap_a, "c000002"), (snap_b, "c000010")}
    assert out[(snap_a, "c000001")].content == "原文c000001"
    assert out[(snap_b, "c000010")].content == "原文c000010"
    assert repo.resolve_many({}) == {}
    assert repo.resolve_many({"snap_missing": ["c1"]}) == {}


def test_min_max_time_区分无评论与快照缺失(engine):
    sid, repo, snap_ids = _seed(engine)
    rng = repo.min_max_time(snap_ids[0])
    assert rng is not None and rng[0] is not None and rng[1] >= rng[0]
    assert repo.min_max_time("snap_missing") is None
