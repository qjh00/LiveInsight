"""T3: 关键词与趋势 API 集成测试（端到端，带真实 SQLite）。

覆盖：成功路径、session 不存在（404）、空评论、参数边界、GET 端点放行。
"""
from __future__ import annotations

import time
from pathlib import Path

import pytest

from liveinsight.adapters.db import models as dbm
from liveinsight.adapters.db.engine import create_engine
from liveinsight.adapters.db.migrations import upgrade_to_head
from liveinsight.adapters.db.repositories import (
    SqlCommentRepository,
    SqlImportBatchRepository,
    SqlSessionRepository,
)
from liveinsight.domain.models import CommentEvent, ImportBatch, Session
from tests.conftest import make_settings

PROJECT_ROOT = Path(__file__).resolve().parents[2]


# ============================================================
# fixtures
# ============================================================

@pytest.fixture()
def app(tmp_path):
    """返回 create_app 构造的 FastAPI 应用（真实 DB + 所有已注册路由）。"""
    settings = make_settings(tmp_path)
    upgrade_to_head(settings)
    # 强制 Fake 模型（keywords 不调模型但 create_app 会尝试装配）
    import os
    os.environ.setdefault("LIVEINSIGHT_FORCE_FAKE", "1")
    from liveinsight.app import create_app
    return create_app(settings)


@pytest.fixture()
def client(app):
    from fastapi.testclient import TestClient
    return TestClient(app)


def _seed_session(engine, session_id: str, room_id: str, started_at: float):
    repo = SqlSessionRepository(engine)
    repo.create(Session(
        session_id=session_id,
        name=f"测试场次_{session_id}",
        platform="douyin",
        created_at=time.time(),
        updated_at=time.time(),
        room_id=room_id,
        started_at=started_at,
        ended_at=started_at + 3600,
    ))
    return session_id


def _seed_comments(engine, session_id: str, content_prefix: str, n: int,
                   base_ts: float):
    # comments 表有 session_id + batch_id 两个外键，必须先建 import_batch
    batch_repo = SqlImportBatchRepository(engine)
    comment_repo = SqlCommentRepository(engine)
    now = time.time()
    batch_id = "bat_test01abcdef"
    batch_repo.create(ImportBatch(
        batch_id=batch_id, session_id=session_id, source_type="csv",
        status="done", imported_at=now, total_rows=n,
        accepted_rows=n, dedup_rows=0, rejected_rows=0,
        file_name="test.csv",
    ))
    events = [
        CommentEvent(
            source="douyin",
            source_type="import",
            channel_id="ch001",
            author_name=f"用户{i}",
            content=f"{content_prefix}_{i}",
            occurred_at=base_ts + i * 30,
            message_id=f"msg_{i}",
            metadata={},
        )
        for i in range(n)
    ]
    comment_repo.insert_batch(session_id=session_id, batch_id=batch_id, comments=events)


# ============================================================
# 关键词端点
# ============================================================

class TestKeywordsAPI:
    def test_success(self, client, app):
        engine = app.state.engine
        sid = _seed_session(engine, "ses_kwtest01abcdef", "room_kw01", 1_700_000_000.0)
        _seed_comments(engine, sid, "连衣裙好看", 30, base_ts=1_700_000_000.0)

        resp = client.get(f"/api/v1/keywords/{sid}?top_n=10")

        assert resp.status_code == 200
        data = resp.json()
        assert data["session_id"] == sid
        assert data["total_comments"] == 30
        assert len(data["keywords"]) <= 10
        # 每个条目都有必需字段
        for kw in data["keywords"]:
            assert "word" in kw and "count" in kw and "coverage" in kw

    def test_session_not_found(self, client):
        resp = client.get("/api/v1/keywords/ses_nonexist01abcdef?top_n=10")
        assert resp.status_code == 404

    def test_empty_session(self, client, app):
        engine = app.state.engine
        sid = _seed_session(engine, "ses_kwempty02abcdef", "room_kw02", 1_700_000_000.0)

        resp = client.get(f"/api/v1/keywords/{sid}?top_n=10")

        assert resp.status_code == 200
        data = resp.json()
        assert data["total_comments"] == 0
        assert data["keywords"] == []

    def test_top_n_default(self, client, app):
        engine = app.state.engine
        sid = _seed_session(engine, "ses_kwtop03abcdef", "room_kw03", 1_700_000_000.0)
        _seed_comments(engine, sid, "发货快", 100, base_ts=1_700_000_000.0)

        # 不传 top_n → 默认 20
        resp = client.get(f"/api/v1/keywords/{sid}")
        assert resp.status_code == 200
        assert len(resp.json()["keywords"]) <= 20

    def test_top_n_exceeded(self, client, app):
        engine = app.state.engine
        sid = _seed_session(engine, "ses_kwtop04abcdef", "room_kw04", 1_700_000_000.0)
        _seed_comments(engine, sid, "有货", 200, base_ts=1_700_000_000.0)

        resp = client.get(f"/api/v1/keywords/{sid}?top_n=100")
        assert resp.status_code == 200
        # 上限 50
        assert len(resp.json()["keywords"]) <= 50

    def test_get_no_token_needed(self, client, app):
        """GET 端点应放行，无需令牌。"""
        engine = app.state.engine
        sid = _seed_session(engine, "ses_kwnoauth05abcdef", "room_kw05", 1_700_000_000.0)

        resp = client.get(f"/api/v1/keywords/{sid}?top_n=5")
        assert resp.status_code in (200, 404)  # 成功或 session 不存在都行，不应该 403


# ============================================================
# 趋势端点
# ============================================================

class TestTrendsAPI:
    def test_success(self, client, app):
        engine = app.state.engine
        sid = _seed_session(engine, "ses_tr01abcdef", "room_tr01", 1_700_000_000.0)
        _seed_comments(engine, sid, "连衣裙多少钱", 50, base_ts=1_700_000_000.0)

        resp = client.get(
            f"/api/v1/trends/{sid}?keywords=连衣裙,发货&bucket_size=300"
        )

        assert resp.status_code == 200
        data = resp.json()
        assert data["session_id"] == sid
        assert data["bucket_size_seconds"] == 300
        assert data["total_buckets"] >= 1
        assert len(data["buckets"]) >= 1

    def test_session_not_found(self, client):
        resp = client.get("/api/v1/trends/ses_nonexist01abcdef?keywords=连衣裙")
        assert resp.status_code == 404

    def test_empty_keywords(self, client, app):
        engine = app.state.engine
        sid = _seed_session(engine, "ses_tr02abcdef", "room_tr02", 1_700_000_000.0)

        resp = client.get(f"/api/v1/trends/{sid}?keywords=")
        assert resp.status_code == 200
        data = resp.json()
        assert data["buckets"] == []
        assert data["total_buckets"] == 0

    def test_no_keywords_param(self, client, app):
        """不传 keywords 参数 → 返回空。"""
        engine = app.state.engine
        sid = _seed_session(engine, "ses_tr03abcdef", "room_tr03", 1_700_000_000.0)

        resp = client.get(f"/api/v1/trends/{sid}")
        assert resp.status_code == 200
        assert resp.json()["total_buckets"] == 0

    def test_auto_bucket_size(self, client, app):
        """不传 bucket_size → 自动计算。"""
        engine = app.state.engine
        sid = _seed_session(engine, "ses_tr04abcdef", "room_tr04", 1_700_000_000.0)
        _seed_comments(engine, sid, "好看", 20, base_ts=1_700_000_000.0)

        resp = client.get(
            f"/api/v1/trends/{sid}?keywords=好看"
        )
        assert resp.status_code == 200
        data = resp.json()
        # 自动分桶应该返回合理值（60-1800 秒）
        assert 60 <= data["bucket_size_seconds"] <= 1800
