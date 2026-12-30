"""DEV-42 T3：场次概念说明、字段提示、created=1 回执与空数据引导（先红后绿）。

覆盖 A-42-01/02/03/04/06 与 EX-42-09/10。
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from tests.conftest import make_settings

TEMPLATE_DIR = Path(__file__).resolve().parent.parent.parent / "src" / "liveinsight" / "web" / "templates"


@pytest.fixture()
def app_client(tmp_path):
    from liveinsight.app import create_app

    app = create_app(make_settings(tmp_path))
    return app, TestClient(app, raise_server_exceptions=False)


def _headers(app) -> dict:
    return {"X-Session-Token": app.state.boot_token}


def _create_session(c: TestClient, app, **overrides) -> str:
    payload = {"name": "引导测试场", "platform": "douyin"}
    payload.update(overrides)
    r = c.post("/api/v1/sessions", json=payload, headers=_headers(app))
    assert r.status_code == 201, r.text[:300]
    return r.json()["session_id"]


def _count(app, table: str, session_id: str) -> int:
    with app.state.engine.connect() as conn:
        return conn.execute(
            sa.text(f"select count(*) from {table} where session_id = :sid"),
            {"sid": session_id},
        ).scalar_one()


class TestSessionExplanation:
    def test_home_contains_explanation_card_in_server_html(self, app_client):
        _, c = app_client
        html = c.get("/").text
        for text in (
            "场次是什么？",
            "数据容器",
            "不会自动采集",
            "不会自动生成数据",
            "数据与评论",
            "上传评论文件",
            "真实采集",
        ):
            assert text in html, f"/ 缺少说明文案：{text}"
        # 服务端直接渲染（不是仅 JS 注入）
        assert 'id="session-create-form"' in html

    def test_room_field_label_placeholder_and_dual_purpose_hint(self, app_client):
        _, c = app_client
        html = c.get("/").text
        assert "房间 ID / 直播间地址（选填）" in html
        assert "22637261" in html
        assert "https://live.bilibili.com/22637261" in html
        assert "多场对比" in html
        assert "真实采集的默认直播间地址" in html or "真实采集默认地址" in html
        assert 'name="room_id"' in html

    def test_home_does_not_reintroduce_data_modules(self, app_client):
        _, c = app_client
        html = c.get("/").text
        for marker in (
            'id="upload-form"',
            'id="collector-panel"',
            'id="radar-panel"',
            'id="collection-overview"',
            'id="recent-comments"',
        ):
            assert marker not in html


class TestCreatedBanner:
    def test_created_1_shows_banner_and_links(self, app_client):
        app, c = app_client
        sid = _create_session(c, app)
        html = c.get(f"/?session_id={sid}&created=1").text
        assert "新场次已创建" in html
        assert "这是一个空场次" in html
        assert "上传评论文件或开启真实采集" in html
        assert f'href="/data?session_id={sid}"' in html
        assert "去数据与评论" in html
        assert f'href="/?session_id={sid}"' in html
        assert "知道了" in html
        # 仍选中新建场次
        assert re.search(rf'<body[^>]*data-session-id="{sid}"', html)
        # 创建场次无副作用
        assert _count(app, "comments", sid) == 0
        assert _count(app, "import_batches", sid) == 0
        assert _count(app, "runs", sid) == 0

    @pytest.mark.parametrize("query", ["", "&created=0", "&created=true", "&created=2"])
    def test_without_created_1_no_banner(self, app_client, query):
        app, c = app_client
        sid = _create_session(c, app)
        url = f"/?session_id={sid}{query}"
        html = c.get(url).text
        assert "新场次已创建" not in html

    def test_created_1_with_unknown_session_returns_404(self, app_client):
        _, c = app_client
        r = c.get("/?session_id=ses_not_exist&created=1")
        assert r.status_code == 404
        assert "新场次已创建" not in r.text

    def test_empty_db_created_1_no_banner(self, app_client):
        _, c = app_client
        r = c.get("/?created=1")
        assert r.status_code == 200
        assert "新场次已创建" not in r.text
        assert "还没有场次" in r.text

    def test_create_js_redirects_with_created_flag(self, app_client):
        _, c = app_client
        html = c.get("/").text
        assert "created=1" in html
        assert re.search(r"/\?session_id='\s*\+\s*encodeURIComponent\(data\.session_id\)", html)
        assert "&created=1" in html


class TestEmptyStatesAndTemplates:
    def test_empty_db_pages_keep_existing_empty_states(self, app_client):
        _, c = app_client
        home = c.get("/")
        assert home.status_code == 200
        assert "还没有场次" in home.text
        assert 'id="session-create-form"' in home.text
        data = c.get("/data")
        assert data.status_code == 200
        assert "还没有场次" in data.text
        assert 'href="/"' in data.text

    def test_new_templates_no_safe_filter(self):
        for name in (
            "sessions/manage.html",
            "sessions/data_home.html",
            "sessions/_collector_panel.html",
            "sessions/_session_collector_overview.html",
        ):
            path = TEMPLATE_DIR / name
            assert path.exists(), f"缺少模板 {name}"
            assert "|safe" not in path.read_text(encoding="utf-8"), f"{name} 禁用 |safe"
