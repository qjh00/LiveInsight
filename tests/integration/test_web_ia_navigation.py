"""DEV-37 R-37-01/08/09：主导航三项统一、旧路由兼容与页面模块归属（集成测试，先红后绿）。

覆盖 specs/dev-37-data-source-session-ia-round.md §7.1、§7.7、§8.1：
  - IT-37-NAV-01/02：四个页面顶栏均为固定三项且顺序一致、高亮唯一且正确
  - IT-37-NAV-03：/sessions/{sid} 302 到 /?session_id=；旧 run 书签 302 到 /analysis；不存在 404 HTML
  - IT-37-NAV-04：视频导入页引用新路由
  - IT-37-NAV-05/06：数据页与分析页模块归属
"""
from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from httpx import Headers

from tests.conftest import make_settings

EXPECTED_NAV = ["场次与数据", "分析工作台", "多场对比"]


@pytest.fixture
def app_client(tmp_path):
    from liveinsight.app import create_app

    app = create_app(make_settings(tmp_path))
    client = TestClient(app, raise_server_exceptions=False)
    return app, client


def _headers(app) -> Headers:
    return Headers({"x-session-token": app.state.boot_token})


def _create_session(c, app, name="导航测试场", room_id="room_nav"):
    r = c.post(
        "/api/v1/sessions",
        json={"name": name, "platform": "douyin", "room_id": room_id},
        headers=_headers(app),
    )
    assert r.status_code == 201, r.text[:300]
    return r.json()["session_id"]


def _nav_items(html: str) -> list[dict]:
    m = re.search(r'<nav class="nav-tabs"[^>]*>(.*?)</nav>', html, re.S)
    assert m is not None, "页面缺少主导航 nav-tabs"
    items = []
    for attrs, text in re.findall(r"<a\b([^>]*)>([^<]+)</a>", m.group(1)):
        href = re.search(r'href="([^"]*)"', attrs)
        items.append({
            "href": href.group(1) if href else None,
            "text": text.strip(),
            "active": "active" in attrs,
        })
    return items


class TestNavUnified:
    def test_四页主导航均为固定三项且顺序一致(self, app_client):
        app, c = app_client
        sid = _create_session(c, app)
        pages = {
            "home": (f"/?session_id={sid}", {}),
            "analysis": (f"/analysis?session_id={sid}", {}),
            "compare": ("/compare", {}),
            "video_import": (f"/s/{sid}/video-import", _headers(app)),
        }
        for name, (url, hdrs) in pages.items():
            r = c.get(url, headers=hdrs)
            assert r.status_code == 200, f"{name} 应 200，实际 {r.status_code}：{r.text[:200]}"
            items = _nav_items(r.text)
            assert [i["text"] for i in items] == EXPECTED_NAV, f"{name} 导航项不符合：{items}"

    def test_各页高亮项正确且唯一(self, app_client):
        app, c = app_client
        sid = _create_session(c, app)
        expected_active = {
            f"/?session_id={sid}": "场次与数据",
            f"/analysis?session_id={sid}": "分析工作台",
            "/compare": "多场对比",
        }
        for url, active_text in expected_active.items():
            r = c.get(url)
            assert r.status_code == 200, url
            actives = [i for i in _nav_items(r.text) if i["active"]]
            assert len(actives) == 1, f"{url} 应只有一个 active，实际 {actives}"
            assert actives[0]["text"] == active_text

    def test_对比页分析工作台链接不指向sessions0(self, app_client):
        app, c = app_client
        _create_session(c, app)
        r = c.get("/compare")
        items = {i["text"]: i for i in _nav_items(r.text)}
        assert items["分析工作台"]["href"] == "/analysis"
        assert items["场次与数据"]["href"] == "/"
        assert items["多场对比"]["href"] == "/compare"

    def test_分析页与首页顶栏携带当前场次(self, app_client):
        app, c = app_client
        sid = _create_session(c, app)
        home_items = {i["text"]: i for i in _nav_items(c.get(f"/?session_id={sid}").text)}
        assert home_items["场次与数据"]["href"] == f"/?session_id={sid}"
        assert home_items["分析工作台"]["href"] == f"/analysis?session_id={sid}"
        analysis_items = {i["text"]: i for i in _nav_items(c.get(f"/analysis?session_id={sid}").text)}
        assert analysis_items["场次与数据"]["href"] == f"/?session_id={sid}"
        assert analysis_items["分析工作台"]["href"] == f"/analysis?session_id={sid}"


class TestLegacyRoutes:
    def test_sessions旧路由302到数据首页(self, app_client):
        app, c = app_client
        sid = _create_session(c, app)
        r = c.get(f"/sessions/{sid}", follow_redirects=False)
        assert r.status_code == 302
        assert r.headers["location"] == f"/?session_id={sid}"

    def test_sessions旧路由不存在返回404html(self, app_client):
        _, c = app_client
        r = c.get("/sessions/ses_not_exist", follow_redirects=False)
        assert r.status_code == 404
        assert "场次不存在" in r.text

    def test_旧run书签302到分析工作台(self, app_client):
        app, c = app_client
        sid = _create_session(c, app)
        r = c.get(f"/?session_id={sid}&run_id=run_legacy", follow_redirects=False)
        assert r.status_code == 302
        loc = r.headers["location"]
        assert loc.startswith("/analysis?")
        assert f"session_id={sid}" in loc and "run_id=run_legacy" in loc

    def test_首页与旧路由模块归属(self, app_client):
        app, c = app_client
        sid = _create_session(c, app)
        # DEV-41 R-41-04：数据与评论模块统一归属 /data
        home = c.get(f"/data?session_id={sid}").text
        assert f'hx-get="/sessions/{sid}/collector"' in home
        assert f'hx-get="/collections/overview-panel?session_id={sid}"' in home
        assert "实时雷达" in home
        # 已迁走模块不得出现在数据页
        for marker in (
            'id="qa-panel"', 'id="action-items-panel"', 'id="share-panel"',
            'id="themes-area"', 'id="kw-panel"',
        ):
            assert marker not in home, f"数据页不应出现 {marker}"
        assert "生成主题分析" not in home
        # 场次管理页（/）不承接数据与评论模块
        manage = c.get(f"/?session_id={sid}").text
        for marker in (
            'id="upload-form"', 'id="collector-panel"', 'id="radar-panel"',
            'id="collection-overview"', 'id="recent-comments"', 'id="session-list"',
        ):
            if marker == 'id="session-list"':
                assert marker in manage
            else:
                assert marker not in manage, f"场次管理页不应出现 {marker}"

        analysis = c.get(f"/analysis?session_id={sid}").text
        for marker in ('id="qa-panel"', 'id="action-items-panel"', 'id="share-panel"', 'id="kw-panel"'):
            assert marker in analysis, f"分析页应包含 {marker}"
        assert "热词 TOP" in analysis and "情绪洞察" in analysis
        assert "生成主题分析" in analysis

    def test_htmx容器使用innerHTML保持轮询与按钮目标(self, app_client, tmp_path):
        """QA 回归：outerHTML 替换会丢掉容器 id，导致轮询中断、分享按钮 targetError。"""
        from liveinsight.app import create_app

        app, c = app_client
        sid = _create_session(c, app)
        home = c.get(f"/data?session_id={sid}").text
        for target in ("#collection-overview", "#collector-panel"):
            assert f'hx-target="{target}"' in home
        assert 'hx-swap="outerHTML"' not in home
        manage = c.get(f"/?session_id={sid}").text
        assert 'hx-swap="outerHTML"' not in manage
        # 合规开关开启时，实时雷达容器也必须使用 innerHTML 保持 id 与轮询
        gate_dir = tmp_path / "gate_on"
        gate_dir.mkdir(exist_ok=True)
        app_on = create_app(make_settings(gate_dir, allow_real_collection=True))
        sid_on = _create_session(TestClient(app_on, raise_server_exceptions=False), app_on)
        home_on = TestClient(app_on, raise_server_exceptions=False).get(f"/data?session_id={sid_on}").text
        assert 'hx-target="#radar-panel"' in home_on
        assert 'hx-swap="outerHTML"' not in home_on
        analysis_html = c.get(f"/analysis?session_id={sid}").text
        assert 'hx-target="#share-panel"' in analysis_html
        share_host = analysis_html.split('id="share-panel"', 1)[1].split(">", 1)[0]
        assert 'hx-swap="innerHTML"' in share_host and 'hx-swap="outerHTML"' not in share_host
        # 片段内自指向按钮不得使用 outerHTML（会移除目标容器）
        tok = _headers(app)
        for url, token_hdr in (
            (f"/sessions/{sid}/share-panel", True),
            (f"/sessions/{sid}/collector", False),
            (f"/sessions/{sid}/radar", False),
            (f"/collections/overview-panel?session_id={sid}", False),
        ):
            frag = c.get(url, headers=tok if token_hdr else None)
            assert frag.status_code == 200, url
            assert 'hx-swap="outerHTML"' not in frag.text, f"{url} 片段不应自指向 outerHTML"

    def test_视频导入页引用新路由(self, app_client):
        app, c = app_client
        sid = _create_session(c, app)
        r = c.get(f"/s/{sid}/video-import", headers=_headers(app))
        assert r.status_code == 200
        assert f'href="/?session_id={sid}"' in r.text
        assert "/analysis?session_id=" in r.text
        assert "返回场次与数据" in r.text
