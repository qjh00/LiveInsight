"""DEV-42 T2/T4：采集地址保存、启动规则与 /data 采集卡集成测试（先红后绿）。

T2 覆盖：POST /collections/{sid}/start 可选 room_url（表单/查询优先级）、
地址规范化落库、全局兜底不落库、真实模式缺地址/非法地址/平台不支持错误、
保存场次失败 500、Fake 旧兼容，以及 PATCH room_id 地址形态校验。
"""
from __future__ import annotations

import csv as csv_module
import io
import re
import time
import uuid
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from liveinsight.adapters.collector.fake_collector import FakeCollector
from liveinsight.adapters.db.repositories import (
    SqlImportBatchRepository,
    SqlSessionRepository,
)
from liveinsight.app import create_app
from liveinsight.domain.models import Session
from tests.conftest import make_settings


# ======================================================================== helpers

@pytest.fixture()
def app_factory(tmp_path):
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


def _headers(app) -> dict:
    return {"X-Session-Token": app.state.boot_token}


def _create_session(c: TestClient, app, *, name="测试场", platform="bilibili", room_id=None) -> str:
    payload = {"name": name, "platform": platform}
    if room_id is not None:
        payload["room_id"] = room_id
    r = c.post("/api/v1/sessions", json=payload, headers=_headers(app))
    assert r.status_code == 201, r.text[:300]
    return r.json()["session_id"]


def _session(app, sid: str):
    return SqlSessionRepository(app.state.engine).get(sid)


def _batches(app, sid: str):
    return SqlImportBatchRepository(app.state.engine).list_by_session(sid)


def _inject_fake_for_playwright(app, platform: str = "bilibili"):
    """PLAYWRIGHT 模式下注入 FakeCollector，验证启动链路但不启动真实浏览器。"""
    fc = FakeCollector(interval_ms=500, gap_interval=0, max_comments=1)
    app.state.collector_pool._playwright_by_platform[platform] = fc
    return fc


def _stop_started(app, client, sid: str, collector_id: str):
    r = client.post(
        f"/api/v1/collections/{sid}/{collector_id}/stop",
        headers=_headers(app),
    )
    return r


# ======================================================================== T2: 启动地址解析

class TestCollectionStartRoomUrl:
    def test_form_room_url_normalized_saved_and_response_contract(self, app_factory):
        app = app_factory("form", allow_real_collection=True, collector_provider="fake")
        c = TestClient(app)
        sid = _create_session(c, app, platform="bilibili")
        r = c.post(
            f"/api/v1/collections/{sid}/start",
            headers=_headers(app),
            data={"room_url": "22637261"},
        )
        assert r.status_code == 201, r.text[:400]
        body = r.json()
        assert set(body.keys()) == {"collector_id", "batch_id", "session_id"}
        assert body["session_id"] == sid
        try:
            s = _session(app, sid)
            assert s.room_id == "https://live.bilibili.com/22637261"
            assert s.started_at is not None
            batches = _batches(app, sid)
            assert len(batches) == 1
            assert batches[0].batch_id == body["batch_id"]
            assert batches[0].file_name == "collect_https://live.bilibili.com/22637261"
            state = app.state.collection_app._active[body["collector_id"]]
            assert state.room_id == "https://live.bilibili.com/22637261"
            assert state.mode == "fake"
        finally:
            _stop_started(app, c, sid, body["collector_id"])

    def test_query_room_url_used_when_no_form(self, app_factory):
        app = app_factory("query", allow_real_collection=True, collector_provider="fake")
        c = TestClient(app)
        sid = _create_session(c, app, platform="douyin")
        r = c.post(
            f"/api/v1/collections/{sid}/start",
            params={"room_url": "123456"},
            headers=_headers(app),
        )
        assert r.status_code == 201, r.text[:400]
        body = r.json()
        try:
            assert _session(app, sid).room_id == "https://live.douyin.com/123456"
        finally:
            _stop_started(app, c, sid, body["collector_id"])

    def test_form_priority_over_query(self, app_factory):
        app = app_factory("prio", allow_real_collection=True, collector_provider="fake")
        c = TestClient(app)
        sid = _create_session(c, app, platform="kuaishou")
        r = c.post(
            f"/api/v1/collections/{sid}/start",
            params={"room_url": "111"},
            headers=_headers(app),
            data={"room_url": "222"},
        )
        assert r.status_code == 201, r.text[:400]
        body = r.json()
        try:
            assert _session(app, sid).room_id == "https://live.kuaishou.com/u/222"
        finally:
            _stop_started(app, c, sid, body["collector_id"])

    def test_empty_form_falls_back_to_query(self, app_factory):
        app = app_factory("fallbackq", allow_real_collection=True, collector_provider="fake")
        c = TestClient(app)
        sid = _create_session(c, app, platform="bilibili")
        r = c.post(
            f"/api/v1/collections/{sid}/start",
            params={"room_url": "111"},
            headers=_headers(app),
            data={"room_url": ""},
        )
        assert r.status_code == 201, r.text[:400]
        body = r.json()
        try:
            assert _session(app, sid).room_id == "https://live.bilibili.com/111"
        finally:
            _stop_started(app, c, sid, body["collector_id"])

    def test_explicit_overrides_saved_session_address(self, app_factory):
        app = app_factory("override", allow_real_collection=True, collector_provider="fake")
        c = TestClient(app)
        sid = _create_session(
            c, app, platform="bilibili", room_id="https://live.bilibili.com/111"
        )
        r = c.post(
            f"/api/v1/collections/{sid}/start",
            headers=_headers(app),
            data={"room_url": "222"},
        )
        assert r.status_code == 201, r.text[:400]
        body = r.json()
        try:
            assert _session(app, sid).room_id == "https://live.bilibili.com/222"
            assert _batches(app, sid)[0].file_name == "collect_https://live.bilibili.com/222"
        finally:
            _stop_started(app, c, sid, body["collector_id"])

    def test_old_client_without_room_url_uses_saved_session(self, app_factory):
        app = app_factory("oldclient", allow_real_collection=True, collector_provider="fake")
        c = TestClient(app)
        sid = _create_session(
            c, app, platform="bilibili", room_id="https://live.bilibili.com/111"
        )
        r = c.post(f"/api/v1/collections/{sid}/start", headers=_headers(app))
        assert r.status_code == 201, r.text[:400]
        body = r.json()
        try:
            state = app.state.collection_app._active[body["collector_id"]]
            assert state.room_id == "https://live.bilibili.com/111"
        finally:
            _stop_started(app, c, sid, body["collector_id"])

    def test_global_default_used_but_not_written_to_session(self, app_factory):
        app = app_factory(
            "global",
            allow_real_collection=True,
            collector_provider="fake",
            collector_room_url="https://live.bilibili.com/999",
        )
        c = TestClient(app)
        sid = _create_session(c, app, platform="bilibili")
        r = c.post(f"/api/v1/collections/{sid}/start", headers=_headers(app))
        assert r.status_code == 201, r.text[:400]
        body = r.json()
        try:
            s = _session(app, sid)
            assert s.room_id is None, "全局兜底地址不应写入场次 room_id"
            assert s.started_at is not None
            assert _batches(app, sid)[0].file_name == "collect_https://live.bilibili.com/999"
            state = app.state.collection_app._active[body["collector_id"]]
            assert state.room_id == "https://live.bilibili.com/999"
        finally:
            _stop_started(app, c, sid, body["collector_id"])

    def test_invalid_global_default_rejected_no_side_effects(self, app_factory):
        app = app_factory(
            "badglobal",
            allow_real_collection=True,
            collector_provider="fake",
            collector_room_url="https://other.example.com/x",
        )
        c = TestClient(app)
        sid = _create_session(c, app, platform="bilibili")
        r = c.post(f"/api/v1/collections/{sid}/start", headers=_headers(app))
        assert r.status_code == 400, r.text[:400]
        assert r.json()["code"] == "COLLECTOR_ROOM_URL_INVALID"
        s = _session(app, sid)
        assert s.room_id is None and s.started_at is None
        assert _batches(app, sid) == []
        assert app.state.collection_app._active == {}


class TestCollectionStartPlaywrightMode:
    def test_missing_all_addresses_returns_400_required(self, app_factory):
        app = app_factory(
            "pwmissing",
            allow_real_collection=True,
            collector_provider="playwright",
        )
        c = TestClient(app)
        sid = _create_session(c, app, platform="bilibili")
        r = c.post(f"/api/v1/collections/{sid}/start", headers=_headers(app))
        assert r.status_code == 400, r.text[:400]
        assert r.json()["code"] == "ROOM_URL_REQUIRED"
        s = _session(app, sid)
        assert s.room_id is None and s.started_at is None
        assert _batches(app, sid) == []
        assert app.state.collection_app._active == {}

    def test_uses_saved_session_address_and_normalizes(self, app_factory):
        app = app_factory(
            "pwsession", allow_real_collection=True, collector_provider="playwright"
        )
        _inject_fake_for_playwright(app, "bilibili")
        c = TestClient(app)
        sid = _create_session(c, app, platform="bilibili", room_id="22637261")
        r = c.post(f"/api/v1/collections/{sid}/start", headers=_headers(app))
        assert r.status_code == 201, r.text[:400]
        body = r.json()
        try:
            state = app.state.collection_app._active[body["collector_id"]]
            assert state.room_id == "https://live.bilibili.com/22637261"
            assert state.mode == "playwright"
            assert _batches(app, sid)[0].file_name == "collect_https://live.bilibili.com/22637261"
        finally:
            _stop_started(app, c, sid, body["collector_id"])

    def test_invalid_explicit_rejected_without_overwriting_saved(self, app_factory):
        app = app_factory(
            "pwinvalid", allow_real_collection=True, collector_provider="playwright"
        )
        c = TestClient(app)
        sid = _create_session(
            c, app, platform="bilibili", room_id="https://live.bilibili.com/111"
        )
        r = c.post(
            f"/api/v1/collections/{sid}/start",
            headers=_headers(app),
            data={"room_url": "javascript:alert(1)"},
        )
        assert r.status_code == 400, r.text[:400]
        assert r.json()["code"] == "COLLECTOR_ROOM_URL_INVALID"
        assert "javascript" not in r.json()["message"].lower()
        assert _session(app, sid).room_id == "https://live.bilibili.com/111"
        assert _batches(app, sid) == []
        assert app.state.collection_app._active == {}

    def test_plain_label_saved_room_rejected_in_playwright_mode(self, app_factory):
        app = app_factory(
            "pwlabel", allow_real_collection=True, collector_provider="playwright"
        )
        c = TestClient(app)
        sid = _create_session(c, app, platform="bilibili", room_id="room_real_live")
        r = c.post(f"/api/v1/collections/{sid}/start", headers=_headers(app))
        assert r.status_code == 400, r.text[:400]
        assert r.json()["code"] == "COLLECTOR_ROOM_URL_INVALID"
        assert _batches(app, sid) == []

    def test_invalid_global_default_rejected_in_playwright_mode(self, app_factory):
        app = app_factory(
            "pwbadglobal",
            allow_real_collection=True,
            collector_provider="playwright",
            collector_room_url="https://other.example.com/x",
        )
        c = TestClient(app)
        sid = _create_session(c, app, platform="bilibili")
        r = c.post(f"/api/v1/collections/{sid}/start", headers=_headers(app))
        assert r.status_code == 400, r.text[:400]
        assert r.json()["code"] == "COLLECTOR_ROOM_URL_INVALID"
        assert _batches(app, sid) == []

    def test_unsupported_platform_custom_returns_400(self, app_factory):
        app = app_factory(
            "pwcustom", allow_real_collection=True, collector_provider="playwright"
        )
        c = TestClient(app)
        sid = _create_session(c, app, platform="custom")
        for kwargs in ({}, {"data": {"room_url": "https://live.bilibili.com/1"}}):
            r = c.post(
                f"/api/v1/collections/{sid}/start",
                headers=_headers(app),
                **kwargs,
            )
            assert r.status_code == 400, r.text[:400]
            assert r.json()["code"] == "COLLECTOR_PLATFORM_UNSUPPORTED"
        assert _batches(app, sid) == []
        assert app.state.collection_app._active == {}

    def test_fake_custom_with_explicit_returns_400(self, app_factory):
        app = app_factory("fakecustom", allow_real_collection=True, collector_provider="fake")
        c = TestClient(app)
        sid = _create_session(c, app, platform="custom")
        r = c.post(
            f"/api/v1/collections/{sid}/start",
            headers=_headers(app),
            data={"room_url": "22637261"},
        )
        assert r.status_code == 400, r.text[:400]
        assert r.json()["code"] == "COLLECTOR_PLATFORM_UNSUPPORTED"
        assert _batches(app, sid) == []

    def test_fake_custom_without_any_address_returns_400(self, app_factory):
        app = app_factory("fakecustomempty", allow_real_collection=True, collector_provider="fake")
        c = TestClient(app)
        sid = _create_session(c, app, platform="custom")
        r = c.post(f"/api/v1/collections/{sid}/start", headers=_headers(app))
        assert r.status_code == 400, r.text[:400]
        assert r.json()["code"] == "COLLECTOR_PLATFORM_UNSUPPORTED"
        assert _batches(app, sid) == []
        assert app.state.collection_app._active == {}


class TestCollectionStartCompatibilityAndErrors:
    def test_playwright_whitespace_explicit_returns_invalid(self, app_factory):
        app = app_factory(
            "pwwhitespace", allow_real_collection=True, collector_provider="playwright"
        )
        c = TestClient(app)
        sid = _create_session(c, app, platform="bilibili")
        r = c.post(
            f"/api/v1/collections/{sid}/start",
            headers=_headers(app),
            data={"room_url": "   "},
        )
        assert r.status_code == 400, r.text[:400]
        assert r.json()["code"] == "COLLECTOR_ROOM_URL_INVALID"
        assert _batches(app, sid) == []

    def test_fake_demo_without_any_address_still_starts_legacy_fallback(self, app_factory):
        app = app_factory("fakedemo", allow_real_collection=True, collector_provider="fake")
        c = TestClient(app)
        sid = _create_session(c, app, platform="bilibili")
        r = c.post(f"/api/v1/collections/{sid}/start", headers=_headers(app))
        assert r.status_code == 201, r.text[:400]
        body = r.json()
        try:
            state = app.state.collection_app._active[body["collector_id"]]
            assert state.room_id == sid, "演示模式无地址保留旧 session_id 兜底"
            assert _session(app, sid).room_id is None, "演示兜底不写入 session.room_id"
        finally:
            _stop_started(app, c, sid, body["collector_id"])

    def test_fake_demo_plain_session_label_compatible(self, app_factory):
        app = app_factory("fakelabel", allow_real_collection=True, collector_provider="fake")
        c = TestClient(app)
        sid = _create_session(c, app, platform="douyin", room_id="room_collect_001")
        r = c.post(f"/api/v1/collections/{sid}/start", headers=_headers(app))
        assert r.status_code == 201, r.text[:400]
        body = r.json()
        try:
            assert app.state.collection_app._active[body["collector_id"]].room_id == "room_collect_001"
        finally:
            _stop_started(app, c, sid, body["collector_id"])

    def test_fake_demo_explicit_invalid_still_rejected(self, app_factory):
        app = app_factory("fakeinvalid", allow_real_collection=True, collector_provider="fake")
        c = TestClient(app)
        sid = _create_session(c, app, platform="douyin", room_id="room_collect_001")
        r = c.post(
            f"/api/v1/collections/{sid}/start",
            headers=_headers(app),
            data={"room_url": "not-a-valid-target"},
        )
        assert r.status_code == 400, r.text[:400]
        assert r.json()["code"] == "COLLECTOR_ROOM_URL_INVALID"
        assert _batches(app, sid) == []

    def test_start_requires_token_gate_and_404(self, app_factory):
        app_off = app_factory("gateoff", allow_real_collection=False)
        c_off = TestClient(app_off)
        sid_off = _create_session(c_off, app_off, platform="bilibili")
        r = c_off.post(
            f"/api/v1/collections/{sid_off}/start",
            headers=_headers(app_off),
            data={"room_url": "22637261"},
        )
        assert r.status_code == 403
        assert r.json()["code"] == "COLLECTION_DISABLED"

        app = app_factory("gateon", allow_real_collection=True, collector_provider="fake")
        c = TestClient(app)
        sid = _create_session(c, app, platform="bilibili")
        assert c.post(f"/api/v1/collections/{sid}/start", data={"room_url": "22637261"}).status_code == 403
        r404 = c.post(
            "/api/v1/collections/ses_nope/start",
            headers=_headers(app),
            data={"room_url": "22637261"},
        )
        assert r404.status_code == 404
        assert r404.json()["code"] == "SESSION_NOT_FOUND"

    def test_session_update_failure_returns_500_no_batch(self, app_factory, monkeypatch):
        app = app_factory("updatefail", allow_real_collection=True, collector_provider="fake")
        c = TestClient(app)
        sid = _create_session(c, app, platform="bilibili")

        def _boom(*args, **kwargs):
            raise RuntimeError("db down")

        monkeypatch.setattr(app.state.collection_app._session, "update", _boom)
        r = c.post(
            f"/api/v1/collections/{sid}/start",
            headers=_headers(app),
            data={"room_url": "22637261"},
        )
        assert r.status_code == 500, r.text[:400]
        assert r.json()["code"] == "COLLECTION_START_FAILED"
        assert _batches(app, sid) == []
        assert app.state.collection_app._active == {}
        s = _session(app, sid)
        assert s.room_id is None and s.started_at is None


# ======================================================================== T2: PATCH 地址形态校验

class TestSessionPatchRoomAddress:
    def test_patch_numeric_room_id_normalized(self, app_factory):
        app = app_factory("patchnum")
        c = TestClient(app)
        sid = _create_session(c, app, platform="bilibili")
        r = c.patch(
            f"/api/v1/sessions/{sid}",
            json={"room_id": "22637261"},
            headers=_headers(app),
        )
        assert r.status_code == 200, r.text[:400]
        assert r.json()["room_id"] == "https://live.bilibili.com/22637261"
        assert _session(app, sid).room_id == "https://live.bilibili.com/22637261"

    def test_patch_url_normalized_drops_query_and_default_port(self, app_factory):
        app = app_factory("patchurl")
        c = TestClient(app)
        sid = _create_session(c, app, platform="douyin")
        r = c.patch(
            f"/api/v1/sessions/{sid}",
            json={"room_id": "https://LIVE.DOUYIN.COM:443/123?from=x#f"},
            headers=_headers(app),
        )
        assert r.status_code == 200, r.text[:400]
        assert r.json()["room_id"] == "https://live.douyin.com/123"

    @pytest.mark.parametrize(
        "bad",
        [
            "javascript:alert(1)",
            "file:///etc/passwd",
            "http://live.bilibili.com/1",
            "https://evil.example.com/1",
            "https://127.0.0.1/1",
            "https://live.bilibili.com:8443/1",
            "https://live.bilibili.com/" + "a" * 500,
        ],
    )
    def test_patch_invalid_address_like_returns_400(self, app_factory, bad):
        app = app_factory("patchbad")
        c = TestClient(app)
        sid = _create_session(
            c, app, platform="bilibili", room_id="https://live.bilibili.com/111"
        )
        r = c.patch(
            f"/api/v1/sessions/{sid}",
            json={"room_id": bad},
            headers=_headers(app),
        )
        assert r.status_code == 400, r.text[:400]
        assert r.json()["code"] == "COLLECTOR_ROOM_URL_INVALID"
        assert "SECRET" not in r.json().get("message", "")
        assert _session(app, sid).room_id == "https://live.bilibili.com/111"

    @pytest.mark.parametrize("label", ["room_real_live", "ROOM-EVD", "测试房间"])
    def test_patch_plain_room_label_kept_as_is(self, app_factory, label):
        app = app_factory("patchlabel")
        c = TestClient(app)
        sid = _create_session(c, app, platform="bilibili")
        r = c.patch(
            f"/api/v1/sessions/{sid}",
            json={"room_id": label},
            headers=_headers(app),
        )
        assert r.status_code == 200, r.text[:400]
        assert r.json()["room_id"] == label

    def test_patch_custom_platform_room_identifier_not_validated(self, app_factory):
        app = app_factory("patchcustom")
        c = TestClient(app)
        sid = _create_session(c, app, platform="custom")
        for raw in ("22637261", "https://evil.example.com/1", "javascript:alert(1)"):
            r = c.patch(
                f"/api/v1/sessions/{sid}",
                json={"room_id": raw},
                headers=_headers(app),
            )
            assert r.status_code == 200, r.text[:400]
            assert r.json()["room_id"] == raw

    def test_patch_name_unaffected(self, app_factory):
        app = app_factory("patchname")
        c = TestClient(app)
        sid = _create_session(c, app, platform="bilibili", room_id="room_real_live")
        r = c.patch(
            f"/api/v1/sessions/{sid}",
            json={"name": "改名"},
            headers=_headers(app),
        )
        assert r.status_code == 200
        assert r.json()["room_id"] == "room_real_live"

    def test_patch_platform_not_persisted_in_this_round(self, app_factory):
        """DEV-42 非目标（DEV-46 追加恢复）：平台由新建场次时选定；真实采集面板只读展示，仓储层不落库 platform。"""
        app = app_factory("patchplatform")
        c = TestClient(app)
        sid = _create_session(c, app, platform="douyin")
        r = c.patch(
            f"/api/v1/sessions/{sid}",
            json={"platform": "kuaishou"},
            headers=_headers(app),
        )
        assert r.status_code == 200, r.text[:400]
        assert r.json()["platform"] == "douyin"
        assert _session(app, sid).platform == "douyin"

    def test_patch_room_id_unknown_session_returns_404(self, app_factory):
        app = app_factory("patchnf")
        c = TestClient(app)
        r = c.patch(
            "/api/v1/sessions/ses_nope",
            json={"room_id": "22637261"},
            headers=_headers(app),
        )
        assert r.status_code == 404
        assert r.json()["code"] == "SESSION_NOT_FOUND"

    def test_patch_whitespace_only_room_id_returns_400(self, app_factory):
        app = app_factory("patchws")
        c = TestClient(app)
        sid = _create_session(
            c, app, platform="bilibili", room_id="https://live.bilibili.com/111"
        )
        r = c.patch(
            f"/api/v1/sessions/{sid}",
            json={"room_id": "   "},
            headers=_headers(app),
        )
        assert r.status_code == 400, r.text[:400]
        assert r.json()["code"] == "COLLECTOR_ROOM_URL_INVALID"
        assert _session(app, sid).room_id == "https://live.bilibili.com/111"

    def test_patch_room_id_changes_compare_room_grouping(self, app_factory):
        from liveinsight.adapters.db import models as dbm

        app = app_factory("patchcompare")
        c = TestClient(app)
        sid1 = _create_session(
            c, app, name="对比一", platform="bilibili", room_id="https://live.bilibili.com/111"
        )
        sid2 = _create_session(
            c, app, name="对比二", platform="bilibili", room_id="https://live.bilibili.com/111"
        )
        now = time.time()
        with app.state.engine.begin() as conn:
            for i, sid in enumerate((sid1, sid2)):
                conn.execute(dbm.runs.insert().values(
                    run_id=f"run_p2cmp_{i}", session_id=sid, run_type="theme_analysis",
                    status="succeeded", started_at=now, finished_at=now + 1,
                    prompt_id="theme", prompt_version="v1", model_id="fake",
                ))
        old_html = c.get("/compare").text
        assert "https://live.bilibili.com/111" in old_html
        for sid in (sid1, sid2):
            r = c.patch(
                f"/api/v1/sessions/{sid}",
                json={"room_id": "222"},
                headers=_headers(app),
            )
            assert r.status_code == 200, r.text[:300]
        new_html = c.get("/compare").text
        assert "https://live.bilibili.com/222" in new_html
        assert "https://live.bilibili.com/111" not in new_html
        # 分析运行记录保持不变
        from liveinsight.adapters.db.repositories import SqlRunRepository

        runs = SqlRunRepository(app.state.engine)
        assert len(runs.list_by_session(sid1)) == 1
        assert len(runs.list_by_session(sid2)) == 1


# ======================================================================== T4: /data 采集卡与片段

def _make_csv(rows) -> bytes:
    header = ["room_id", "content", "recv_at", "msg_id", "user_id", "nickname"]
    buf = io.StringIO()
    w = csv_module.writer(buf, lineterminator="\n")
    w.writerow(header)
    for row in rows:
        w.writerow(row)
    return buf.getvalue().encode("utf-8")


def _upload_one_comment(app, c: TestClient, sid: str):
    r = c.post(
        f"/api/v1/sessions/{sid}/imports",
        headers=_headers(app),
        files={"file": ("p2.csv", _make_csv([["room888", "一条评论", "1733300000", "m1", "u1", "小明"]]), "text/csv")},
    )
    assert r.status_code == 201, r.text[:300]


class TestDataPageCollectorCard:
    def test_gate_off_readonly_no_input_or_buttons(self, app_factory):
        app = app_factory("t4gateoff", allow_real_collection=False)
        c = TestClient(app)
        sid = _create_session(
            c, app, platform="bilibili", room_id="https://live.bilibili.com/111"
        )
        html = c.get(f"/data?session_id={sid}").text
        assert "真实采集功能未启用" in html
        assert "当前场次平台" in html and "B站" in html
        assert "演示采集器（Fake）" in html
        assert "https://live.bilibili.com/111" in html
        assert "来源：当前场次" in html
        assert 'id="collector-room-url"' not in html
        assert "保存地址" not in html
        assert "开始采集" not in html and "开始演示采集" not in html
        # 片段同样状态，且不输出令牌
        frag = c.get(f"/sessions/{sid}/collector")
        assert frag.status_code == 200
        assert "真实采集功能未启用" in frag.text
        assert "当前场次平台" in frag.text and "演示采集器（Fake）" in frag.text
        assert "https://live.bilibili.com/111" in frag.text
        assert 'id="collector-room-url"' not in frag.text
        assert "保存地址" not in frag.text
        assert "开始采集" not in frag.text and "开始演示采集" not in frag.text
        assert app.state.boot_token not in frag.text

    def test_gate_on_fake_saved_address_prefill_and_demo_warning(self, app_factory):
        app = app_factory("t4fake", allow_real_collection=True, collector_provider="fake")
        c = TestClient(app)
        sid = _create_session(
            c, app, platform="bilibili", room_id="https://live.bilibili.com/22637261"
        )
        html = c.get(f"/data?session_id={sid}").text
        assert "当前场次平台" in html and "B站" in html
        assert "演示采集器（Fake）" in html
        assert "当前为本地演示采集器：不会访问真实直播间，产出仅用于演示/测试。" in html
        assert "https://live.bilibili.com/22637261" in html
        assert "来源：当前场次" in html
        assert 'id="collector-room-url"' in html
        assert re.search(
            r'id="collector-room-url"[^>]*value="https://live\.bilibili\.com/22637261"', html
        )
        assert "保存地址" in html
        assert "开始演示采集" in html
        assert "开始真实采集" not in html
        # 片段与首屏一致
        frag = c.get(f"/sessions/{sid}/collector").text
        for text in (
            "当前场次平台",
            "B站",
            "演示采集器（Fake）",
            "当前为本地演示采集器：不会访问真实直播间，产出仅用于演示/测试。",
            "https://live.bilibili.com/22637261",
            "来源：当前场次",
            "保存地址",
            "开始演示采集",
        ):
            assert text in frag, f"片段缺少：{text}"
        assert re.search(
            r'id="collector-room-url"[^>]*value="https://live\.bilibili\.com/22637261"', frag
        )
        assert app.state.boot_token not in frag

    def test_gate_on_no_session_address_global_default_shown_and_input_empty(self, app_factory):
        app = app_factory(
            "t4global",
            allow_real_collection=True,
            collector_provider="fake",
            collector_room_url="https://live.bilibili.com/22637261",
        )
        c = TestClient(app)
        sid = _create_session(c, app, platform="bilibili")
        html = c.get(f"/data?session_id={sid}").text
        assert "https://live.bilibili.com/22637261" in html
        assert "全局配置（LIVEINSIGHT_COLLECTOR_ROOM_URL）" in html
        assert "来源：全局配置" in html
        assert re.search(r'id="collector-room-url"[^>]*value=""', html)
        assert "留空" in html
        frag = c.get(f"/sessions/{sid}/collector").text
        assert "来源：全局配置" in frag
        assert re.search(r'id="collector-room-url"[^>]*value=""', frag)

    def test_gate_on_playwright_mode_label_and_real_button(self, app_factory):
        app = app_factory(
            "t4pw", allow_real_collection=True, collector_provider="playwright"
        )
        c = TestClient(app)
        sid = _create_session(
            c, app, platform="bilibili", room_id="https://live.bilibili.com/111"
        )
        html = c.get(f"/data?session_id={sid}").text
        assert "真实采集器（Playwright）" in html
        assert "开始采集" in html
        assert "开始演示采集" not in html
        assert "当前为本地演示采集器" not in html
        assert re.search(
            r'id="collector-room-url"[^>]*value="https://live\.bilibili\.com/111"', html
        )
        frag = c.get(f"/sessions/{sid}/collector").text
        assert "真实采集器（Playwright）" in frag
        assert "开始采集" in frag
        assert "开始演示采集" not in frag

    def test_gate_on_custom_platform_no_start_upload_guidance(self, app_factory):
        app = app_factory("t4custom", allow_real_collection=True, collector_provider="fake")
        c = TestClient(app)
        sid = _create_session(c, app, platform="custom", room_id="room_custom")
        html = c.get(f"/data?session_id={sid}").text
        assert "当前场次平台为「自定义」" in html
        assert "真实采集暂不支持该平台" in html
        assert "上传评论文件" in html
        assert "开始演示采集" not in html and "开始采集" not in html
        assert "保存地址" in html
        assert re.search(r'id="collector-room-url"[^>]*value="room_custom"', html)
        frag = c.get(f"/sessions/{sid}/collector").text
        assert "真实采集暂不支持该平台" in frag
        assert "开始演示采集" not in frag and "开始采集" not in frag
        assert "保存地址" in frag

    def test_unknown_session_fragment_degrades_without_500_or_token(self, app_factory):
        app = app_factory("t4unknown", allow_real_collection=True, collector_provider="fake")
        c = TestClient(app)
        frag = c.get("/sessions/ses_unknown_xyz/collector")
        assert frag.status_code == 200
        assert app.state.boot_token not in frag.text
        assert "场次不存在" in frag.text or "当前场次平台" in frag.text
        assert "开始采集" not in frag.text and "开始演示采集" not in frag.text
        assert 'id="collector-room-url"' not in frag.text

    def test_zero_data_guide_shown_then_hidden_after_upload(self, app_factory):
        app = app_factory("t4zero", allow_real_collection=True, collector_provider="fake")
        c = TestClient(app)
        sid = _create_session(c, app, platform="bilibili")
        empty_html = c.get(f"/data?session_id={sid}").text
        assert "当前场次还没有数据" in empty_html
        assert "场次只是数据容器" in empty_html
        assert "上传评论文件" in empty_html and "真实采集" in empty_html
        _upload_one_comment(app, c, sid)
        after_html = c.get(f"/data?session_id={sid}").text
        assert "当前场次还没有数据" not in after_html

    def test_active_collector_shows_address_mode_and_no_start_form(self, app_factory):
        app = app_factory("t4active", allow_real_collection=True, collector_provider="fake")
        c = TestClient(app)
        sid = _create_session(c, app, platform="bilibili", room_id="https://live.bilibili.com/123")
        app.state.collection_app._active = {
            "col_test_p2": SimpleNamespace(
                session_id=sid,
                total_comments=3,
                total_gaps=1,
                collector_status="running",
                room_id="https://live.bilibili.com/123",
                mode="fake",
            )
        }
        html = c.get(f"/data?session_id={sid}").text
        assert "目标地址：https://live.bilibili.com/123" in html
        assert "模式：演示采集器（Fake）" in html
        assert "停止采集" in html
        assert 'id="collector-room-url"' not in html
        assert "开始演示采集" not in html and "开始采集" not in html
        frag = c.get(f"/sessions/{sid}/collector").text
        assert "目标地址：https://live.bilibili.com/123" in frag
        assert "模式：演示采集器（Fake）" in frag
        assert "停止采集" in frag
        assert 'id="collector-room-url"' not in frag
        assert 'data-collector-id="col_test_p2"' in frag
        assert 'onclick="stopCollection(event)"' in frag
        assert app.state.boot_token not in frag

    def test_active_collector_legacy_state_without_room_or_mode_fields(self, app_factory):
        app = app_factory("t4activelegacy", allow_real_collection=False)
        c = TestClient(app)
        sid = _create_session(c, app, platform="bilibili")
        app.state.collection_app._active = {
            "col_legacy": SimpleNamespace(
                session_id=sid,
                total_comments=1,
                total_gaps=0,
                collector_status="running",
            )
        }
        frag = c.get(f"/sessions/{sid}/collector")
        assert frag.status_code == 200
        assert "停止采集" in frag.text
        assert "running" in frag.text
        assert "演示采集器（Fake）" in frag.text

    def test_collector_form_js_contract(self, app_factory):
        app = app_factory("t4js", allow_real_collection=True, collector_provider="fake")
        c = TestClient(app)
        sid = _create_session(c, app, platform="bilibili")
        html = c.get(f"/data?session_id={sid}").text
        assert "function saveCollectorRoom" in html
        assert "function startCollection" in html
        assert "PATCH" in html
        assert "/api/v1/sessions/" in html
        assert "/api/v1/collections/" in html
        assert "URLSearchParams" in html
        assert "X-Session-Token" in html
        assert "collector-error" in html
        assert "保存失败：网络异常" in html
        assert "启动采集失败：网络异常" in html
        assert "window.location.reload()" in html

    def test_gate_on_invalid_global_shows_not_compliant(self, app_factory):
        app = app_factory(
            "t4badglobal",
            allow_real_collection=True,
            collector_provider="fake",
            collector_room_url="https://other.example.com/x",
        )
        c = TestClient(app)
        sid = _create_session(c, app, platform="bilibili")
        html = c.get(f"/data?session_id={sid}").text
        assert "已配置但格式不合规" in html
        assert "来源：全局配置" in html


# ======================================================================== DEV-43 T4: 合规关闭态收敛 / PATCH 空串语义

class TestGateOffGlobalRoomHidden:
    """R-43-05（D-43-3 方案 A）：合规关闭态不展示全局地址与“全局配置”来源。"""

    GLOBAL_URL = "https://live.bilibili.com/999"

    def _assert_hidden(self, text: str):
        assert self.GLOBAL_URL not in text
        assert "全局配置" not in text
        assert "LIVEINSIGHT_COLLECTOR_ROOM_URL" not in text

    def test_gate_off_with_saved_valid_shows_only_session_source(self, app_factory):
        app = app_factory(
            "dev43gateoffsaved", allow_real_collection=False,
            collector_provider="fake", collector_room_url=self.GLOBAL_URL,
        )
        c = TestClient(app)
        sid = _create_session(
            c, app, platform="bilibili", room_id="https://live.bilibili.com/22637261"
        )
        html = c.get(f"/data?session_id={sid}").text
        frag = c.get(f"/sessions/{sid}/collector").text
        for text in (html, frag):
            self._assert_hidden(text)
            assert "https://live.bilibili.com/22637261" in text
            assert "来源：当前场次" in text
            assert "真实采集功能未启用" in text
            assert 'id="collector-room-url"' not in text

    def test_gate_off_without_saved_address_shows_unset(self, app_factory):
        app = app_factory(
            "dev43gateoffunset", allow_real_collection=False,
            collector_provider="fake", collector_room_url=self.GLOBAL_URL,
        )
        c = TestClient(app)
        sid = _create_session(c, app, platform="bilibili")
        html = c.get(f"/data?session_id={sid}").text
        frag = c.get(f"/sessions/{sid}/collector").text
        for text in (html, frag):
            self._assert_hidden(text)
            assert "来源：未设置" in text
            assert "未设置" in text

    def test_gate_off_invalid_saved_and_custom_platform(self, app_factory):
        app = app_factory(
            "dev43gateoffinvalid", allow_real_collection=False,
            collector_provider="fake", collector_room_url=self.GLOBAL_URL,
        )
        c = TestClient(app)
        sid_bad = _create_session(
            c, app, platform="bilibili", room_id="https://other.example.com/x"
        )
        html = c.get(f"/data?session_id={sid_bad}").text
        self._assert_hidden(html)
        assert "已配置但格式不合规" in html
        assert "来源：当前场次" in html

        sid_custom = _create_session(c, app, platform="custom", room_id="custom-room-1")
        html2 = c.get(f"/data?session_id={sid_custom}").text
        self._assert_hidden(html2)
        assert "custom-room-1" in html2
        assert "来源：当前场次" in html2

    def test_gate_off_unknown_session_fragment_still_200(self, app_factory):
        app = app_factory(
            "dev43gateoffunknown", allow_real_collection=False,
            collector_provider="fake", collector_room_url=self.GLOBAL_URL,
        )
        c = TestClient(app)
        r = c.get("/sessions/ses_missing_43/collector")
        assert r.status_code == 200
        assert "场次不存在或已被删除" in r.text
        self._assert_hidden(r.text)


class TestPatchRoomIdEmptyClears:
    """R-43-06（D-43-4 方案 A）：PATCH room_id="" 视为清空为 NULL，响应 null。"""

    def test_empty_string_clears_to_null_in_db_and_response(self, app_factory):
        app = app_factory("dev43patchempty")
        c = TestClient(app)
        sid = _create_session(
            c, app, platform="bilibili", room_id="https://live.bilibili.com/111"
        )
        r = c.patch(
            f"/api/v1/sessions/{sid}",
            json={"room_id": ""},
            headers=_headers(app),
        )
        assert r.status_code == 200, r.text[:300]
        assert r.json()["room_id"] is None
        assert _session(app, sid).room_id is None
        # 直接查库确认 NULL（而非空串）
        import sqlalchemy as sa
        from liveinsight.adapters.db import models as dbm

        with app.state.engine.connect() as conn:
            val = conn.execute(
                sa.select(dbm.sessions.c.room_id).where(dbm.sessions.c.session_id == sid)
            ).scalar_one()
            assert val is None
            is_null = conn.execute(
                sa.text("select room_id is null from sessions where session_id = :sid"),
                {"sid": sid},
            ).scalar_one()
            assert is_null == 1
        # 下游：采集卡（合规关闭态）显示未设置
        html = c.get(f"/data?session_id={sid}").text
        assert "来源：未设置" in html
        assert "https://live.bilibili.com/111" not in html

    def test_null_and_missing_keep_original_value(self, app_factory):
        app = app_factory("dev43patchnull")
        c = TestClient(app)
        sid = _create_session(
            c, app, platform="bilibili", room_id="https://live.bilibili.com/111"
        )
        r1 = c.patch(
            f"/api/v1/sessions/{sid}", json={"room_id": None}, headers=_headers(app)
        )
        assert r1.status_code == 200 and r1.json()["room_id"] == "https://live.bilibili.com/111"
        r2 = c.patch(
            f"/api/v1/sessions/{sid}", json={"name": "仅改名"}, headers=_headers(app)
        )
        assert r2.status_code == 200 and r2.json()["room_id"] == "https://live.bilibili.com/111"
        # 空 patch 仍直接返回原值
        r3 = c.patch(f"/api/v1/sessions/{sid}", json={}, headers=_headers(app))
        assert r3.status_code == 200 and r3.json()["room_id"] == "https://live.bilibili.com/111"

    def test_whitespace_still_400_and_invalid_still_400(self, app_factory):
        app = app_factory("dev43patchws")
        c = TestClient(app)
        sid = _create_session(
            c, app, platform="bilibili", room_id="https://live.bilibili.com/111"
        )
        for bad in ("   ", "https://evil.example.com/1"):
            r = c.patch(
                f"/api/v1/sessions/{sid}", json={"room_id": bad}, headers=_headers(app)
            )
            assert r.status_code == 400, bad
            assert r.json()["code"] == "COLLECTOR_ROOM_URL_INVALID"
            assert _session(app, sid).room_id == "https://live.bilibili.com/111"

    def test_cleared_room_not_grouped_with_old_room_in_compare(self, app_factory):
        app = app_factory("dev43patchcompare")
        c = TestClient(app)
        sid1 = _create_session(
            c, app, name="同房一", platform="bilibili", room_id="https://live.bilibili.com/333"
        )
        sid2 = _create_session(
            c, app, name="同房二", platform="bilibili", room_id="https://live.bilibili.com/333"
        )
        from liveinsight.adapters.db import models as dbm

        now = time.time()
        with app.state.engine.begin() as conn:
            for i, sid in enumerate((sid1, sid2)):
                conn.execute(dbm.runs.insert().values(
                    run_id=f"run_dev43cmp_{i}", session_id=sid, run_type="theme_analysis",
                    status="succeeded", started_at=now, finished_at=now + 1,
                    prompt_id="theme", prompt_version="v1", model_id="fake",
                ))
        r = c.patch(
            f"/api/v1/sessions/{sid1}", json={"room_id": ""}, headers=_headers(app)
        )
        assert r.status_code == 200 and r.json()["room_id"] is None
        html = c.get("/compare").text
        assert "https://live.bilibili.com/333" not in html, "清空后不再与原房间归为同组"

    def test_start_after_clear_treats_session_as_no_address(self, app_factory):
        app = app_factory(
            "dev43patchstart", allow_real_collection=True, collector_provider="playwright"
        )
        _inject_fake_for_playwright(app, "bilibili")
        c = TestClient(app)
        sid = _create_session(
            c, app, platform="bilibili", room_id="https://live.bilibili.com/111"
        )
        r = c.patch(
            f"/api/v1/sessions/{sid}", json={"room_id": ""}, headers=_headers(app)
        )
        assert r.status_code == 200 and r.json()["room_id"] is None
        started = c.post(f"/api/v1/collections/{sid}/start", headers=_headers(app))
        assert started.status_code == 400, started.text[:300]
        assert started.json()["code"] == "ROOM_URL_REQUIRED"
        s = _session(app, sid)
        assert s.room_id is None and s.started_at is None
        assert _batches(app, sid) == []
