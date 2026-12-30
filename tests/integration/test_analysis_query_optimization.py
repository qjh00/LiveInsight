"""DEV-43 R-43-02：/analysis 主来源统计零 schema 查询收敛 语义对照与查询计数测试。"""
from __future__ import annotations

import re
import time
import uuid
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event

from liveinsight.adapters.db.repositories import (
    SqlCommentRepository,
    SqlImportBatchRepository,
    SqlSessionRepository,
)
from liveinsight.api.session_view_helpers import (
    filter_sessions,
    format_created_date,
    parse_filter_params,
    primary_source_from_counts,
    primary_source_label,
    session_matches_filters,
)
from liveinsight.domain.models import CommentEvent, ImportBatch, Session
from tests.conftest import make_settings


@pytest.fixture
def app_client(tmp_path):
    from liveinsight.app import create_app

    app = create_app(make_settings(tmp_path))
    client = TestClient(app, raise_server_exceptions=False)
    return app, client


def _mk_session(engine, name, platform, created, updated, room_id=None):
    sid = f"ses_{uuid.uuid4().hex[:10]}"
    SqlSessionRepository(engine).create(Session(
        session_id=sid, name=name, platform=platform, room_id=room_id,
        created_at=created, updated_at=updated,
    ))
    return sid


def _seed_comments(engine, sid, counts):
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
                author_name=f"用户{idx}", content=f"评论{idx}",
                occurred_at=1_733_300_000.0 + idx * 5, message_id=f"m_{sid}_{idx}", metadata={},
            ))
            idx += 1
    SqlCommentRepository(engine).insert_batch(sid, batch_id, events)


def _comment_queries(engine, fn):
    stmts = []

    def before(conn, cursor, statement, parameters, context, executemany):
        if "from comments" in " ".join(statement.lower().split()):
            stmts.append(statement)

    sync_engine = getattr(engine, "sync_engine", engine)
    event.listen(sync_engine, "before_cursor_execute", before)
    try:
        response = fn()
    finally:
        event.remove(sync_engine, "before_cursor_execute", before)
    return response, len(stmts)


def _select_options(html: str) -> list[str]:
    m = re.search(r'<select[^>]*id="session-select"[^>]*>(.*?)</select>', html, re.S)
    assert m is not None
    return re.findall(r'<option value="([^"]+)"', m.group(1))


class TestAnalysisParity:
    def _seed(self, engine):
        base = datetime(2026, 12, 1, 9, 0).timestamp()
        specs = [
            ("a", "douyin", base + 0 * 86400, {"live_comment": 3, "csv_upload": 1}),
            ("b", "bilibili", base + 2 * 86400, {"csv_upload": 2}),
            ("c", "douyin", base + 4 * 86400, {"mock": 2, "live_comment": 2}),
            ("d", "kuaishou", base + 5 * 86400, {"weird": 1}),
            ("e", "douyin", base + 7 * 86400, {}),
        ]
        ids = {}
        for i, (tag, platform, created, comments) in enumerate(specs):
            sid = _mk_session(engine, f"分析场{tag}", platform, created, 1000.0 + i)
            ids[tag] = sid
            if comments:
                _seed_comments(engine, sid, comments)
        return ids

    def _reference(self, engine, *, session_id=None, platform=None, date_from=None, date_to=None,
                   data_type=None):
        repo = SqlSessionRepository(engine)
        all_sessions = repo.list(limit=500)
        parsed = parse_filter_params(platform, date_from, date_to, data_type)
        raw = SqlCommentRepository(engine).source_type_counts([s.session_id for s in all_sessions])
        pmap = {k: primary_source_from_counts(v) for k, v in raw.items()}
        matched = filter_sessions(all_sessions, pmap, parsed)[:50]
        current = repo.get(session_id) if session_id else None
        if current is None and not session_id:
            current = matched[0] if matched else None
        mismatch = current is not None and not session_matches_filters(current, pmap, parsed)
        options = []
        if current is not None and all(s.session_id != current.session_id for s in matched):
            options.append((current.session_id, primary_source_label(
                primary_source_from_counts(raw.get(current.session_id, {})))))
        for s in matched:
            options.append((s.session_id, primary_source_label(
                primary_source_from_counts(raw.get(s.session_id, {})))))
        return options, (current.session_id if current else ""), mismatch, parsed

    def test_options_labels_and_current_parity_matrix(self, app_client):
        app, c = app_client
        engine = app.state.engine
        ids = self._seed(engine)
        cases = [
            {},
            {"platform": "douyin"},
            {"platform": "kuaishou"},
            {"date_from": "2026-12-01", "date_to": "2026-12-04"},
            {"data_type": "live"},
            {"data_type": "none"},
            {"data_type": "upload"},
            {"platform": "douyin", "data_type": "live"},
            {"platform": "douyin", "date_from": "2026-12-01", "date_to": "2026-12-05", "data_type": "live"},
            {"platform": "bilibili"},
        ]
        for params in cases:
            qs = "&".join(f"{k}={v}" for k, v in params.items())
            url = f"/analysis?{qs}" if qs else "/analysis"
            r = c.get(url)
            assert r.status_code == 200, url
            expected_opts, expected_current, mismatch, _ = self._reference(engine, **params)
            assert _select_options(r.text) == [sid for sid, _ in expected_opts], url
            for sid, label in expected_opts:
                assert re.search(rf'value="{sid}"[^>]*>[^<]*{re.escape(label)}', r.text), (url, sid, label)
            assert f'session_id={expected_current}' in r.text or f'value="{expected_current}"' in r.text, url
            if mismatch:
                assert "当前场次不符合筛选条件" in r.text, url
        # 显式当前场次不符合筛选：保留并置顶，主来源标签仍正确
        sid_b = ids["b"]
        r = c.get(f"/analysis?session_id={sid_b}&platform=douyin")
        assert r.status_code == 200
        opts = _select_options(r.text)
        assert opts[0] == sid_b, "当前场次应置顶"
        assert "当前场次，不符合筛选" in r.text

    def test_empty_candidates_skip_comment_aggregation(self, app_client):
        app, c = app_client
        engine = app.state.engine
        self._seed(engine)
        r, n = _comment_queries(engine, lambda: c.get("/analysis?platform=custom"))
        assert r.status_code == 200
        assert "没有符合筛选条件的场次" in r.text
        assert n == 0, "候选为空时不应再对全量评论做来源聚合"
