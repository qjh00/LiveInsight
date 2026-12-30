"""DEV-41 R-41-01/04/05/07：页面拆分、二级页签、定高滚动、来源标签、最近评论片段与逐行重命名。

覆盖 specs/dev-41-session-data-ux-and-evidence-round.md §8.1：
IT-41-SPLIT-01~06 / IT-41-HEIGHT-01~02 / IT-41-SRC-01~05 / IT-41-RENAME-01~04。
"""
from __future__ import annotations

import csv as csv_module
import io
import re
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from httpx import Headers

from tests.conftest import make_settings

TEMPLATE_DIR = Path(__file__).resolve().parent.parent.parent / "src" / "liveinsight" / "web" / "templates"


@pytest.fixture
def app_client(tmp_path):
    from liveinsight.app import create_app

    app = create_app(make_settings(tmp_path))
    client = TestClient(app, raise_server_exceptions=False)
    return app, client


def _headers(token: str) -> Headers:
    return Headers({"x-session-token": token})


def _token(app) -> str:
    return app.state.boot_token


def _create_session(c, app, name="测试场", platform="douyin", room_id=None, alias=None):
    payload: dict = {"name": name, "platform": platform}
    if room_id:
        payload["room_id"] = room_id
    if alias:
        payload["alias"] = alias
    r = c.post("/api/v1/sessions", json=payload, headers=_headers(_token(app)))
    assert r.status_code == 201, r.text[:300]
    return r.json()["session_id"]


def _make_csv(rows: list[list[str]]) -> bytes:
    header = ["room_id", "content", "recv_at", "msg_id", "user_id", "nickname"]
    buf = io.StringIO()
    w = csv_module.writer(buf, lineterminator="\n")
    w.writerow(header)
    for row in rows:
        w.writerow(row)
    return buf.getvalue().encode("utf-8")


def _upload(c, token, sid, csv_bytes, filename="test.csv"):
    return c.post(
        f"/api/v1/sessions/{sid}/imports",
        headers=_headers(token),
        files={"file": (filename, csv_bytes, "text/csv")},
    )


def _fake_active_collector(app, sid: str, total_comments: int = 7):
    col_svc = app.state.collection_app
    col_svc._active = {
        "col_test_001": SimpleNamespace(
            session_id=sid,
            total_comments=total_comments,
            total_gaps=0,
            collector_status="running",
        )
    }


def _tabs_block(html: str) -> str:
    m = re.search(r'<nav class="sub-tabs"[^>]*>(.*?)</nav>', html, re.S)
    assert m is not None, "页面缺少二级页签 sub-tabs"
    return m.group(1)


class TestPageSplit:
    def test_IT_41_SPLIT_01_首页仅场次管理(self, app_client):
        app, c = app_client
        sid = _create_session(c, app)
        r = c.get(f"/?session_id={sid}")
        assert r.status_code == 200
        html = r.text
        # 二级页签两项，场次管理 active
        tabs = _tabs_block(html)
        assert "场次管理" in tabs and "数据与评论" in tabs
        assert re.search(r'class="nav-tab active"[^>]*>场次管理', tabs)
        assert "/data?session_id=" in tabs
        # 场次管理主体
        assert 'id="session-list"' in html
        assert 'id="session-create-form"' in html
        assert 'id="session-filter"' in html
        # 数据与评论模块不得出现在 /
        for marker in (
            'id="upload-form"', 'id="collector-panel"', 'id="radar-panel"',
            'id="collection-overview"', 'id="recent-comments"', "导入与采集批次历史",
            "评论概览", "采集中概览",
        ):
            assert marker not in html, f"/ 场次管理不应包含 {marker}"

    def test_IT_41_SPLIT_02_数据与评论页只放数据模块(self, app_client):
        app, c = app_client
        sid = _create_session(c, app)
        html = c.get(f"/data?session_id={sid}").text
        tabs = _tabs_block(html)
        assert re.search(r'class="nav-tab active"[^>]*>数据与评论', tabs)
        for marker in (
            'id="upload-form"', 'id="collector-panel"', 'id="radar-panel"',
            'id="collection-overview"', 'id="recent-comments"', "评论概览",
            "导入与采集批次历史", "实时雷达", "真实采集",
        ):
            assert marker in html, f"/data 应包含 {marker}"
        for marker in ('id="session-list"', 'id="session-create-form"', 'id="session-filter"', "rename-form"):
            assert marker not in html, f"/data 不应包含 {marker}"

    def test_IT_41_SPLIT_03_页签与管理数据链接保留当前场次(self, app_client):
        app, c = app_client
        sid = _create_session(c, app)
        manage = c.get(f"/?session_id={sid}").text
        tabs = _tabs_block(manage)
        assert f'href="/?session_id={sid}"' in tabs
        assert f'href="/data?session_id={sid}"' in tabs
        assert f'href="/data?session_id={sid}"' in manage, "管理数据应指向 /data?session_id="
        data_html = c.get(f"/data?session_id={sid}").text
        data_tabs = _tabs_block(data_html)
        assert f'href="/?session_id={sid}"' in data_tabs
        assert f'href="/data?session_id={sid}"' in data_tabs

    def test_IT_41_SPLIT_04_上传跳转数据页与旧链接302(self, app_client):
        app, c = app_client
        sid = _create_session(c, app)
        csv_bytes = _make_csv([["room888", "旧链接评论", "1733300000", "m1", "u1", "小明"]])
        up = _upload(c, _token(app), sid, csv_bytes)
        assert up.status_code == 201
        batch_id = up.json()["batch_id"]
        data_html = c.get(f"/data?session_id={sid}").text
        assert "'/data?session_id='" in data_html or "/data?session_id=" in data_html
        # 旧上传链接 302 到 /data
        legacy = c.get(f"/?session_id={sid}&uploaded={batch_id}", follow_redirects=False)
        assert legacy.status_code == 302
        assert legacy.headers["location"] == f"/data?session_id={sid}&uploaded={batch_id}"
        followed = c.get(f"/?session_id={sid}&uploaded={batch_id}")
        assert followed.status_code == 200
        assert followed.url.path == "/data"
        assert "导入完成" in followed.text
        # run_id 302 优先于 uploaded
        r = c.get(f"/?session_id={sid}&run_id=run_x&uploaded={batch_id}", follow_redirects=False)
        assert r.status_code == 302 and r.headers["location"].startswith("/analysis?")

    def test_IT_41_SPLIT_05_数据页404空库与未知批次(self, app_client):
        app, c = app_client
        # 空库 /data：200 空态 + 去场次管理链接，无上传表单
        empty = c.get("/data")
        assert empty.status_code == 200
        assert "还没有场次" in empty.text
        assert 'href="/"' in empty.text
        assert 'id="upload-form"' not in empty.text
        # 未知场次 404 HTML
        nf = c.get("/data?session_id=nope")
        assert nf.status_code == 404
        assert "场次不存在" in nf.text
        # 未知 uploaded 不显示横幅
        sid = _create_session(c, app)
        r = c.get(f"/data?session_id={sid}&uploaded=imp_not_exist")
        assert r.status_code == 200
        assert "导入完成" not in r.text and "导入失败" not in r.text

    def test_IT_41_SPLIT_06_新模板无safe过滤器(self):
        for name in (
            "sessions/manage.html",
            "sessions/data_home.html",
            "partials/_data_tabs.html",
            "sessions/_recent_comments.html",
        ):
            path = TEMPLATE_DIR / name
            assert path.exists(), f"缺少模板 {name}"
            assert "|safe" not in path.read_text(encoding="utf-8"), f"{name} 禁用 |safe"


class TestHeightScroll:
    def test_IT_41_HEIGHT_01_列表定高滚动且移除上下按钮(self, app_client):
        """DEV-45 取代原上下按钮验收：使用列表右侧原生滚动条，不再渲染上下按钮。"""
        app, c = app_client
        for i in range(4):
            _create_session(c, app, name=f"滚动场次{i}")
        html = c.get("/").text
        assert 'id="session-list"' in html
        assert re.search(r"max-height\s*:\s*420px", html), "列表容器需要约 420px 定高"
        assert re.search(r"overflow-y\s*:\s*auto", html), "列表容器需要原生纵向滚动"
        assert 'id="session-scroll-up"' not in html and 'id="session-scroll-down"' not in html
        assert 'aria-label="向上滚动场次列表"' not in html
        assert 'aria-label="向下滚动场次列表"' not in html
        assert html.count("data-session-row=") == 4, "列表数据不应被截断"

    def test_IT_41_HEIGHT_02_移除上下按钮相关脚本(self):
        """DEV-45：删除上下按钮及其溢出判断/滚动 JS，依赖原生滚动条。"""
        for name in ("sessions/manage.html",):
            src = (TEMPLATE_DIR / name).read_text(encoding="utf-8")
            assert "scroll-controls" not in src
            assert "scrollSessionList" not in src
            assert "updateScrollButtons" not in src
            assert re.search(r"max-height\s*:\s*420px", src)
            assert re.search(r"overflow-y\s*:\s*auto", src)


class TestSourceTagAndRecent:
    def test_IT_41_SRC_01_最近评论来源标签为灰色文本(self, app_client):
        app, c = app_client
        sid = _create_session(c, app)
        csv_bytes = _make_csv([["room888", "来源标签测试评论", "1733300000", "m1", "u1", "小明"]])
        assert _upload(c, _token(app), sid, csv_bytes).status_code == 201
        html = c.get(f"/data?session_id={sid}").text
        assert 'id="recent-comments-card"' in html
        block = html.split('id="recent-comments-card"', 1)[1]
        assert "source-tag" in block
        assert "来源：上传 CSV" in block
        assert "batch-source" not in block, "最近评论行内不得再用按钮样式徽标"

    def test_IT_41_SRC_02_采集面板去重不列实时评论(self, app_client):
        app, c = app_client
        sid = _create_session(c, app)
        csv_bytes = _make_csv([["room888", "重复评论内容XYZ", "1733300000", "m1", "u1", "小明"]])
        assert _upload(c, _token(app), sid, csv_bytes).status_code == 201
        _fake_active_collector(app, sid)
        frag = c.get(f"/sessions/{sid}/collector")
        assert frag.status_code == 200
        assert "停止采集" in frag.text
        assert "running" in frag.text
        assert "实时评论" not in frag.text
        assert "重复评论内容XYZ" not in frag.text

    def test_IT_41_SRC_03_最近评论片段返回倒序与容错(self, app_client):
        app, c = app_client
        sid = _create_session(c, app)
        rows = [
            [f"room888", f"评论内容{i:02d}", str(1733300000 + i * 10), f"m{i}", f"u{i}", f"用户{i}"]
            for i in range(17)
        ]
        assert _upload(c, _token(app), sid, _make_csv(rows)).status_code == 201
        frag = c.get(f"/sessions/{sid}/recent-comments")
        assert frag.status_code == 200
        assert frag.text.count('class="comment-row"') == 15, "最多返回 15 条"
        assert "评论内容16" in frag.text and "评论内容02" in frag.text
        assert "评论内容01" not in frag.text, "超出 15 条的更早评论不返回"
        assert frag.text.index("评论内容16") < frag.text.index("评论内容02"), "最新在前"
        assert "source-tag" in frag.text and "来源：上传 CSV" in frag.text
        assert "评论内容16" in frag.text and "用户" in frag.text
        assert _token(app) not in frag.text, "片段不得输出启动令牌"
        # 未知场次：200 空态、不 500、不泄露其他场次内容
        unknown = c.get("/sessions/ses_unknown_recent/recent-comments")
        assert unknown.status_code == 200
        assert "评论内容16" not in unknown.text
        assert _token(app) not in unknown.text
        assert "该场次还没有评论" in unknown.text

    def test_IT_41_SRC_04_仅采集时最近评论容器带轮询属性(self, app_client):
        app, c = app_client
        sid = _create_session(c, app)
        idle = c.get(f"/data?session_id={sid}").text
        assert f'hx-get="/sessions/{sid}/recent-comments"' not in idle, "非采集状态不产生轮询"
        _fake_active_collector(app, sid)
        active = c.get(f"/data?session_id={sid}").text
        tag = active.split('id="recent-comments"', 1)[1].split(">", 1)[0]
        assert f'hx-get="/sessions/{sid}/recent-comments"' in tag
        assert "every 2s" in tag and 'hx-target="#recent-comments"' in tag
        assert 'hx-swap="innerHTML"' in tag

    def test_IT_41_SRC_05_采集概览仅展示当前场次(self, app_client):
        """DEV-45 取代跨场次口径：概览只展示当前场次直播间，且不重复标题。"""
        app, c = app_client
        sid = _create_session(c, app)
        html = c.get(f"/data?session_id={sid}").text
        assert html.count("采集中概览") == 1
        assert "跨场次" not in html
        assert f'hx-get="/collections/overview-panel?session_id={sid}"' in html
        frag = c.get(f"/collections/overview-panel?session_id={sid}")
        assert frag.status_code == 200
        assert "采集中概览" in frag.text
        assert "跨场次" not in frag.text
        assert "该场次当前没有正在采集的直播间" in frag.text


class TestRowRename:
    def test_IT_41_RENAME_01_所有行都渲染独立重命名表单(self, app_client):
        app, c = app_client
        a = _create_session(c, app, name="场次甲")
        time.sleep(0.05)
        b = _create_session(c, app, name="场次乙")
        html = c.get(f"/?session_id={a}").text
        assert f'id="rename-form-{a}"' in html
        assert f'id="rename-form-{b}"' in html
        assert f'data-session-id="{a}"' in html
        assert f'data-session-id="{b}"' in html
        assert "PATCH" in html
        assert "/api/v1/sessions/" in html
        assert f'id="rename-error-{a}"' in html
        assert f'id="rename-error-{b}"' in html

    def test_IT_41_RENAME_02_重命名非当前行保持当前选中(self, app_client):
        app, c = app_client
        a = _create_session(c, app, name="当前场次A")
        time.sleep(0.05)
        b = _create_session(c, app, name="待改名场次B")
        r = c.patch(
            f"/api/v1/sessions/{b}",
            json={"name": "改名后的B"},
            headers=_headers(_token(app)),
        )
        assert r.status_code == 200
        html = c.get(f"/?session_id={a}").text
        assert "改名后的B" in html
        assert re.search(rf'<body[^>]*data-session-id="{a}"', html)
        assert not re.search(rf'<body[^>]*data-session-id="{b}"', html), "当前选中场次应保持 A"
        row_a = re.search(rf'<div class="session-row([^"]*)"[^>]*data-session-row="{a}"', html)
        assert row_a and "active" in row_a.group(1), "当前高亮行应为 A"
        row_b = re.search(rf'<div class="session-row([^"]*)"[^>]*data-session-row="{b}"', html)
        assert row_b and "active" not in row_b.group(1)

    def test_IT_41_RENAME_03_失败路径与页面提示文案(self, app_client):
        app, c = app_client
        sid = _create_session(c, app)
        tok = _token(app)
        assert c.patch(f"/api/v1/sessions/{sid}", json={"name": "   "}, headers=_headers(tok)).status_code == 400
        assert c.patch(f"/api/v1/sessions/{sid}", json={"name": "x" * 121}, headers=_headers(tok)).status_code in (400, 422)
        assert c.patch(f"/api/v1/sessions/{sid}", json={"name": "x"}).status_code == 403
        assert c.patch("/api/v1/sessions/ses_nope", json={"name": "x"}, headers=_headers(tok)).status_code == 404
        html = c.get(f"/?session_id={sid}").text
        for text in (
            "名称不能为空且不超过 120 字",
            "场次不存在，请刷新页面后重试",
            "重命名失败：网络异常，请稍后重试",
            "写操作令牌缺失或已失效",
        ):
            assert text in html, f"页面脚本缺少失败提示：{text}"

    def test_IT_41_RENAME_04_分析页移除重命名入口(self, app_client):
        app, c = app_client
        sid = _create_session(c, app)
        analysis = c.get(f"/analysis?session_id={sid}").text
        assert 'id="rename-form"' not in analysis
        assert 'id="rename-error"' not in analysis
        assert "renameCurrentSession" not in analysis
        assert "PATCH" not in analysis or "/api/v1/sessions/" not in analysis
        assert 'id="rename-form-' in c.get(f"/?session_id={sid}").text
