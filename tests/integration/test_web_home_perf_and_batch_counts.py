"""DEV-43 R-43-01/03：`/` 批次计数批量聚合与筛选路径性能/语义测试。"""
from __future__ import annotations

import re
import time
import uuid
from datetime import datetime

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy import event

from liveinsight.adapters.db import models as dbm
from liveinsight.adapters.db.repositories import (
    SqlCommentRepository,
    SqlImportBatchRepository,
    SqlSessionRepository,
)
from liveinsight.api.session_view_helpers import (
    filter_sessions,
    parse_filter_params,
    primary_source_from_counts,
    primary_source_label,
)
from liveinsight.domain.models import CommentEvent, ImportBatch, Session
from tests.conftest import make_settings


@pytest.fixture
def app_client(tmp_path):
    from liveinsight.app import create_app

    app = create_app(make_settings(tmp_path))
    client = TestClient(app, raise_server_exceptions=False)
    return app, client


def _mk_session(engine, name: str, platform: str = "douyin", created_at: float | None = None,
                updated_at: float | None = None, room_id: str | None = None) -> str:
    now = time.time()
    sid = f"ses_{uuid.uuid4().hex[:10]}"
    SqlSessionRepository(engine).create(Session(
        session_id=sid,
        name=name,
        platform=platform,
        room_id=room_id,
        created_at=created_at if created_at is not None else now,
        updated_at=updated_at if updated_at is not None else now,
    ))
    return sid


def _mk_batches(engine, sid: str, n: int) -> None:
    repo = SqlImportBatchRepository(engine)
    now = time.time()
    for i in range(n):
        repo.create(ImportBatch(
            batch_id=f"bat_{uuid.uuid4().hex[:12]}", session_id=sid, source_type="csv_upload",
            status="done", imported_at=now + i, total_rows=1, accepted_rows=1,
            dedup_rows=0, rejected_rows=0, file_name=f"f{i}.csv",
        ))


def _count_queries(engine, fn):
    n = {"n": 0}

    def before(conn, cursor, statement, parameters, context, executemany):
        n["n"] += 1

    sync_engine = getattr(engine, "sync_engine", engine)
    event.listen(sync_engine, "before_cursor_execute", before)
    try:
        result = fn()
    finally:
        event.remove(sync_engine, "before_cursor_execute", before)
    return result, n["n"]


class TestHomeBatchCounts:
    def test_rows_show_min_total_200_and_zero(self, app_client):
        app, c = app_client
        engine = app.state.engine
        s0 = _mk_session(engine, "无批次场")
        s2 = _mk_session(engine, "两批次场")
        s201 = _mk_session(engine, "超200批次场")
        _mk_batches(engine, s2, 2)
        _mk_batches(engine, s201, 201)
        r = c.get("/")
        assert r.status_code == 200
        html = r.text
        assert f'data-session-row="{s0}"' in html
        def _batch_count(sid: str) -> int:
            m = re.search(rf'data-session-row="{sid}".*?(\d+) 个批次', html, re.S)
            assert m, sid
            return int(m.group(1))

        assert _batch_count(s0) == 0
        assert _batch_count(s2) == 2
        assert _batch_count(s201) == 200  # D-43-1：min(total, 200)

    def test_sql_count_independent_of_session_count_and_le_5(self, app_client):
        app, c = app_client
        engine = app.state.engine
        _mk_session(engine, "唯一场")
        _, q1 = _count_queries(engine, lambda: c.get("/"))
        for i in range(6):
            sid = _mk_session(engine, f"场{i}")
            _mk_batches(engine, sid, i)
        _, q7 = _count_queries(engine, lambda: c.get("/"))
        assert q1 <= 5, q1
        assert q7 <= 5, q7
        assert q1 == q7, (q1, q7)


def _seed_comments(engine, sid: str, counts: dict[str, int], base_ts: float = 1_733_300_000.0) -> None:
    batch_id = f"bat_{uuid.uuid4().hex[:10]}"
    SqlImportBatchRepository(engine).create(ImportBatch(
        batch_id=batch_id, session_id=sid, source_type="csv_upload", status="done",
        imported_at=time.time(), total_rows=sum(counts.values()),
        accepted_rows=sum(counts.values()), dedup_rows=0, rejected_rows=0, file_name="seed.csv",
    ))
    events = []
    idx = 0
    for stype, n in counts.items():
        for _ in range(n):
            events.append(CommentEvent(
                source="douyin", source_type=stype, channel_id=f"ch_{sid}",
                author_name=f"用户{idx}", content=f"{stype}评论{idx}",
                occurred_at=base_ts + idx * 5, message_id=f"m_{sid}_{idx}", metadata={},
            ))
            idx += 1
    SqlCommentRepository(engine).insert_batch(sid, batch_id, events)


def _parse_rows(html: str) -> list[dict]:
    parts = html.split('data-session-row="')
    rows = []
    for part in parts[1:]:
        sid = part.split('"', 1)[0]
        seg = part.split('data-session-row="', 1)[0]
        m = re.search(r"(\d+) 条评论 · (\d+) 个批次", seg)
        src = re.search(r"主来源：([^<]+)", seg)
        assert m and src, sid
        rows.append({
            "session_id": sid,
            "comment_count": int(m.group(1)),
            "batch_count": int(m.group(2)),
            "primary_source_label": src.group(1).strip(),
        })
    return rows


class TestHomeFilterParityAndPerf:
    def _seed(self, engine):
        now = time.time()
        specs = [
            ("a", "douyin", datetime(2026, 12, 1, 10, 0).timestamp(), {"live_comment": 3, "csv_upload": 1}, 2),
            ("b", "bilibili", datetime(2026, 12, 3, 9, 0).timestamp(), {"csv_upload": 2}, 0),
            ("c", "douyin", datetime(2026, 12, 5, 23, 30).timestamp(), {"mock": 2}, 1),
            ("d", "kuaishou", datetime(2026, 12, 6, 0, 10).timestamp(), {"weird": 1}, 3),
            ("e", "douyin", datetime(2026, 12, 8, 12, 0).timestamp(), {}, 0),
        ]
        ids = {}
        for tag, platform, created, comments, nbatch in specs:
            sid = _mk_session(engine, f"场{tag}", platform=platform, created_at=created,
                              updated_at=now + len(ids))
            ids[tag] = sid
            if comments:
                _seed_comments(engine, sid, comments)
            if nbatch:
                _mk_batches(engine, sid, nbatch)
        return ids

    def _reference(self, engine, **params):
        all_sessions = SqlSessionRepository(engine).list(limit=500)
        parsed = parse_filter_params(params.get("platform"), params.get("date_from"),
                                     params.get("date_to"), params.get("data_type"))
        repo = SqlCommentRepository(engine)
        raw = repo.source_type_counts([s.session_id for s in all_sessions])
        pmap = {k: primary_source_from_counts(v) for k, v in raw.items()}
        matched = filter_sessions(all_sessions, pmap, parsed)[:50]
        brepo = SqlImportBatchRepository(engine)
        out = []
        for s in matched:
            counts = raw.get(s.session_id, {})
            primary = primary_source_from_counts(counts)
            out.append({
                "session_id": s.session_id,
                "comment_count": sum(counts.values()),
                "batch_count": len(brepo.list_by_session(s.session_id, limit=200)),
                "primary_source_label": primary_source_label(primary),
            })
        return parsed, out

    def test_filter_matrix_matches_old_semantics(self, app_client):
        app, c = app_client
        engine = app.state.engine
        self._seed(engine)
        cases = [
            {},
            {"platform": "douyin"},
            {"platform": "unknown"},
            {"date_from": "2026-12-01", "date_to": "2026-12-05"},
            {"date_from": "bad"},
            {"date_from": "2026-12-05", "date_to": "2026-12-01"},
            {"data_type": "live"},
            {"data_type": "none"},
            {"data_type": "upload"},
            {"platform": "douyin", "data_type": "live"},
            {"platform": "douyin", "date_from": "2026-12-01", "date_to": "2026-12-05", "data_type": "live"},
            {"platform": "douyin", "date_from": "2026-12-01", "date_to": "2026-12-08", "data_type": "upload"},
        ]
        for params in cases:
            qs = "&".join(f"{k}={v}" for k, v in params.items())
            url = f"/?{qs}" if qs else "/"
            r = c.get(url)
            assert r.status_code == 200, url
            parsed, expected = self._reference(engine, **params)
            assert _parse_rows(r.text) == expected, url
            if parsed["error"]:
                assert parsed["error"] in r.text, url

    def test_filtered_sql_count_le_5_regardless_of_sessions(self, app_client):
        app, c = app_client
        engine = app.state.engine
        ids = self._seed(engine)
        for i in range(10):
            sid = _mk_session(engine, f"追加场{i}", platform="douyin")
            _seed_comments(engine, sid, {"live_comment": 1})
            _mk_batches(engine, sid, 1)
        for url in ("/", "/?platform=douyin", "/?data_type=live",
                    "/?platform=douyin&data_type=live",
                    "/?date_from=2026-12-01&date_to=2026-12-05&data_type=live"):
            _, q = _count_queries(engine, lambda: c.get(url))
            assert q <= 5, (url, q)
        # 空候选集合：不查来源计数、不查批次
        r = c.get("/?platform=douyin&date_from=2030-01-01&date_to=2030-01-02")
        assert r.status_code == 200 and f'data-session-row="{ids["a"]}"' not in r.text
