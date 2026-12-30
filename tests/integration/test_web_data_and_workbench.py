"""DEV-37 R-37-02~07：场次与数据首页、分析工作台选择/重命名、问答折叠（集成测试，先红后绿）。

覆盖 specs/dev-37-data-source-session-ia-round.md §7.2~§7.6、§8.1：
  - IT-37-HOME-01~11：首页空态/列表/默认选中/新建/重命名/上传表单/结果横幅/失败横幅/未知批次/来源标签/采集雷达保留/404 与 403 边界
  - IT-37-WB-01~08：分析页默认最近场次、选择器、404/空态、重命名、迁入模块数据、提交跳转路径
  - IT-37-QA-01~05：三轮折叠、未终态不折叠、轮询片段展开、XSS 转义与模板禁 |safe、折叠保留轮次与关联 chip
"""
from __future__ import annotations

import csv as csv_module
import html as html_module
import io
import re
import time
from pathlib import Path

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


# ================================================================
# R-37-02/03/04：场次与数据首页
# ================================================================

class TestDataHome:
    def test_空库首页显示空态与新建表单(self, app_client):
        _, c = app_client
        r = c.get("/")
        assert r.status_code == 200
        assert "还没有场次" in r.text
        assert 'id="session-create-form"' in r.text
        for field in ('name="name"', 'name="platform"', 'name="room_id"', 'name="alias"'):
            assert field in r.text, f"新建表单缺少 {field}"
        assert "/api/v1/sessions" in r.text
        assert 'id="upload-form"' not in r.text, "无场次时不应渲染上传表单"

    def test_首页列表默认选中最近更新场次(self, app_client):
        app, c = app_client
        s1 = _create_session(c, app, name="较早场次")
        time.sleep(0.05)
        s2 = _create_session(c, app, name="最近场次")
        r = c.get("/")
        assert r.status_code == 200
        assert "较早场次" in r.text and "最近场次" in r.text
        assert f'data-session-id="{s2}"' in r.text, "默认应选中 updated_at 最新的场次"
        explicit = c.get(f"/?session_id={s1}").text
        assert f'data-session-id="{s1}"' in explicit, "显式指定场次应选中该场次"

    def test_首页新建场次表单闭环(self, app_client):
        app, c = app_client
        r = c.get("/")
        assert "/api/v1/sessions" in r.text and 'id="session-create-form"' in r.text
        created = c.post(
            "/api/v1/sessions",
            json={"name": "女装专场", "platform": "douyin", "room_id": "room_x", "alias": "女装"},
            headers=_headers(_token(app)),
        )
        assert created.status_code == 201
        sid = created.json()["session_id"]
        page = c.get(f"/?session_id={sid}")
        assert page.status_code == 200
        assert "女装专场" in page.text

    def test_首页重命名入口与PATCH闭环(self, app_client):
        app, c = app_client
        sid = _create_session(c, app, name="旧名称")
        page = c.get(f"/?session_id={sid}").text
        assert f'id="rename-form-{sid}"' in page
        assert f'data-session-id="{sid}"' in page
        assert f"/api/v1/sessions/{sid}" in page or "/api/v1/sessions/" in page
        assert "PATCH" in page
        r = c.patch(
            f"/api/v1/sessions/{sid}",
            json={"name": "女装 12-19 专场"},
            headers=_headers(_token(app)),
        )
        assert r.status_code == 200
        assert "女装 12-19 专场" in c.get(f"/?session_id={sid}").text
        # 校验 / 鉴权 / 不存在边界
        assert c.patch(
            f"/api/v1/sessions/{sid}", json={"name": "   "}, headers=_headers(_token(app))
        ).status_code == 400
        assert c.patch(f"/api/v1/sessions/{sid}", json={"name": "x"}).status_code == 403
        assert c.patch(
            "/api/v1/sessions/ses_nope", json={"name": "x"}, headers=_headers(_token(app))
        ).status_code == 404

    def test_上传表单存在且说明完整(self, app_client):
        app, c = app_client
        sid = _create_session(c, app)
        html = c.get(f"/data?session_id={sid}").text
        assert 'id="upload-form"' in html
        assert 'enctype="multipart/form-data"' in html
        assert 'accept=".csv,.xlsx,.json"' in html
        assert 'id="upload-result"' in html
        assert f"/api/v1/sessions/{sid}/imports" in html
        for word in ("10 MB", "50,000", "room_id", "content", "recv_at"):
            assert word in html, f"上传说明缺少 {word}"
        assert 'name="file"' in html

    def test_上传成功横幅与数据刷新(self, app_client):
        app, c = app_client
        sid = _create_session(c, app)
        csv_bytes = _make_csv([
            ["room888", "第一句评论", "1733300000", "m1", "u1", "小明"],
            ["room888", "第二句评论", "1733300002", "m2", "u2", "小红"],
        ])
        up = _upload(c, _token(app), sid, csv_bytes)
        assert up.status_code == 201
        batch_id = up.json()["batch_id"]
        assert up.json()["status"] == "done"

        page = c.get(f"/?session_id={sid}&uploaded={batch_id}")
        assert page.status_code == 200
        html = page.text
        assert "导入完成" in html
        assert "上传 CSV" in html and "test.csv" in html
        assert "第一句评论" in html and "第二句评论" in html
        assert re.search(r">\s*2\s*</strong>\s*条评论", html), "评论概览应显示 2 条评论"

    def test_上传失败批次横幅与历史原因(self, app_client):
        app, c = app_client
        sid = _create_session(c, app)
        bad = b"foo,bar\n1,2\n"
        up = _upload(c, _token(app), sid, bad, filename="bad.csv")
        assert up.status_code == 201
        body = up.json()
        assert body["status"] == "failed"
        html = c.get(f"/?session_id={sid}&uploaded={body['batch_id']}").text
        assert "导入失败" in html
        assert "失败" in html

    def test_未知uploaded参数被忽略(self, app_client):
        app, c = app_client
        sid = _create_session(c, app)
        r = c.get(f"/?session_id={sid}&uploaded=imp_not_exist")
        assert r.status_code == 200
        assert "导入完成" not in r.text and "导入失败" not in r.text

    def test_最近评论空状态与来源标签(self, app_client):
        app, c = app_client
        sid = _create_session(c, app)
        assert "该场次还没有评论" in c.get(f"/data?session_id={sid}").text
        csv_bytes = _make_csv([["room888", "带来源标签的评论", "1733300000", "m1", "u1", "小明"]])
        assert _upload(c, _token(app), sid, csv_bytes).status_code == 201
        html = c.get(f"/data?session_id={sid}").text
        assert "带来源标签的评论" in html
        assert "来源：上传 CSV" in html

    def test_首页保留采集雷达与当前场次采集概览(self, app_client):
        app, c = app_client
        sid = _create_session(c, app)
        html = c.get(f"/data?session_id={sid}").text
        assert 'id="collector-panel"' in html
        assert f'hx-get="/sessions/{sid}/collector"' in html
        assert "真实采集" in html
        assert "实时雷达" in html
        assert f'hx-get="/collections/overview-panel?session_id={sid}"' in html
        assert "真实采集功能未启用" in html, "合规开关关闭时应显示现有提示"
        manage = c.get(f"/?session_id={sid}").text
        assert 'id="collector-panel"' not in manage, "场次管理页不承载采集面板"

    def test_首页未知场次与写令牌边界(self, app_client):
        app, c = app_client
        sid = _create_session(c, app)
        r = c.get("/?session_id=ses_not_exist")
        assert r.status_code == 404
        assert "场次不存在" in r.text
        assert c.patch(
            f"/api/v1/sessions/{sid}", json={"name": "x"}
        ).status_code == 403
        assert c.post(
            f"/api/v1/sessions/{sid}/imports",
            files={"file": ("a.csv", b"x", "text/csv")},
        ).status_code == 403


# ================================================================
# R-37-05/06：分析工作台
# ================================================================

class TestAnalysisWorkbench:
    def test_默认选中最近场次且选择器含全部场次(self, app_client):
        app, c = app_client
        s1 = _create_session(c, app, name="较早场次")
        time.sleep(0.05)
        s2 = _create_session(c, app, name="最近场次")
        r = c.get("/analysis")
        assert r.status_code == 200
        html = r.text
        assert f'data-session-id="{s2}"' in html
        assert "<select" in html
        assert s1 in html and s2 in html
        assert re.search(rf'value="{s2}"[^>]*selected', html), "默认选中最近更新场次"

    def test_指定场次与切换控件(self, app_client):
        app, c = app_client
        s1 = _create_session(c, app, name="场次一")
        time.sleep(0.05)
        s2 = _create_session(c, app, name="场次二")
        html = c.get(f"/analysis?session_id={s1}").text
        assert re.search(rf'value="{s1}"[^>]*selected', html)
        assert not re.search(rf'value="{s2}"[^>]*selected', html)
        assert "/analysis?session_id=" in html
        assert "session-select" in html

    def test_未知场次返回404html(self, app_client):
        _, c = app_client
        r = c.get("/analysis?session_id=ses_not_exist")
        assert r.status_code == 404
        assert "场次不存在" in r.text
        assert "场次与数据" in r.text

    def test_空库分析页空态(self, app_client):
        _, c = app_client
        r = c.get("/analysis")
        assert r.status_code == 200
        html = r.text
        assert "还没有场次" in html
        assert 'href="/"' in html and "场次与数据" in html
        for marker in ('id="qa-panel"', 'id="run-control"', 'id="share-panel"', 'id="kw-panel"'):
            assert marker not in html, f"空态不应渲染 {marker}"
        assert "数据不出本机" in html, "SEC-004 本地提示仍应在分析页"

    def test_分析页重命名入口(self, app_client):
        app, c = app_client
        sid = _create_session(c, app, name="分析页旧名")
        html = c.get(f"/analysis?session_id={sid}").text
        # DEV-41 R-41-01：重命名统一收口到「场次管理」，分析页不再提供入口
        assert 'id="rename-form"' not in html
        assert "renameCurrentSession" not in html
        assert "PATCH" not in html
        r = c.patch(
            f"/api/v1/sessions/{sid}",
            json={"name": "分析页新名"},
            headers=_headers(_token(app)),
        )
        assert r.status_code == 200
        assert "分析页新名" in c.get(f"/analysis?session_id={sid}").text
        assert "分析页新名" in c.get(f"/?session_id={sid}").text

    def test_迁入模块数据正确(self, app_client):
        app, c = app_client
        sid = _create_session(c, app, name="迁入模块场")
        token = _token(app)
        from liveinsight.adapters.db.repositories_hotwords import (
            SqlHotwordRepository,
            SqlSessionInsightRepository,
        )
        SqlHotwordRepository(app.state.engine).bulk_insert(
            sid, [{"term": "直播间福利", "frequency": 5}]
        )
        SqlSessionInsightRepository(app.state.engine).upsert(
            sid,
            prompt_id="insight",
            prompt_version="v1",
            model_id="fake",
            sentiment_score=0.8,
            sentiment_label="positive",
            summary="这场直播情绪整体积极",
            highlights_json='["亮点A"]',
        )
        act = c.post(
            f"/api/v1/sessions/{sid}/action-items",
            json={"title": "调整开场话术"},
            headers=_headers(token),
        )
        assert act.status_code == 201
        share = c.post(f"/api/v1/sessions/{sid}/share/start", headers=_headers(token))
        assert share.status_code == 200

        html = c.get(f"/analysis?session_id={sid}").text
        assert "直播间福利" in html
        assert "这场直播情绪整体积极" in html
        assert "调整开场话术" in html
        assert f'hx-get="/sessions/{sid}/share-panel"' in html
        assert f'hx-get="/sessions/{sid}/action-items-panel"' in html

        share_frag = c.get(f"/sessions/{sid}/share-panel", headers=_headers(token))
        assert share_frag.status_code == 200
        assert "分享" in share_frag.text
        act_frag = c.get(f"/sessions/{sid}/action-items-panel", headers=_headers(token))
        assert act_frag.status_code == 200
        assert "调整开场话术" in act_frag.text

    def test_分享按钮走HTML片段端点(self, app_client):
        """QA 回归：分享按钮必须命中返回 HTML 片段的端点，不能把 JSON 直接换进面板。"""
        app, c = app_client
        sid = _create_session(c, app, name="分享片段场")
        token = _token(app)

        panel = c.get(f"/sessions/{sid}/share-panel", headers=_headers(token))
        assert panel.status_code == 200
        assert f'hx-post="/sessions/{sid}/share-panel/start"' in panel.text
        assert "/api/v1/sessions/" not in panel.text, "分享按钮不应再指向 JSON API"

        start = c.post(f"/sessions/{sid}/share-panel/start", headers=_headers(token))
        assert start.status_code == 200
        assert "text/html" in start.headers.get("content-type", "")
        assert "已分享" in start.text and "关闭分享" in start.text
        assert "share_url" not in start.text.lower() or "value=" in start.text

        stop = c.post(f"/sessions/{sid}/share-panel/stop", headers=_headers(token))
        assert stop.status_code == 200
        assert "未分享" in stop.text

        # 无令牌仍然拒绝（写操作安全边界不因 HTML 端点放宽）
        assert c.post(f"/sessions/{sid}/share-panel/start").status_code == 403
        assert c.post(f"/sessions/{sid}/share-panel/stop").status_code == 403
        # 不存在的场次返回「场次已删除」片段而非 500
        deleted = c.post("/sessions/ses_nope/share-panel/start", headers=_headers(token))
        assert deleted.status_code == 200 and "场次已删除" in deleted.text

    def test_提交主题分析跳转新路径(self, app_client):
        app, c = app_client
        sid = _create_session(c, app)
        html = c.get(f"/analysis?session_id={sid}").text
        assert re.search(r"location\.href\s*=\s*'/analysis\?session_id=", html), \
            "提交主题后应跳转 /analysis?session_id=...&run_id=..."


# ================================================================
# R-37-07：问答历史折叠
# ================================================================

def _session_with_theme(app, c) -> str:
    sid = c.post(
        "/api/v1/demo/load", headers=_headers(_token(app))
    ).json()["session_id"]
    r = c.post(
        "/api/v1/analyses/theme",
        headers=Headers({
            "x-session-token": _token(app),
            "content-type": "application/json",
        }),
        json={"session_id": sid, "from_at": 0, "to_at": 9999999999},
    )
    run_id = r.json()["run_id"]
    for _ in range(30):
        if c.get(f"/api/v1/analyses/{run_id}").json().get("status") in ("succeeded", "failed", "empty"):
            break
        time.sleep(0.2)
    return sid


def _ask(c, token, sid, question):
    return c.post(
        "/qa/ask",
        headers=_headers(token),
        data={"question": question, "session_id": sid, "from_at": "", "to_at": ""},
    )


def _run_id_of(fragment: str) -> str:
    m = re.search(r'hx-get="/qa/runs/(run_[0-9a-f]+)"', fragment)
    assert m is not None, f"未终态轮次应带轮询片段地址：{fragment[:300]}"
    return m.group(1)


def _poll_turn(c, run_id) -> str:
    text = ""
    for _ in range(30):
        text = c.get(f"/qa/runs/{run_id}").text
        if "qa-poll" not in text:
            return text
    return text


def _qa_section(html: str) -> str:
    assert 'id="qa-panel"' in html
    after = html.split('id="qa-panel"', 1)[1]
    if 'id="kw-panel"' in after:
        after = after.split('id="kw-panel"', 1)[0]
    return after


class TestQaFold:
    def test_三轮问答默认只展开最新轮(self, app_client):
        app, c = app_client
        token = _token(app)
        sid = _session_with_theme(app, c)
        questions = ["问题一：观众关心什么？", "问题二：价格呢？", "问题三：发货呢？"]
        run_ids = []
        for q in questions:
            r = _ask(c, token, sid, q)
            assert r.status_code == 200, r.text[:200]
            rid = _run_id_of(r.text)
            _poll_turn(c, rid)
            run_ids.append(rid)

        html = c.get(f"/analysis?session_id={sid}").text
        section = _qa_section(html)
        details_blocks = re.findall(
            r'<details[^>]*id="qa-run-(run_[0-9a-f]+)"[^>]*>.*?</details>', section, re.S
        )
        assert len(details_blocks) == 2, f"前两轮应折叠为 details，实际 {details_blocks}"
        assert run_ids[0] in details_blocks and run_ids[1] in details_blocks
        assert run_ids[2] not in details_blocks, "最新第 3 轮应展开"
        assert f'id="qa-run-{run_ids[2]}"' in section
        for q in questions:
            assert q in section, f"折叠后问题文本仍需保留：{q}"
        assert "第 1 轮" in section and "第 2 轮" in section and "第 3 轮" in section

    def test_未终态轮次不折叠且保留轮询(self, app_client):
        app, c = app_client
        token = _token(app)
        sid = _session_with_theme(app, c)
        r1 = _ask(c, token, sid, "第一轮问题")
        _poll_turn(c, _run_id_of(r1.text))
        r2 = _ask(c, token, sid, "第二轮运行中问题")
        assert r2.status_code == 200
        section = _qa_section(r2.text)
        rid2 = _run_id_of(r2.text)
        assert "qa-poll" in section
        details_ids = re.findall(
            r'<details[^>]*id="qa-run-(run_[0-9a-f]+)"[^>]*>', section
        )
        assert rid2 not in details_ids, "未终态轮次不得折叠"
        assert len(details_ids) == 1, "已终态的第 1 轮应折叠"

    def test_轮询片段独立渲染为展开卡片(self, app_client):
        app, c = app_client
        token = _token(app)
        sid = _session_with_theme(app, c)
        r1 = _ask(c, token, sid, "片段轮询问题")
        rid = _run_id_of(r1.text)
        _poll_turn(c, rid)
        frag = c.get(f"/qa/runs/{rid}").text
        assert f'id="qa-run-{rid}"' in frag
        assert "<details" not in frag, "轮询片段应始终展开"
        assert "片段轮询问题" in frag

    def test_折叠轮次XSS转义且模板禁用safe(self, app_client):
        app, c = app_client
        token = _token(app)
        sid = _session_with_theme(app, c)
        payload = "<script>alert(1)</script>"
        escaped = html_module.escape(payload)
        r1 = _ask(c, token, sid, payload)
        _poll_turn(c, _run_id_of(r1.text))
        r2 = _ask(c, token, sid, "第二轮普通问题")
        _poll_turn(c, _run_id_of(r2.text))
        page = c.get(f"/analysis?session_id={sid}").text
        section = _qa_section(page)
        assert payload not in section
        assert escaped in section
        # 折叠保留轮次与关联 chip
        assert "本轮为独立问答，不沿用前文" in section
        assert "已关联前文" in section
        for name in ("analysis/_qa_panel.html", "analysis/_qa_turn.html"):
            src = (TEMPLATE_DIR / name).read_text(encoding="utf-8")
            assert "|safe" not in src, f"{name} 禁用 |safe"
