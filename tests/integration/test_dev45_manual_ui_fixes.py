"""DEV-45：实点测试反馈 UI/行为修复（R-45-01～06）。

覆盖 IT-45-UI-01～08：筛选控件统一、列表两行格式、新建表单置顶/别名文案、
数据页顺序、当前场次采集概览去重、最近评论定高滚动、移除上下按钮。
"""
from __future__ import annotations

import re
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


def _headers(app) -> Headers:
    return Headers({"x-session-token": app.state.boot_token})


def _create_session(
    c: TestClient,
    app,
    *,
    name="测试场",
    platform="douyin",
    room_id=None,
    alias=None,
) -> str:
    payload: dict = {"name": name, "platform": platform}
    if room_id:
        payload["room_id"] = room_id
    if alias:
        payload["alias"] = alias
    r = c.post("/api/v1/sessions", json=payload, headers=_headers(app))
    assert r.status_code == 201, r.text[:300]
    return r.json()["session_id"]


def _fake_active_collector(
    app,
    sid: str,
    *,
    collector_id: str,
    room_url: str,
    total_comments: int = 5,
    total_gaps: int = 1,
) -> None:
    col_svc = app.state.collection_app
    col_svc._active[collector_id] = SimpleNamespace(
        session_id=sid,
        collector_id=collector_id,
        total_comments=total_comments,
        total_gaps=total_gaps,
        collector_status="running",
        room_id=room_url,
        mode="fake",
    )


def _row_segment(html: str, sid: str) -> str:
    marker = f'data-session-row="{sid}"'
    assert marker in html
    start = html.index(marker)
    end = html.find('data-session-row="', start + len(marker))
    return html[start:end if end != -1 else len(html)]


class TestManagePageUi:
    def test_IT_45_UI_01_筛选控件统一尺寸(self, app_client):
        _, c = app_client
        html = c.get("/").text
        # 四个控件全部使用统一 class
        assert len(re.findall(r'class="filter-control"', html)) == 4, "平台/起/止/数据类型四个控件需统一 class"
        for name in ("platform", "date_from", "date_to", "data_type"):
            assert re.search(rf'<(?:select|input)[^>]*name="{name}"[^>]*class="filter-control"', html) or re.search(
                rf'<(?:select|input)[^>]*class="filter-control"[^>]*name="{name}"', html
            ), f"{name} 缺少统一控件样式"
        # CSS 明确统一大小与高度
        assert re.search(r"\.filter-control\s*\{[^}]*width\s*:\s*\d+px", html, re.S)
        assert re.search(r"\.filter-control\s*\{[^}]*height\s*:\s*36px", html, re.S)
        assert re.search(r"\.filter-actions\s+\.btn\s*\{[^}]*height\s*:\s*36px", html, re.S), "筛选按钮需与控件同高"

    def test_IT_45_UI_02_场次行统一两行格式(self, app_client):
        app, c = app_client
        sid = _create_session(
            c,
            app,
            name="真实评论演示场 · 美妆护肤",
            alias="real-美妆护肤",
            platform="douyin",
            room_id="room_real_live",
        )
        html = c.get("/").text
        seg = _row_segment(html, sid)
        assert 'class="session-line session-line-primary"' in seg
        assert 'class="session-line session-line-secondary"' in seg
        primary = seg.split('class="session-line session-line-primary"', 1)[1].split(
            'class="session-line session-line-secondary"', 1
        )[0]
        secondary = seg.split('class="session-line session-line-secondary"', 1)[1]
        # 第一行：名称 + 别名 + 平台·房间·创建 + 场次编号
        for token in ("真实评论演示场 · 美妆护肤", "real-美妆护肤", "抖音", "房间 room_real_live", "创建 20", sid):
            assert token in primary, f"第一行缺少 {token}"
        # 第二行：评论/批次/更新 + 主来源
        for token in ("条评论", "个批次", "更新 20", "主来源："):
            assert token in secondary, f"第二行缺少 {token}"
        assert "主来源" not in primary, "主来源应固定在第二行"
        assert seg.index("session-line-primary") < seg.index("session-line-secondary")

    def test_IT_45_UI_03_缺别名与缺房间时仍保持两行(self, app_client):
        app, c = app_client
        sid = _create_session(c, app, name="无别名无房间场", platform="custom", room_id=None, alias=None)
        seg = _row_segment(c.get("/").text, sid)
        primary = seg.split('class="session-line session-line-primary"', 1)[1].split(
            'class="session-line session-line-secondary"', 1
        )[0]
        secondary = seg.split('class="session-line session-line-secondary"', 1)[1]
        assert "无别名无房间场" in primary and "自定义" in primary and sid in primary
        assert "· 房间 " not in primary and "创建 20" in primary
        assert "条评论" in secondary and "主来源：无数据" in secondary

    def test_IT_45_UI_04_新建场次置顶且别名字段改名(self, app_client):
        app, c = app_client
        _create_session(c, app, name="用于排序的场次")
        html = c.get("/").text
        assert "好记别名" not in html, "好记别名应改名为别名"
        assert "别名（选填）" in html
        assert 'name="alias"' in html
        idx_form = html.index('id="session-create-form"')
        idx_filter = html.index('id="session-filter"')
        idx_list = html.index('id="session-list"')
        assert idx_form < idx_filter < idx_list, "新建场次应在筛选条/场次列表上方"
        assert "场次列表" in html

    def test_IT_45_UI_05_移除场次列表上下按钮与相关滚动JS(self, app_client):
        app, c = app_client
        _create_session(c, app, name="列表滚动场")
        html = c.get("/").text
        assert re.search(r"\.session-list-scroll\s*\{[^}]*max-height\s*:\s*420px[^}]*overflow-y\s*:\s*auto", html, re.S)
        for gone in (
            'id="session-scroll-up"',
            'id="session-scroll-down"',
            'id="session-scroll-controls"',
            "scrollSessionList",
            "updateScrollButtons",
            "向上滚动场次列表",
            "向下滚动场次列表",
        ):
            assert gone not in html, f"应移除列表上下滚动控制：{gone}"
        assert ">向上<" not in html and ">向下<" not in html


class TestDataPageLayoutAndOverview:
    def test_IT_45_UI_06_数据页功能顺序与最新评论定高滚动(self, app_client):
        app, c = app_client
        sid = _create_session(c, app, name="顺序测试场")
        html = c.get(f"/data?session_id={sid}").text
        order = [
            'id="session-header"',
            'id="comment-overview-card"',
            'id="upload-card"',
            'id="collector-card"',
            'id="collection-overview-card"',
            'id="radar-card"',
            'id="batch-history-card"',
            'id="recent-comments-card"',
        ]
        positions = [html.index(marker) for marker in order]
        assert positions == sorted(positions), f"数据页顺序不符合要求：{list(zip(order, positions))}"
        # 最近评论固定高度 + 可滚动
        recent_tag = re.search(r'<div[^>]*id="recent-comments"[^>]*>', html)
        assert recent_tag is not None
        assert "recent-comments-scroll" in recent_tag.group(0)
        assert re.search(
            r"\.recent-comments-scroll\s*\{[^}]*height\s*:\s*\d+px[^}]*overflow-y\s*:\s*auto",
            html,
            re.S,
        ), "最近评论容器需固定高度并纵向滚动"

    def test_IT_45_UI_07_采集概览单行且仅展示当前场次(self, app_client):
        app, c = app_client
        sid_a = _create_session(c, app, name="当前直播A", platform="bilibili", room_id="https://live.bilibili.com/111")
        sid_b = _create_session(c, app, name="其他直播B", platform="bilibili", room_id="https://live.bilibili.com/222")
        _fake_active_collector(app, sid_a, collector_id="col_a_track", room_url="https://live.bilibili.com/111", total_comments=12, total_gaps=2)
        _fake_active_collector(app, sid_b, collector_id="col_b_track", room_url="https://live.bilibili.com/222", total_comments=99, total_gaps=9)

        html = c.get(f"/data?session_id={sid_a}").text
        assert html.count("采集中概览") == 1, "采集中概览只保留一行/一个标题，不得重复"
        assert "跨场次" not in html, "当前场次页面不得出现跨场次文案"
        assert f'hx-get="/collections/overview-panel?session_id={sid_a}"' in html
        assert "https://live.bilibili.com/111" in html
        assert "https://live.bilibili.com/222" not in html, "不得展示其他场次直播间"
        assert "其他直播B" not in html and "col_b_track" not in html
        assert "评论产出：12" in html or "评论产出 12" in html
        assert "空档：2" in html or "空档 2" in html

        frag = c.get(f"/collections/overview-panel?session_id={sid_a}")
        assert frag.status_code == 200
        assert frag.text.count("采集中概览") == 1
        assert "跨场次" not in frag.text
        assert "https://live.bilibili.com/111" in frag.text
        assert "https://live.bilibili.com/222" not in frag.text
        assert "评论产出：12" in frag.text or "评论产出 12" in frag.text

    def test_IT_45_UI_08_概览空闲与未知场次降级(self, app_client):
        app, c = app_client
        sid = _create_session(c, app, name="空闲场次")
        html = c.get(f"/data?session_id={sid}").text
        assert html.count("采集中概览") == 1
        assert "该场次当前没有正在采集的直播间" in html
        frag = c.get(f"/collections/overview-panel?session_id={sid}")
        assert frag.status_code == 200
        assert "该场次当前没有正在采集的直播间" in frag.text
        assert "跨场次" not in frag.text
        unknown = c.get("/collections/overview-panel?session_id=ses_not_exist")
        assert unknown.status_code == 200
        assert "场次不存在或已被删除" in unknown.text
        assert _headers(app).get("x-session-token") not in unknown.text
