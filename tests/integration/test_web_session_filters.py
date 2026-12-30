"""DEV-41 R-41-06：统一筛选（平台 / 创建时间 / 主来源）与对比页房间过滤。

覆盖 specs/dev-41-session-data-ux-and-evidence-round.md §8.1：
IT-41-FILTER-01~09（/、/analysis、/compare）。
"""
from __future__ import annotations

import re
import time
import uuid
from datetime import datetime

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from httpx import Headers

from liveinsight.adapters.db import models as dbm
from liveinsight.adapters.db.repositories import (
    SqlCitationRepository,
    SqlCommentRepository,
    SqlConclusionRepository,
    SqlImportBatchRepository,
    SqlRunRepository,
    SqlSessionRepository,
    SqlSnapshotRepository,
)
from liveinsight.domain.models import (
    CommentEvent,
    ImportBatch,
    Run,
    Session,
    Snapshot,
    SnapshotComment,
)
from tests.conftest import make_settings

TEMPLATE_DIR = None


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


def _set_times(engine, sid: str, *, created_at: float | None = None, updated_at: float | None = None):
    values = {}
    if created_at is not None:
        values["created_at"] = created_at
    if updated_at is not None:
        values["updated_at"] = updated_at
    if values:
        with engine.begin() as conn:
            conn.execute(sa.update(dbm.sessions).where(dbm.sessions.c.session_id == sid).values(**values))


def _seed_comments(engine, sid: str, source_type_counts: dict[str, int], base_ts: float = 1_733_300_000.0):
    batch_id = f"bat_{uuid.uuid4().hex[:10]}"
    now = time.time()
    total = sum(source_type_counts.values())
    SqlImportBatchRepository(engine).create(ImportBatch(
        batch_id=batch_id, session_id=sid, source_type="csv_upload", status="done",
        imported_at=now, total_rows=total, accepted_rows=total,
        dedup_rows=0, rejected_rows=0, file_name="seed.csv",
    ))
    events = []
    idx = 0
    for stype, n in source_type_counts.items():
        for j in range(n):
            events.append(CommentEvent(
                source="douyin", source_type=stype, channel_id=f"ch_{sid}",
                author_name=f"用户{idx}", content=f"{stype}评论{idx}",
                occurred_at=base_ts + idx * 5, message_id=f"m_{sid}_{idx}",
                metadata={},
            ))
            idx += 1
    SqlCommentRepository(engine).insert_batch(sid, batch_id, events)


def _seed_theme_run(engine, sid: str, *, with_snapshot: bool = True, keys: list[str] | None = None):
    now = time.time()
    run_id = f"run_{uuid.uuid4().hex[:10]}"
    run_repo = SqlRunRepository(engine)
    run_repo.create(Run(
        run_id=run_id, session_id=sid, run_type="theme_analysis",
        status="succeeded", started_at=now,
    ))
    snap_id = None
    if with_snapshot:
        snap_id = f"snap_{uuid.uuid4().hex[:10]}"
        keys = keys or ["c000001"]
        SqlSnapshotRepository(engine).create(
            Snapshot(snapshot_id=snap_id, session_id=sid, run_id=run_id,
                     total_in_range=len(keys), analyzed_count=len(keys), truncated=0,
                     sampling_policy="none", coverage_json="{}", payload_sha256="x",
                     created_at=now),
            [SnapshotComment(snapshot_id=snap_id, selection_key=k,
                             author_name_masked="用户x", content=f"评论{k}", occurred_at=now + i)
             for i, k in enumerate(keys)],
        )
        with engine.begin() as conn:
            conn.execute(sa.update(dbm.runs).where(dbm.runs.c.run_id == run_id).values(snapshot_id=snap_id))
        cid = f"conc_{uuid.uuid4().hex[:10]}"
        SqlConclusionRepository(engine).create({
            "conclusion_id": cid, "run_id": run_id, "snapshot_id": snap_id,
            "type": "theme", "ordinal": 0, "title": "主题A", "summary": "摘要A",
            "salience": "medium", "evidence_status": "sufficient",
            "support_status": "unchecked", "created_at": now,
        })
        SqlCitationRepository(engine).create({
            "citation_id": f"cit_{uuid.uuid4().hex[:10]}", "conclusion_id": cid,
            "selection_key": keys[0], "status": "valid", "reason": None, "checked_at": now,
        })
    return run_id, snap_id


def _select_block(html: str, select_id: str) -> str:
    m = re.search(rf'<select[^>]*id="{select_id}"[^>]*>(.*?)</select>', html, re.S)
    assert m is not None, f"缺少 select#{select_id}"
    return m.group(1)


class TestHomeFilters:
    def test_IT_41_FILTER_01_平台筛选(self, app_client):
        app, c = app_client
        a = _create_session(c, app, name="抖音场", platform="douyin")
        b = _create_session(c, app, name="B站场", platform="bilibili")
        html = c.get("/?platform=douyin").text
        assert f'data-session-row="{a}"' in html
        assert f'data-session-row="{b}"' not in html
        assert re.search(r'value="douyin"[^>]*selected', html), "筛选值应回显"
        # 重置恢复全部
        all_html = c.get("/").text
        assert f'data-session-row="{a}"' in all_html and f'data-session-row="{b}"' in all_html
        # 未知平台等价不过滤
        unknown = c.get("/?platform=unknown_platform").text
        assert f'data-session-row="{a}"' in unknown and f'data-session-row="{b}"' in unknown

    def test_IT_41_FILTER_02_创建时间筛选含边界当天(self, app_client):
        app, c = app_client
        engine = app.state.engine
        s1 = _create_session(c, app, name="12月1日场")
        s2 = _create_session(c, app, name="12月5日场")
        s3 = _create_session(c, app, name="12月6日场")
        _set_times(engine, s1, created_at=datetime(2026, 12, 1, 10, 0).timestamp(), updated_at=3001.0)
        _set_times(engine, s2, created_at=datetime(2026, 12, 5, 23, 30).timestamp(), updated_at=3002.0)
        _set_times(engine, s3, created_at=datetime(2026, 12, 6, 0, 30).timestamp(), updated_at=3003.0)
        both = c.get("/?date_from=2026-12-01&date_to=2026-12-05").text
        assert f'data-session-row="{s1}"' in both and f'data-session-row="{s2}"' in both
        assert f'data-session-row="{s3}"' not in both, "date_to 当天应包含、次日不包含"
        only_from = c.get("/?date_from=2026-12-05").text
        assert f'data-session-row="{s1}"' not in only_from
        assert f'data-session-row="{s2}"' in only_from and f'data-session-row="{s3}"' in only_from
        only_to = c.get("/?date_to=2026-12-02").text
        assert f'data-session-row="{s1}"' in only_to
        assert f'data-session-row="{s2}"' not in only_to and f'data-session-row="{s3}"' not in only_to

    def test_IT_41_FILTER_03_主来源筛选各分类与并列规则(self, app_client):
        app, c = app_client
        engine = app.state.engine
        s_live = _create_session(c, app, name="直播主导场")
        s_upload = _create_session(c, app, name="上传主导场")
        s_tie = _create_session(c, app, name="并列场")
        s_mock = _create_session(c, app, name="演示场")
        s_other = _create_session(c, app, name="其他来源场")
        s_none = _create_session(c, app, name="无数据场")
        _seed_comments(engine, s_live, {"live_comment": 3, "csv_upload": 1})
        _seed_comments(engine, s_upload, {"csv_upload": 2, "mock": 1})
        _seed_comments(engine, s_tie, {"live_comment": 2, "csv_upload": 2})
        _seed_comments(engine, s_mock, {"mock": 2})
        _seed_comments(engine, s_other, {"weird_source": 2})

        expected = {
            "live": {s_live, s_tie},
            "upload": {s_upload},
            "mock": {s_mock},
            "other": {s_other},
            "none": {s_none},
        }
        all_ids = {s_live, s_upload, s_tie, s_mock, s_other, s_none}
        for data_type, hit_ids in expected.items():
            html = c.get(f"/?data_type={data_type}").text
            for sid in all_ids:
                marker = f'data-session-row="{sid}"'
                if sid in hit_ids:
                    assert marker in html, f"{data_type} 应命中 {sid}"
                else:
                    assert marker not in html, f"{data_type} 不应命中 {sid}"
        # 列表中显示主来源中文标签
        full = c.get("/").text
        assert "主来源：真实采集" in full
        assert "主来源：上传文件" in full
        assert "主来源：无数据" in full

    def test_IT_41_FILTER_04_非法参数容错与组合筛选(self, app_client):
        app, c = app_client
        engine = app.state.engine
        a = _create_session(c, app, name="抖音上传场", platform="douyin")
        b = _create_session(c, app, name="B站上传场", platform="bilibili")
        _seed_comments(engine, a, {"csv_upload": 1})
        _seed_comments(engine, b, {"csv_upload": 1})
        err_hint = "日期格式应为 YYYY-MM-DD，且开始日期不能晚于结束日期；已忽略该时间条件"

        r1 = c.get("/?date_from=2026-13-99")
        assert r1.status_code == 200 and err_hint in r1.text
        assert f'data-session-row="{a}"' in r1.text and f'data-session-row="{b}"' in r1.text

        r2 = c.get("/?date_from=2026-12-05&date_to=2026-12-01")
        assert r2.status_code == 200 and err_hint in r2.text

        r3 = c.get("/?platform=weibo&data_type=not_a_type")
        assert r3.status_code == 200
        assert f'data-session-row="{a}"' in r3.text and f'data-session-row="{b}"' in r3.text

        # 合法平台 + 非法日期：平台仍生效，时间忽略并提示
        r4 = c.get("/?platform=douyin&date_from=bad-date&data_type=upload")
        assert r4.status_code == 200 and err_hint in r4.text
        assert f'data-session-row="{a}"' in r4.text
        assert f'data-session-row="{b}"' not in r4.text

        # 参数化/白名单：注入字符串不生效、不 500
        r5 = c.get("/?platform=douyin' OR 1=1 --")
        assert r5.status_code == 200
        assert f'data-session-row="{a}"' in r5.text and f'data-session-row="{b}"' in r5.text

    def test_IT_41_FILTER_05_筛选后当前场次不在列表仍可工作(self, app_client):
        app, c = app_client
        engine = app.state.engine
        a = _create_session(c, app, name="当前抖音场", platform="douyin")
        b = _create_session(c, app, name="B站场", platform="bilibili")
        _set_times(engine, a, updated_at=4001.0)
        _set_times(engine, b, updated_at=4002.0)
        html = c.get(f"/?session_id={a}&platform=bilibili").text
        assert f'data-session-id="{a}"' in html, "当前场次解析不受筛选影响"
        assert f'data-session-row="{b}"' in html
        assert f'data-session-row="{a}"' not in html
        assert "重置" in html


class TestAnalysisFilters:
    def test_IT_41_FILTER_05_analysis选择器筛选与选项格式(self, app_client):
        app, c = app_client
        engine = app.state.engine
        a = _create_session(c, app, name="抖音上传场", platform="douyin")
        b = _create_session(c, app, name="B站直播场", platform="bilibili")
        _seed_comments(engine, a, {"csv_upload": 1})
        _seed_comments(engine, b, {"live_comment": 1})
        _set_times(engine, a, created_at=datetime(2026, 12, 3, 9, 0).timestamp(), updated_at=5001.0)
        _set_times(engine, b, created_at=datetime(2026, 12, 4, 9, 0).timestamp(), updated_at=5002.0)

        html = c.get("/analysis?platform=douyin").text
        block = _select_block(html, "session-select")
        assert f'value="{a}"' in block and f'value="{b}"' not in block
        assert "抖音" in block and "上传文件" in block and "2026-12-03" in block
        assert re.search(rf'value="{a}"[^>]*selected', block)
        assert f'data-session-id="{a}"' in html
        assert "筛选" in html

        # 默认选中命中集合中最近更新者：两个抖音场，更新更晚的 b2 被选中
        d1 = _create_session(c, app, name="抖音较早场", platform="douyin")
        d2 = _create_session(c, app, name="抖音较新场", platform="douyin")
        _set_times(engine, d1, updated_at=6001.0)
        _set_times(engine, d2, updated_at=6002.0)
        html2 = c.get("/analysis?platform=douyin").text
        block2 = _select_block(html2, "session-select")
        assert re.search(rf'value="{d2}"[^>]*selected', block2)
        assert f'value="{d1}"' in block2 and f'value="{b}"' not in block2

    def test_IT_41_FILTER_05b_显式场次不符合筛选时保留并提示(self, app_client):
        app, c = app_client
        engine = app.state.engine
        a = _create_session(c, app, name="当前抖音场", platform="douyin")
        b = _create_session(c, app, name="B站匹配场", platform="bilibili")
        _set_times(engine, a, updated_at=7001.0)
        _set_times(engine, b, updated_at=7002.0)
        html = c.get(f"/analysis?session_id={a}&platform=bilibili").text
        assert f'data-session-id="{a}"' in html
        assert "当前场次不符合筛选条件，仅展示当前场次；修改筛选将切换到最近更新的匹配场次" in html
        block = _select_block(html, "session-select")
        assert f'value="{a}"' in block and "当前场次，不符合筛选" in block
        assert f'value="{b}"' in block

    def test_IT_41_FILTER_06_analysis筛选无匹配空态(self, app_client):
        app, c = app_client
        _create_session(c, app, name="抖音场", platform="douyin")
        r = c.get("/analysis?platform=kuaishou")
        assert r.status_code == 200
        html = r.text
        assert "没有符合筛选条件的场次" in html
        assert 'href="/analysis"' in html and "重置" in html
        for marker in ('id="run-control"', 'id="qa-panel"', 'id="themes-area"', 'id="share-card"', 'id="kw-panel"'):
            assert marker not in html, f"筛选无匹配不应渲染 {marker}"
        assert "数据不出本机" in html, "SEC-004 提示仍保留"
        assert "场次与数据" in html, "顶栏仍在"


class TestCompareFilters:
    def _seed_room(self, app, c):
        engine = app.state.engine
        # 合格房间 room_ok：3 场已完成主题分析（a=抖音上传, b=抖音直播, c=B站上传）+ 1 场未完成主题分析
        sa_ = _create_session(c, app, name="对比场A", platform="douyin", room_id="room_ok")
        sb_ = _create_session(c, app, name="对比场B", platform="douyin", room_id="room_ok")
        sc_ = _create_session(c, app, name="对比场C", platform="bilibili", room_id="room_ok")
        sd_ = _create_session(c, app, name="未分析场D", platform="douyin", room_id="room_ok")
        _seed_comments(engine, sa_, {"csv_upload": 1})
        _seed_comments(engine, sb_, {"live_comment": 1})
        _seed_comments(engine, sc_, {"csv_upload": 1})
        _set_times(engine, sa_, created_at=datetime(2026, 12, 1, 12, 0).timestamp(), updated_at=8001.0)
        _set_times(engine, sb_, created_at=datetime(2026, 12, 2, 12, 0).timestamp(), updated_at=8002.0)
        _set_times(engine, sc_, created_at=datetime(2026, 12, 3, 12, 0).timestamp(), updated_at=8003.0)
        for sid in (sa_, sb_, sc_):
            _seed_theme_run(engine, sid)
        # 仅 1 场合格：room_one
        o1 = _create_session(c, app, name="单场合格1", platform="douyin", room_id="room_one")
        _create_session(c, app, name="单场未分析2", platform="douyin", room_id="room_one")
        _seed_theme_run(engine, o1)
        # 无主题分析：room_none / room_test
        _create_session(c, app, name="无分析1", platform="douyin", room_id="room_none")
        _create_session(c, app, name="无分析2", platform="douyin", room_id="room_none")
        _create_session(c, app, name="测试房1", platform="bilibili", room_id="room_test")
        _create_session(c, app, name="测试房2", platform="bilibili", room_id="room_test")
        return {"a": sa_, "b": sb_, "c": sc_, "d": sd_, "o1": o1}

    def test_IT_41_FILTER_07_房间下拉只保留至少2场可对比的房间(self, app_client):
        app, c = app_client
        self._seed_room(app, c)
        html = c.get("/compare").text
        room_block = _select_block(html, "room-select")
        assert "room_ok" in room_block
        for bad in ("room_one", "room_none", "room_test"):
            assert bad not in room_block, f"{bad} 无 ≥2 场已完成主题分析，不应出现在房间下拉"

    def test_IT_41_FILTER_07b_无合格房间空态(self, app_client):
        app, c = app_client
        _create_session(c, app, name="单场", platform="douyin", room_id="room_only_one")
        html = c.get("/compare").text
        assert "暂无可对比的房间（需要同一房间至少 2 场已完成主题分析）" in html

    def test_IT_41_FILTER_08_房间内场次筛选与不足2场提示(self, app_client):
        app, c = app_client
        ids = self._seed_room(app, c)
        html = c.get("/compare?room_id=room_ok&platform=douyin&data_type=upload").text
        assert f'value="{ids["a"]}"' in html
        assert f'value="{ids["b"]}"' not in html, "直播主导场不符合 data_type=upload"
        assert f'value="{ids["c"]}"' not in html, "B站场不符合 platform=douyin"
        assert f'value="{ids["d"]}"' not in html, "未完成主题分析场次不列出"
        assert "筛选后不足 2 场，无法对比" in html
        assert "2026-12-01" in html and "抖音" in html and "上传文件" in html
        # 无筛选时列出全部 3 个可对比场次，不列未分析场
        full = c.get("/compare?room_id=room_ok").text
        for k in ("a", "b", "c"):
            assert f'value="{ids[k]}"' in full
        assert f'value="{ids["d"]}"' not in full
        assert "筛选后不足 2 场，无法对比" not in full

    def test_IT_41_FILTER_08b_显式无资格房间不自动替换(self, app_client):
        app, c = app_client
        self._seed_room(app, c)
        html = c.get("/compare?room_id=room_none").text
        assert "该房间暂无可对比场次（需要至少 2 场已完成主题分析）" in html
        assert 'class="session-cb"' not in html, "不应展示其他房间的场次"

    def test_IT_41_FILTER_09_对比既有流程回归(self, app_client):
        app, c = app_client
        ids = self._seed_room(app, c)
        r = c.post(
            "/api/v1/compare",
            json={"session_ids": [ids["a"], ids["b"]]},
            headers=Headers({"x-session-token": _token(app), "content-type": "application/json"}),
        )
        assert r.status_code == 202, r.text[:300]
        cid = r.json()["compare_run_id"]
        prog = c.get(f"/compare/{cid}/progress")
        assert prog.status_code == 200 and 'data-status="succeeded"' in prog.text
        result = c.get(f"/compare/{cid}/result")
        assert result.status_code == 200
        assert "各场覆盖率" in result.text
        dl = c.get(f"/compare/{cid}/download?format=html")
        assert dl.status_code == 200
