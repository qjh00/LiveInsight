"""DEV-47：真实采集板块三项清晰度修复（IT-47-01～03）。

先红后绿：实现前目标断言应失败；实现后通过。
不访问真实直播间/外网，不调用真实模型。
"""
from __future__ import annotations

import re
import sqlite3
import time
import uuid
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from alembic import command
from fastapi.testclient import TestClient
from httpx import Headers

from tests.conftest import make_settings


# ============================================================
# 公共辅助
# ============================================================

@pytest.fixture
def app_factory(tmp_path):
    from liveinsight.app import create_app

    apps = []

    def _make(sub: str = "a", **overrides):
        d = tmp_path / sub
        d.mkdir(parents=True, exist_ok=True)
        settings = make_settings(d, **overrides)
        app = create_app(settings=settings)
        apps.append(app)
        return app

    yield _make
    for app in apps:
        try:
            app.state.collector_pool.stop_all()
        except Exception:
            pass


def _headers(app) -> Headers:
    return Headers({"x-session-token": app.state.boot_token})


def _create_session(c: TestClient, app, **overrides) -> str:
    payload = {"name": "DEV47测试场", "platform": "douyin"}
    payload.update(overrides)
    r = c.post("/api/v1/sessions", json=payload, headers=_headers(app))
    assert r.status_code == 201, r.text[:300]
    return r.json()["session_id"]


def _seed_comments(app, sid: str, n: int, *, author_ids: list[str] | None = None,
                   author_names: list[str] | None = None) -> str:
    from liveinsight.adapters.db.repositories import (
        SqlCommentRepository,
        SqlImportBatchRepository,
    )
    from liveinsight.domain.models import CommentEvent, ImportBatch

    engine = app.state.engine
    now = time.time()
    bid = f"imp_seed_{uuid.uuid4().hex[:8]}"
    SqlImportBatchRepository(engine).create(ImportBatch(
        batch_id=bid, session_id=sid, source_type="live_comment", status="done",
        imported_at=now, total_rows=n, accepted_rows=n,
        file_name="collect_https://live.douyin.com/123",
    ))
    events = []
    for i in range(n):
        aid = author_ids[i] if author_ids else f"dy_{i}"
        name = author_names[i] if author_names else f"用户昵称{i}"
        events.append(CommentEvent(
            source="live", source_type="live_comment", channel_id="douyin",
            author_id=aid, author_name=name, content=f"评论内容{i}",
            occurred_at=now - n + i, message_id=f"m_{i}",
        ))
    SqlCommentRepository(engine).insert_batch(sid, bid, events)
    return bid


# ============================================================
# IT-47-01：最近评论数量口径 + 加载更多
# ============================================================

class TestDev47最近评论展示:
    def test_IT_47_01_默认15条并显示总数与加载更多(self, app_factory):
        app = app_factory("recent1")
        c = TestClient(app)
        sid = _create_session(c, app)
        _seed_comments(app, sid, 20)

        html = c.get(f"/data?session_id={sid}").text
        assert "最新 15 条 / 场次共 20 条" in html
        assert html.count('class="comment-row"') == 15
        assert "recent_limit=20" in html
        assert "加载更多" in html

    def test_IT_47_01_加载更多后展示全部且不再显示按钮(self, app_factory):
        app = app_factory("recent2")
        c = TestClient(app)
        sid = _create_session(c, app)
        _seed_comments(app, sid, 20)

        html = c.get(f"/data?session_id={sid}&recent_limit=20").text
        assert "最新 20 条 / 场次共 20 条" in html
        assert html.count('class="comment-row"') == 20
        assert "加载更多" not in html

    def test_IT_47_01_片段接口支持limit且非法值回退15(self, app_factory):
        app = app_factory("recent3")
        c = TestClient(app)
        sid = _create_session(c, app)
        _seed_comments(app, sid, 20)

        frag = c.get(f"/sessions/{sid}/recent-comments?limit=20").text
        assert "最新 20 条 / 场次共 20 条" in frag
        assert frag.count('class="comment-row"') == 20

        frag_bad = c.get(f"/sessions/{sid}/recent-comments?limit=abc").text
        assert "最新 15 条 / 场次共 20 条" in frag_bad
        assert frag_bad.count('class="comment-row"') == 15

    def test_IT_47_01_超上限请求被限制到1000(self, app_factory):
        from liveinsight.api.routes_pages import _normalize_recent_limit

        assert _normalize_recent_limit(None) == 15
        assert _normalize_recent_limit("abc") == 15
        assert _normalize_recent_limit("0") == 15
        assert _normalize_recent_limit("-5") == 15
        assert _normalize_recent_limit("20") == 20
        assert _normalize_recent_limit("99999") == 1000


# ============================================================
# IT-47-02：稳定脱敏用户号 + 迁移回填
# ============================================================

class TestDev47稳定脱敏用户号:
    def test_IT_47_02_按author_id生成8位稳定脱敏号(self):
        from liveinsight.domain.identity import mask_author_name

        a1 = mask_author_name("小美", "dy_42")
        a2 = mask_author_name("改名后的小美", "dy_42")
        b1 = mask_author_name("小美", "dy_99")
        assert a1 == a2, "同一 author_id 不因昵称变化而变号"
        assert a1 != b1, "不同 author_id 即使昵称相同也不能撞号"
        assert re.fullmatch(r"用户[0-9A-F]{8}", a1), a1
        assert re.fullmatch(r"用户[0-9A-F]{8}", b1), b1
        # 无 author_id 时保持旧规则，兼容上传数据
        legacy = mask_author_name("alice")
        assert re.fullmatch(r"用户[0-9A-F]{4}", legacy), legacy
        assert mask_author_name(None) == "用户0000"

    def test_IT_47_02_评论入库按author_id生成且同昵称不碰撞(self, app_factory):
        app = app_factory("stable_mask")
        c = TestClient(app)
        sid = _create_session(c, app)
        _seed_comments(
            app, sid, 4,
            author_ids=["dy_42", "dy_42", "dy_99", "dy_42"],
            author_names=["小美", "小美改名", "小美", "小美"],
        )
        from liveinsight.adapters.db.repositories import SqlCommentRepository
        rows = SqlCommentRepository(app.state.engine).fetch_range(sid, None, None)
        by_author: dict[str, set[str]] = {}
        for row in rows:
            by_author.setdefault(row["author_id"], set()).add(row["author_name_masked"])
        assert len(by_author["dy_42"]) == 1
        assert len(by_author["dy_99"]) == 1
        assert by_author["dy_42"] != by_author["dy_99"]
        assert all(re.fullmatch(r"用户[0-9A-F]{8}", m) for m in by_author["dy_42"] | by_author["dy_99"])

    def test_IT_47_02_迁移0015回填历史评论且幂等(self, tmp_path):
        from liveinsight.adapters.db import migrations
        from liveinsight.domain.identity import mask_author_name

        settings = make_settings(tmp_path)
        settings.db_path.parent.mkdir(parents=True, exist_ok=True)
        cfg = migrations._make_config(settings)
        migrations.upgrade_to_head(settings)
        # 退回 0014 模拟升级前历史库（0015 down 会按昵称旧规则还原）
        command.downgrade(cfg, "0014_comments_session_source_index")
        conn = sqlite3.connect(str(settings.db_path))
        try:
            conn.execute(
                "insert into sessions (session_id, name, platform, created_at, updated_at) "
                "values ('ses_mig', '迁移测试', 'douyin', 1, 1)"
            )
            conn.execute(
                "insert into import_batches (batch_id, session_id, source_type, status, imported_at, "
                "total_rows, accepted_rows, rejected_rows, dedup_rows) "
                "values ('bat_mig', 'ses_mig', 'live_comment', 'done', 1, 2, 2, 0, 0)"
            )
            conn.execute(
                "insert into comments (comment_id, session_id, batch_id, source, source_type, "
                "channel_id, author_id, author_name, author_name_masked, content, content_norm, "
                "occurred_at, dedup_key, created_at) values "
                "('cm_1', 'ses_mig', 'bat_mig', 'live', 'live_comment', 'douyin', "
                "'dy_42', '小美', '用户AAAA', '评论1', '评论1', 100, 'dk_1', 1)"
            )
            conn.execute(
                "insert into comments (comment_id, session_id, batch_id, source, source_type, "
                "channel_id, author_id, author_name, author_name_masked, content, content_norm, "
                "occurred_at, dedup_key, created_at) values "
                "('cm_2', 'ses_mig', 'bat_mig', 'upload', 'csv_upload', 'c', "
                "NULL, '小明', '用户BBBB', '评论2', '评论2', 101, 'dk_2', 1)"
            )
            conn.commit()
        finally:
            conn.close()

        migrations.upgrade_to_head(settings)
        expected = mask_author_name("小美", "dy_42")
        conn = sqlite3.connect(str(settings.db_path))
        try:
            rows = dict(conn.execute(
                "select comment_id, author_name_masked from comments where session_id='ses_mig'"
            ).fetchall())
        finally:
            conn.close()
        assert rows["cm_1"] == expected
        assert re.fullmatch(r"用户[0-9A-F]{8}", rows["cm_1"])
        assert rows["cm_2"] == "用户BBBB", "无 author_id 的上传评论保持原值"
        # 重复升级幂等
        migrations.upgrade_to_head(settings)
        conn = sqlite3.connect(str(settings.db_path))
        try:
            again = conn.execute(
                "select author_name_masked from comments where comment_id='cm_1'"
            ).fetchone()[0]
        finally:
            conn.close()
        assert again == expected


# ============================================================
# IT-47-03：历史 processing 清理 + 后台启动失败结束批次 + 停止后刷新
# ============================================================

class TestDev47批次状态:
    def _seed_db_batches(self, settings):
        """在 app 创建前直接种入 processing/done 批次。"""
        from liveinsight.adapters.db import migrations

        migrations.upgrade_to_head(settings)
        conn = sqlite3.connect(str(settings.db_path))
        try:
            conn.execute(
                "insert into sessions (session_id, name, platform, created_at, updated_at) "
                "values ('ses_stale', '旧采集场', 'douyin', 1, 1)"
            )
            for bid, status in (("imp_stale", "processing"), ("imp_done", "done")):
                conn.execute(
                    "insert into import_batches (batch_id, session_id, source_type, status, "
                    "imported_at, total_rows, accepted_rows, rejected_rows, dedup_rows) "
                    "values (?, 'ses_stale', 'live_comment', ?, 1, 0, 0, 0, 0)",
                    (bid, status),
                )
            conn.commit()
        finally:
            conn.close()

    def test_IT_47_03_启动时历史processing批次标记失败(self, tmp_path):
        from liveinsight.app import create_app

        d = tmp_path / "stale_cleanup"
        d.mkdir()
        settings = make_settings(d)
        self._seed_db_batches(settings)
        create_app(settings=settings)

        conn = sqlite3.connect(str(settings.db_path))
        try:
            rows = {
                r[0]: (r[1], r[2])
                for r in conn.execute(
                    "select batch_id, status, error_summary from import_batches"
                ).fetchall()
            }
        finally:
            conn.close()
        assert rows["imp_stale"][0] == "failed"
        assert rows["imp_stale"][1] and (
            "服务重启" in rows["imp_stale"][1] or "中断" in rows["imp_stale"][1]
        )
        assert rows["imp_done"][0] == "done"

    def _make_service(self, tmp_path):
        from liveinsight.adapters.collector.fake_collector import FakeCollector
        from liveinsight.adapters.collector.pool import CollectorPool
        from liveinsight.adapters.db import models as dbm
        from liveinsight.adapters.db.repositories import (
            SqlCommentRepository,
            SqlImportBatchRepository,
            SqlRecordingGapRepository,
            SqlSessionRepository,
        )
        from liveinsight.application.collection import CollectionAppService
        from liveinsight.domain.models import Session
        from unittest.mock import MagicMock

        db_path = tmp_path / f"collection_{uuid.uuid4().hex[:6]}.db"
        engine = sa.create_engine(
            f"sqlite:///{db_path}",
            echo=False,
            poolclass=sa.pool.StaticPool,
            connect_args={"check_same_thread": False},
        )
        dbm.metadata.create_all(engine)
        session_repo = SqlSessionRepository(engine)
        batch_repo = SqlImportBatchRepository(engine)
        comment_repo = SqlCommentRepository(engine)
        gap_repo = SqlRecordingGapRepository(engine)
        now = time.time()
        sid = f"ses_{uuid.uuid4().hex[:12]}"
        session_repo.create(Session(
            session_id=sid, name="失败收尾测试", platform="douyin",
            created_at=now, updated_at=now, room_id="https://live.douyin.com/123",
            started_at=now - 60, ended_at=None,
        ))
        fake = FakeCollector(interval_ms=5000, gap_interval=0, max_comments=1)
        settings = MagicMock()
        settings.collector_provider = "fake"
        settings.allow_real_collection = True
        settings.collector_room_url = ""
        settings.max_concurrent_collectors = 5
        pool = CollectorPool(settings)
        pool._fake_singleton = fake
        svc = CollectionAppService(
            session_repo=session_repo, batch_repo=batch_repo,
            comment_repo=comment_repo, gap_repo=gap_repo,
            pool=pool, allow_real_collection=True,
        )
        return svc, session_repo, batch_repo, gap_repo, pool, sid

    def test_IT_47_03_后台BLOCKED空档自动将批次标记失败(self, tmp_path):
        from liveinsight.ports.live_collector import GapType, RecordingGap

        svc, _session_repo, batch_repo, gap_repo, pool, sid = self._make_service(tmp_path)
        handle = svc.start_collection(sid, room_url="https://live.douyin.com/123")
        try:
            svc._on_gap(
                sid, handle.collector_id,
                RecordingGap(
                    collector_id=handle.collector_id,
                    gap_type=GapType.BLOCKED,
                    started_at=time.time(),
                    reason_detail="浏览器启动失败: missing browser",
                ),
            )
            batch = batch_repo.get(handle.batch_id)
            assert batch is not None
            assert batch.status == "failed"
            assert batch.error_summary and "浏览器启动失败" in batch.error_summary
            assert svc.list_active_collections() == []
            gaps = gap_repo.list_by_collector(handle.collector_id)
            assert len(gaps) == 1
        finally:
            pool.stop_all()

    def test_IT_47_03_DISCONNECTED空档不结束批次(self, tmp_path):
        from liveinsight.ports.live_collector import GapType, RecordingGap

        svc, _session_repo, batch_repo, _gap_repo, pool, sid = self._make_service(tmp_path)
        handle = svc.start_collection(sid, room_url="https://live.douyin.com/123")
        try:
            svc._on_gap(
                sid, handle.collector_id,
                RecordingGap(
                    collector_id=handle.collector_id,
                    gap_type=GapType.DISCONNECTED,
                    started_at=time.time(),
                    reason_detail="WebSocket 断开",
                ),
            )
            batch = batch_repo.get(handle.batch_id)
            assert batch is not None and batch.status == "processing"
            assert len(svc.list_active_collections()) == 1
        finally:
            try:
                svc.stop_collection(handle.collector_id)
            except Exception:
                pass
            pool.stop_all()

    def test_IT_47_03_停止按钮走JS并在成功后刷新页面(self, app_factory):
        app = app_factory("stopjs", allow_real_collection=True, collector_provider="fake")
        c = TestClient(app)
        sid = _create_session(c, app)
        app.state.collection_app._active = {
            "col_stop_js": SimpleNamespace(
                session_id=sid,
                total_comments=3,
                total_gaps=0,
                collector_status="running",
                room_id="https://live.douyin.com/123",
                mode="fake",
                batch_id="imp_x",
                platform="douyin",
                started_at=time.time(),
            )
        }
        html = c.get(f"/data?session_id={sid}").text
        frag = c.get(f"/sessions/{sid}/collector").text
        assert "function stopCollection" in html
        assert "window.location.reload()" in html
        assert "/stop" in html
        assert 'data-collector-id="col_stop_js"' in frag
        assert 'onclick="stopCollection(event)"' in frag
        assert 'hx-target="#collector-panel"' not in frag
