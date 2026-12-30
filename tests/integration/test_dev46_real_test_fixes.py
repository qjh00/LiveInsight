"""DEV-46：实点测试 9 项问题修复（IT-46-01～09）。

先红后绿：本文件在实现前应全部失败（至少目标断言失败），实现后通过。
不访问真实直播间/外网；抖音协议样本本地构造 protobuf + gzip 帧。
"""
from __future__ import annotations

import gzip
import re
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from httpx import Headers

from tests.conftest import make_settings


# ============================================================
# 公共辅助
# ============================================================

@pytest.fixture
def app_client(tmp_path):
    from liveinsight.app import create_app

    app = create_app(make_settings(tmp_path))
    client = TestClient(app, raise_server_exceptions=False)
    return app, client


@pytest.fixture
def gate_on_client(tmp_path):
    from liveinsight.app import create_app

    app = create_app(make_settings(
        tmp_path, allow_real_collection=True, collector_provider="fake",
    ))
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


def _assert_unified_filter_controls(html: str) -> None:
    assert len(re.findall(r'class="filter-control"', html)) == 4, "四个筛选控件需统一 class"
    for name in ("platform", "date_from", "date_to", "data_type"):
        assert re.search(
            rf'<(?:select|input)[^>]*name="{name}"[^>]*class="filter-control"', html
        ) or re.search(
            rf'<(?:select|input)[^>]*class="filter-control"[^>]*name="{name}"', html
        ), f"{name} 缺少统一控件样式"
    assert re.search(r"\.filter-control\s*\{[^}]*width\s*:\s*160px", html, re.S)
    assert re.search(r"\.filter-control\s*\{[^}]*height\s*:\s*36px", html, re.S)
    assert re.search(r"\.filter-actions\s+\.btn\s*\{[^}]*height\s*:\s*36px", html, re.S)


# ============================================================
# 问题 1 / 3：筛选控件高度统一
# ============================================================

class TestDev46FilterControls:
    def test_IT_46_01_分析工作台筛选控件统一(self, app_client):
        _, c = app_client
        html = c.get("/analysis").text
        _assert_unified_filter_controls(html)

    def test_IT_46_03_同房间多场对比筛选控件统一(self, app_client):
        _, c = app_client
        html = c.get("/compare").text
        _assert_unified_filter_controls(html)


# ============================================================
# 问题 2：只读分享页显示提问
# ============================================================

class TestDev46ShareQuestion:
    def test_IT_46_02_分享页已有分析展示问题与答案(self, app_client):
        app, c = app_client
        sid = _create_session(c, app, name="真实评论演示场 · 女装", alias="real-女装")

        from liveinsight.adapters.db.repositories import (
            SqlCitationRepository,
            SqlConclusionRepository,
            SqlRunRepository,
            SqlSnapshotRepository,
        )
        from liveinsight.domain.models import Run, Snapshot, SnapshotComment

        engine = app.state.engine
        now = time.time()
        run_id = "run_dev46_share_qa"
        snap_id = "snap_dev46_share_qa"
        conc_id = "conc_dev46_share_qa"
        question = "观众最关心哪些问题？"
        SqlRunRepository(engine).create(Run(
            run_id=run_id, session_id=sid, run_type="qa", status="succeeded",
            started_at=now, finished_at=now, question=question,
            total_in_range=1, analyzed_count=1,
        ))
        SqlSnapshotRepository(engine).create(
            Snapshot(
                snapshot_id=snap_id, session_id=sid, run_id=run_id,
                total_in_range=1, analyzed_count=1, truncated=0,
                sampling_policy="full", coverage_json="{}",
                payload_sha256="a" * 64, created_at=now,
            ),
            [SnapshotComment(
                snapshot_id=snap_id, selection_key="c000001",
                author_name_masked="用户A", content="裙子会不会起球",
                occurred_at=now,
            )],
        )
        SqlConclusionRepository(engine).create({
            "conclusion_id": conc_id, "run_id": run_id, "snapshot_id": snap_id,
            "type": "answer", "ordinal": 1, "title": "回答",
            "summary": "观众最关心价格与尺码。", "salience": None,
            "evidence_status": "sufficient", "support_status": "unchecked",
            "created_at": now,
        })
        SqlCitationRepository(engine).create({
            "citation_id": "cit_dev46_share_qa", "conclusion_id": conc_id,
            "selection_key": "c000001", "status": "valid", "reason": None,
            "checked_at": now,
        })

        token = c.post(
            f"/api/v1/sessions/{sid}/share/start", headers=_headers(app)
        ).json()["share_token"]
        html = c.get(f"/s/share/{token}").text
        assert "已有分析" in html
        assert "问题" in html and question in html, "分享页必须展示提问原文"
        assert "观众最关心价格与尺码。" in html
        assert "用户A" in html and "裙子会不会起球" in html


# ============================================================
# 问题 4：对比报告补充评论具体内容
# ============================================================

class _FakeCompareRepo:
    def __init__(self, run: dict):
        self.run = dict(run)

    def get_run(self, cid: str):
        return dict(self.run)

    def update_run_status(self, cid: str, status, patch: dict | None = None):
        if patch:
            self.run.update(patch)


class _FakeCompareApp:
    def __init__(self, data: dict):
        self.data = data

    def get_compare(self, cid: str):
        return self.data


class _FakeSnapshotRepo:
    def __init__(self, comments: dict[tuple[str, str], tuple[str, str]]):
        self.comments = comments

    def resolve_many(self, mapping: dict[str, list[str]]):
        out = {}
        for snap_id, keys in mapping.items():
            for key in keys:
                if (snap_id, key) in self.comments:
                    author, content = self.comments[(snap_id, key)]
                    out[(snap_id, key)] = SimpleNamespace(
                        author_name_masked=author, content=content,
                        occurred_at=1798446600.0,
                    )
        return out


def _compare_report_fixture(tmp_path):
    from liveinsight.application.reports_compare import CompareReportAppService

    now = time.time()
    data = {
        "compare_run": {
            "compare_run_id": "cmp_dev46report01",
            "room_id": "ROOM-DEV46",
            "status": "succeeded",
            "compare_question": "对比两场关注点",
            "summary": "两场都关注尺码",
            "started_at": now,
            "finished_at": now + 1,
            "duration_ms": 1000,
            "prompt_id": "compare.v1",
            "prompt_version": "v1",
            "prompt_sha256": "f" * 64,
        },
        "inputs": [
            {
                "session_id": "ses_a", "session_name": "场次A",
                "snapshot_id": "snap_a", "comment_count": 2, "ordinal": 0,
            },
        ],
        "conclusions": [
            {
                "compare_conclusion_id": "cc_1", "ordinal": 1,
                "category": "common", "label": "尺码需求",
                "summary": "两场都在问尺码",
                "evidence_status": "sufficient",
                "citations": [
                    {
                        "source_session_id": "ses_a",
                        "selection_key": "c000007",
                        "status": "valid",
                        "reason": None,
                    },
                ],
            },
        ],
        "coverage": {"ses_a": 2},
    }
    run = dict(data["compare_run"])
    run.update({
        "report_html_path": None, "report_md_path": None, "report_sha256": None,
    })
    repo = _FakeCompareRepo(run)
    snap = _FakeSnapshotRepo({
        ("snap_a", "c000007"): ("用户甲", "这条评论原文必须出现在报告里"),
    })
    svc = CompareReportAppService(
        compare_repo=repo,
        compare_app=_FakeCompareApp(data),
        data_dir=tmp_path,
        snapshot_repo=snap,
    )
    return svc, repo


class TestDev46CompareReportEvidence:
    def test_IT_46_04_HTML与Markdown包含评论原文(self, tmp_path):
        svc, _ = _compare_report_fixture(tmp_path)
        html_res = svc.export_compare_report("cmp_dev46report01", "html")
        md_res = svc.export_compare_report("cmp_dev46report01", "markdown")
        html_text = Path(html_res["file_path"]).read_text(encoding="utf-8")
        md_text = Path(md_res["file_path"]).read_text(encoding="utf-8")
        for label, text in (("HTML", html_text), ("Markdown", md_text)):
            assert "用户甲" in text, f"{label} 缺少证据作者"
            assert "这条评论原文必须出现在报告里" in text, f"{label} 缺少评论正文"
            assert "c000007" in text
            assert "报告版本：v2" in text

    def test_IT_46_04_旧版报告自动重生成且新版幂等(self, tmp_path):
        svc, _ = _compare_report_fixture(tmp_path)
        legacy = tmp_path / "legacy_compare.html"
        legacy.write_text("<html><body>旧版报告无评论</body></html>", encoding="utf-8")
        svc._compare_repo.run["report_html_path"] = str(legacy)  # type: ignore[attr-defined]

        r1 = svc.export_compare_report("cmp_dev46report01", "html", force=False)
        assert r1["file_path"] != str(legacy), "旧版无 v2 标记文件应重新生成"
        text = Path(r1["file_path"]).read_text(encoding="utf-8")
        assert "这条评论原文必须出现在报告里" in text
        assert "报告版本：v2" in text

        r2 = svc.export_compare_report("cmp_dev46report01", "html", force=False)
        assert r2["file_path"] == r1["file_path"], "新版报告保持 force=False 幂等"


# ============================================================
# 问题 5：飞书证据引用提取 3 条评论
# ============================================================

class _FakeRunRepo:
    def __init__(self, run):
        self.run = run

    def get(self, task_id: str):
        return self.run if task_id == self.run.run_id else None


class _FakeConcRepo:
    def list_by_run(self, run_id: str):
        return [{
            "conclusion_id": "conc_46_1",
            "snapshot_id": "snap_46_1",
            "type": "answer",
            "ordinal": 1,
            "title": "回答",
            "summary": "答案摘要",
            "evidence_status": "sufficient",
        }]


class _FakeCitRepo:
    def list_by_conclusion(self, conclusion_id: str):
        return [
            {"selection_key": f"c00000{i}", "status": "valid"}
            for i in range(1, 5)
        ]


class _FakeChannelRepo:
    def get_by_run(self, task_id: str):
        return None


class _FakeSnapRepoForTask:
    def resolve_many(self, mapping: dict[str, list[str]]):
        out = {}
        for snap_id, keys in mapping.items():
            for key in keys:
                idx = int(key[-1])
                out[(snap_id, key)] = SimpleNamespace(
                    author_name_masked=f"用户{idx}",
                    content=f"第{idx}条证据评论正文",
                    occurred_at=1798446600.0 + idx,
                )
        return out


class TestDev46FeishuCitations:
    def test_IT_46_05_飞书结果最多展示三条证据评论(self):
        from liveinsight.application.im_commands import format_task_result
        from liveinsight.application.task_service import TaskService
        from liveinsight.domain.models import Run

        now = time.time()
        run = Run(
            run_id="run_dev46_qa", session_id="ses_dev46", run_type="qa",
            status="succeeded", started_at=now, finished_at=now + 1,
            total_in_range=4, analyzed_count=4, question="观众最关心哪些问题？",
        )
        svc = TaskService(
            run_repo=_FakeRunRepo(run),
            conclusion_repo=_FakeConcRepo(),
            citation_repo=_FakeCitRepo(),
            channel_task_repo=_FakeChannelRepo(),
            analysis_app=None,
            qa_app=None,
            snapshot_repo=_FakeSnapRepoForTask(),
        )
        # 默认 task 视图保持旧契约：不含评论正文（IT-41-EVD-06 安全约束）
        plain = svc.get_task("run_dev46_qa")
        assert plain is not None
        assert plain["result"]["items"][0]["citations"][0] == {
            "selection_key": "c000001", "status": "valid",
        }

        task = svc.get_task("run_dev46_qa", include_citation_evidence=True)
        assert task is not None
        cites = task["result"]["items"][0]["citations"]
        assert cites[0]["content"] == "第1条证据评论正文"
        assert cites[0]["author_name_masked"] == "用户1"

        text = format_task_result(task)
        assert "证据评论（3 条）" in text
        assert "第1条证据评论正文" in text
        assert "第2条证据评论正文" in text
        assert "第3条证据评论正文" in text
        assert "第4条证据评论正文" not in text, "最多只提取三条评论作引用"
        assert "用户1" in text


# ============================================================
# 问题 6：/keywords /trends 支持别名
# ============================================================

class TestDev46KeywordAlias:
    def test_IT_46_06_关键词与趋势解析场次别名(self, app_client):
        app, c = app_client
        sid = _create_session(
            c, app, name="真实评论演示场 · 女装", alias="real-女装",
        )
        svc = app.state.keywords_service

        kw = svc.get_keywords(session_id="real-女装", top_n=10)
        assert kw.session_id == sid
        assert kw.total_comments == 0

        tr = svc.get_trends(session_id="real-女装", keywords=["尺码"])
        assert tr.session_id == sid
        assert tr.total_buckets == 0


# ============================================================
# 问题 7：真实采集地址可清空
# ============================================================

class TestDev46CollectorRoomClear:
    def test_IT_46_07_清空地址后不再恢复旧地址(self, gate_on_client):
        app, c = gate_on_client
        old_url = "https://live.douyin.com/527644638130"
        sid = _create_session(
            c, app, name="采集地址清空测试", platform="douyin", room_id=old_url,
        )
        html = c.get(f"/data?session_id={sid}").text
        assert re.search(rf'id="collector-room-url"[^>]*value="{re.escape(old_url)}"', html)
        assert "请先填写直播间地址或房间号" not in html, "前端不得拦截空输入清空地址"

        r = c.patch(
            f"/api/v1/sessions/{sid}", json={"room_id": ""}, headers=_headers(app),
        )
        assert r.status_code == 200, r.text[:300]
        assert r.json()["room_id"] is None

        html2 = c.get(f"/data?session_id={sid}").text
        assert re.search(r'id="collector-room-url"[^>]*value=""', html2)
        assert old_url not in html2, "清空后刷新不得再出现上次地址"
        assert "body: JSON.stringify({room_id: raw})" in html2
        assert "清空输入框后点击「保存地址」" in html2


# ============================================================
# 问题 9：真实采集平台可切换
# ============================================================

class TestDev46CollectorPlatform:
    def test_IT_46_09_真实采集平台只读展示恢复原样(self, gate_on_client):
        app, c = gate_on_client
        sid = _create_session(c, app, name="平台只读测试", platform="douyin")

        html = c.get(f"/data?session_id={sid}").text
        assert "当前场次平台：" in html
        assert "当前场次平台：<strong>抖音</strong>" in html
        assert 'id="collector-platform"' not in html, "不提供平台下拉，避免空下拉"
        assert "<option value=\"bilibili\"" not in html
        assert "changeCollectorPlatform" not in html
        assert "body: JSON.stringify({platform:" not in html

        # 平台由新建场次时选定；PATCH platform 不落库（恢复 DEV-42 最小授权白名单）
        r = c.patch(
            f"/api/v1/sessions/{sid}",
            json={"platform": "bilibili"},
            headers=_headers(app),
        )
        assert r.status_code == 200, r.text[:300]
        assert r.json()["platform"] == "douyin"
        assert c.get(f"/api/v1/sessions/{sid}").json()["platform"] == "douyin"


# ============================================================
# 问题 8：抖音真实 WS 协议解析（PushFrame + gzip + Response + ChatMessage）
# ============================================================

def _enc_varint(val: int) -> bytes:
    out = bytearray()
    while True:
        b = val & 0x7F
        val >>= 7
        if val:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def _f_varint(field_num: int, val: int) -> bytes:
    return _enc_varint((field_num << 3) | 0) + _enc_varint(val)


def _f_bytes(field_num: int, body: bytes) -> bytes:
    return _enc_varint((field_num << 3) | 2) + _enc_varint(len(body)) + body


def _real_chat_message(content: str, nickname: str = "抖音观众", user_id: int = 987654321,
                       ts: int = 1798446600) -> bytes:
    common = _f_varint(4, ts)
    user = _f_varint(1, user_id) + _f_bytes(3, nickname.encode("utf-8"))
    return (
        _f_bytes(1, common)
        + _f_bytes(2, user)
        + _f_bytes(3, content.encode("utf-8"))
        + _f_varint(6, ts)
    )


def _real_push_frame(method: str, chat_payload: bytes, *, compress: bool = True) -> bytes:
    msg = (
        _f_bytes(1, method.encode("utf-8"))
        + _f_bytes(2, chat_payload)
        + _f_varint(3, 111)
    )
    response = _f_bytes(1, msg)
    payload = gzip.compress(response) if compress else response
    return (
        _f_varint(1, 1)
        + _f_varint(2, 2)
        + _f_varint(3, 0)
        + _f_varint(4, 0)
        + _f_bytes(6, b"gzip" if compress else b"")
        + _f_bytes(7, b"msg")
        + _f_bytes(8, payload)
    )


class TestDev46DouyinRealProtocol:
    def test_IT_46_08_解析gzip包装的真实弹幕帧(self):
        from liveinsight.adapters.collector.douyin_parser import (
            DouyinChatEvent,
            DouyinWSParser,
        )

        frame = _real_push_frame(
            "WebcastChatMessage",
            _real_chat_message("这件裙子有L码吗", nickname="小美", user_id=123456789, ts=1798446601),
        )
        events = DouyinWSParser().parse(frame)
        assert len(events) == 1
        ev = events[0]
        assert isinstance(ev, DouyinChatEvent)
        assert ev.content == "这件裙子有L码吗"
        assert ev.nickname == "小美"
        assert ev.user_id == 123456789
        assert ev.timestamp == 1798446601

    def test_IT_46_08_非弹幕消息不产生垃圾评论(self):
        from liveinsight.adapters.collector.douyin_parser import DouyinWSParser

        frame = _real_push_frame("WebcastLikeMessage", _real_chat_message("不应出现"))
        assert DouyinWSParser().parse(frame) == []

    def test_IT_46_08_未压缩PushFrame与裸真实ChatMessage也兼容(self):
        from liveinsight.adapters.collector.douyin_parser import (
            DouyinChatEvent,
            DouyinWSParser,
        )

        plain = _real_push_frame(
            "WebcastChatMessage", _real_chat_message("未压缩帧"), compress=False,
        )
        events = DouyinWSParser().parse(plain)
        assert len(events) == 1 and isinstance(events[0], DouyinChatEvent)
        assert events[0].content == "未压缩帧"

        bare = DouyinWSParser().parse(_real_chat_message("裸ChatMessage"))
        assert len(bare) == 1 and isinstance(bare[0], DouyinChatEvent)
        assert bare[0].content == "裸ChatMessage"
        assert bare[0].nickname == "抖音观众"

    def test_IT_46_08_采集器帧处理链路产出评论事件(self):
        from liveinsight.adapters.collector.douyin_parser import DouyinWSParser
        from liveinsight.adapters.collector.playwright_collector import (
            PlaywrightCollector,
            _CollectorRuntime,
        )

        received = []
        runtime = _CollectorRuntime(
            collector_id="col_dev46",
            room_id="https://live.douyin.com/123",
            platform="douyin",
            room_url="https://live.douyin.com/123",
            on_comment=received.append,
            on_gap=lambda gap: None,
            parser=DouyinWSParser(),
        )
        collector = PlaywrightCollector(platform="douyin")
        frame = _real_push_frame(
            "WebcastChatMessage",
            _real_chat_message("真实链路评论", nickname="观众B", user_id=555, ts=1798446602),
        )
        collector._handle_ws_frame(frame, runtime)
        assert len(received) == 1
        event = received[0]
        assert event.content == "真实链路评论"
        assert event.author_name == "观众B"
        assert event.source_type == "live_comment"


# ============================================================
# DEV-46 追加二：雷达 500 兼容 + 真实采集浏览器启动/无头策略/失败可观测
# IT-46-10 ~ IT-46-12
# ============================================================

class TestDev46追加二真实采集启动与雷达兼容:
    def test_IT_46_10_parse_hotwords_接受字符串与字典(self):
        from liveinsight.adapters.db.repositories_radar import SqlRadarSnapshotRepository

        raw = '[{"term": "发货", "frequency": 3}]'
        assert SqlRadarSnapshotRepository.parse_hotwords(raw) == [
            {"term": "发货", "frequency": 3}
        ]
        assert SqlRadarSnapshotRepository.parse_hotwords({"hotwords_json": raw}) == [
            {"term": "发货", "frequency": 3}
        ]
        assert SqlRadarSnapshotRepository.parse_hotwords({"hotwords_json": ""}) == []
        assert SqlRadarSnapshotRepository.parse_hotwords("{bad json") == []
        assert SqlRadarSnapshotRepository.parse_hotwords(None) == []

    def test_IT_46_11_浏览器渠道自动解析与显式配置优先(self, monkeypatch):
        from liveinsight.adapters.collector import playwright_collector as pc

        assert pc._resolve_browser_channel("chrome") == "chrome"
        assert pc._resolve_browser_channel("msedge") == "msedge"
        monkeypatch.setattr(pc, "_system_edge_available", lambda: True)
        monkeypatch.setattr(pc.shutil, "which", lambda _: None)
        assert pc._resolve_browser_channel("") == "msedge"
        monkeypatch.setattr(pc, "_system_edge_available", lambda: False)
        monkeypatch.setattr(pc.shutil, "which", lambda name: "/usr/bin/chrome" if name == "chrome" else None)
        assert pc._resolve_browser_channel("") == "chrome"
        monkeypatch.setattr(pc.shutil, "which", lambda _: None)
        assert pc._resolve_browser_channel("") == "chromium"

    def test_IT_46_11_抖音强制有头其他平台保留配置(self):
        from liveinsight.adapters.collector import playwright_collector as pc

        assert pc._effective_headless("douyin", True) is False
        assert pc._effective_headless("douyin", False) is False
        assert pc._effective_headless("bilibili", True) is True
        assert pc._effective_headless("kuaishou", False) is False

    def test_IT_46_12_浏览器启动失败记录日志并上报BLOCKED_gap(self, monkeypatch, caplog):
        import asyncio
        import logging

        from liveinsight.adapters.collector import playwright_collector as pc
        from liveinsight.adapters.collector.playwright_collector import (
            PlaywrightCollector,
            _CollectorRuntime,
        )
        from liveinsight.ports.live_collector import CollectorStatus, GapType

        class _FakeChromium:
            async def launch(self, **kwargs):
                raise RuntimeError("Executable doesn't exist: chrome-headless-shell")

        class _FakePW:
            chromium = _FakeChromium()

        class _FakeAsyncPW:
            async def __aenter__(self):
                return _FakePW()

            async def __aexit__(self, exc_type, exc, tb):
                return False

        monkeypatch.setattr(pc, "async_playwright", lambda: _FakeAsyncPW(), raising=False)
        import playwright.async_api as pw_api

        monkeypatch.setattr(pw_api, "async_playwright", lambda: _FakeAsyncPW())

        gaps = []
        runtime = _CollectorRuntime(
            collector_id="col_dev46_launch",
            room_id="343806013144",
            platform="bilibili",
            room_url="https://live.douyin.com/343806013144",
            on_comment=lambda _: None,
            on_gap=gaps.append,
        )
        collector = PlaywrightCollector(
            platform="bilibili", headless=True, browser_channel="msedge",
        )
        # 生产路径是后台线程各自创建事件循环；测试也放到独立线程，
        # 避免全量回归时主线程恰好存在其他运行中事件循环导致 asyncio.run 报错。
        import threading

        errors = []

        def _run():
            try:
                asyncio.run(collector._async_main(runtime))
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        with caplog.at_level(logging.ERROR):
            thread = threading.Thread(target=_run)
            thread.start()
            thread.join(timeout=5)
        assert not thread.is_alive(), "采集协程未在超时内结束"
        assert errors == []

        assert len(gaps) == 1
        assert gaps[0].gap_type == GapType.BLOCKED
        assert "浏览器启动失败" in gaps[0].reason_detail
        assert "chrome-headless-shell" in gaps[0].reason_detail
        assert runtime.status == CollectorStatus.ERROR
        assert "浏览器启动失败" in caplog.text

    def test_IT_46_12_线程异常退出后状态保持ERROR(self, monkeypatch):
        from liveinsight.adapters.collector.playwright_collector import (
            PlaywrightCollector,
            _CollectorRuntime,
        )
        from liveinsight.ports.live_collector import CollectorStatus

        collector = PlaywrightCollector(platform="bilibili")
        runtime = _CollectorRuntime(
            collector_id="col_dev46_thread",
            room_id="123",
            platform="bilibili",
            room_url="https://live.bilibili.com/123",
            on_comment=lambda _: None,
            on_gap=lambda _: None,
        )

        async def _boom(_runtime):
            raise RuntimeError("unexpected")

        monkeypatch.setattr(collector, "_async_main", _boom)
        collector._thread_main(runtime)
        assert runtime.status == CollectorStatus.ERROR
