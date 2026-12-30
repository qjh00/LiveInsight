"""DEV-41 R-41-02/03：证据原文展示与分析页真实范围/参与/来源。

覆盖 specs/dev-41-session-data-ux-and-evidence-round.md §8.1：
IT-41-EVD-01~06 / IT-41-SCOPE-01~05。
"""
from __future__ import annotations

import csv as csv_module
import html as html_module
import io
import json
import re
import time
import uuid
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from httpx import Headers

from liveinsight.adapters.db import models as dbm
from liveinsight.adapters.db.compare_repository import SqlCompareRepository
from liveinsight.adapters.db.repositories import (
    SqlCitationRepository,
    SqlConclusionRepository,
    SqlRunRepository,
    SqlSnapshotRepository,
)
from liveinsight.domain.models import Run, Snapshot, SnapshotComment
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


def _create_session(c, app, name="证据测试场", platform="douyin", room_id="ROOM-E"):
    r = c.post(
        "/api/v1/sessions",
        json={"name": name, "platform": platform, "room_id": room_id},
        headers=_headers(_token(app)),
    )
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


def _upload(c, token, sid, csv_bytes):
    return c.post(
        f"/api/v1/sessions/{sid}/imports",
        headers=_headers(token),
        files={"file": ("test.csv", csv_bytes, "text/csv")},
    )


def _fmt(ts: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


def _seed_run(
    engine,
    sid: str,
    *,
    run_type: str = "theme_analysis",
    snapshot_comments: list[tuple[str, str, str, float]] | None = None,
    run_snapshot_id: object = "__default__",
    total_in_range: int | None = None,
    chunk_count: int | None = None,
    question: str | None = None,
    thread_id: str | None = None,
    turn_no: int | None = None,
):
    """创建 succeeded run + 可选快照；返回 (run_id, snap_id)。"""
    now = time.time()
    run_id = f"run_{uuid.uuid4().hex[:10]}"
    SqlRunRepository(engine).create(Run(
        run_id=run_id, session_id=sid, run_type=run_type, status="succeeded",
        started_at=now, finished_at=now, total_in_range=total_in_range,
        chunk_count=chunk_count, question=question, thread_id=thread_id,
        turn_no=turn_no,
    ))
    snap_id = None
    if snapshot_comments is not None:
        snap_id = f"snap_{uuid.uuid4().hex[:10]}"
        SqlSnapshotRepository(engine).create(
            Snapshot(snapshot_id=snap_id, session_id=sid, run_id=run_id,
                     total_in_range=len(snapshot_comments),
                     analyzed_count=len(snapshot_comments), truncated=0,
                     sampling_policy="none", coverage_json="{}",
                     payload_sha256="x", created_at=now),
            [SnapshotComment(snapshot_id=snap_id, selection_key=k,
                             author_name_masked=a, content=content, occurred_at=ts)
             for k, a, content, ts in snapshot_comments],
        )
    final_snap = snap_id if run_snapshot_id == "__default__" else run_snapshot_id
    with engine.begin() as conn:
        conn.execute(sa.update(dbm.runs).where(dbm.runs.c.run_id == run_id)
                     .values(snapshot_id=final_snap))
    return run_id, snap_id


def _add_conclusion(
    engine, run_id: str, snap_id: str, *,
    conclusion_type: str = "qa_answer",
    summary: str = "回答摘要",
    title: str = "回答",
    evidence_status: str = "valid",
    citations: list[tuple[str, str]] = (),
) -> str:
    now = time.time()
    cid = f"conc_{uuid.uuid4().hex[:10]}"
    SqlConclusionRepository(engine).create({
        "conclusion_id": cid, "run_id": run_id, "snapshot_id": snap_id,
        "type": conclusion_type, "ordinal": 0, "title": title,
        "summary": summary, "salience": "high",
        "evidence_status": evidence_status, "support_status": "unchecked",
        "created_at": now,
    })
    for key, status in citations:
        SqlCitationRepository(engine).create({
            "citation_id": f"cit_{uuid.uuid4().hex[:10]}", "conclusion_id": cid,
            "selection_key": key, "status": status, "reason": None,
            "checked_at": now,
        })
    return cid


class TestQaEvidence:
    def test_IT_41_EVD_01_问答引用显示原文与非法降级(self, app_client):
        app, c = app_client
        engine = app.state.engine
        sid = _create_session(c, app)
        ts1, ts2 = 1_733_300_000.0, 1_733_300_120.0
        rid, snap_id = _seed_run(
            engine, sid, run_type="qa",
            snapshot_comments=[
                ("c000001", "用户A**", "这是问答证据原文一", ts1),
                ("c000002", "用户B**", "这是问答证据原文二", ts2),
                ("c000003", "用户C**", "非法引用原文不应出现", ts1),
            ],
            question="观众关心什么？", thread_id="thr_evd_01", turn_no=1,
        )
        _add_conclusion(
            engine, rid, snap_id, citations=[
                ("c000001", "valid"), ("c000002", "valid"), ("c000003", "invalid"),
            ],
        )
        r = c.get(f"/analysis?session_id={sid}")
        assert r.status_code == 200
        html = r.text
        assert "c000001" in html and "c000002" in html and "c000003" in html
        assert "这是问答证据原文一" in html and "这是问答证据原文二" in html
        assert "用户A**" in html and "用户B**" in html
        assert _fmt(ts1) in html and _fmt(ts2) in html
        assert "无效" in html
        assert "原文不可用（非法引用）" in html
        assert "非法引用原文不应出现" not in html, "无效引用绝不展示原文"

    def test_IT_41_EVD_02_历史无快照与快照缺失降级(self, app_client):
        app, c = app_client
        engine = app.state.engine
        sid = _create_session(c, app)
        # 历史 run：snapshot_id 为空
        rid_none, snap = _seed_run(
            engine, sid, run_type="qa",
            snapshot_comments=[("c000009", "用户X**", "占位快照", 1_733_300_000.0)],
            run_snapshot_id=None, question="历史问题", thread_id="thr_evd_02", turn_no=1,
        )
        _add_conclusion(engine, rid_none, snap, citations=[("c000009", "valid")])
        r1 = c.get(f"/analysis?session_id={sid}")
        assert r1.status_code == 200
        assert "c000009" in r1.text
        assert "原文暂不可用" in r1.text
        assert "占位快照" not in r1.text, "不得回退展示其他数据替代快照原文"

        # 快照记录缺失（snapshot_id 指向不存在的快照）
        sid2 = _create_session(c, app, name="快照缺失场")
        rid2, snap2 = _seed_run(
            engine, sid2, run_type="qa",
            snapshot_comments=[("c000010", "用户Y**", "占位快照二", 1_733_300_000.0)],
            run_snapshot_id="snap_missing_xyz", question="缺快照问题",
            thread_id="thr_evd_02b", turn_no=1,
        )
        _add_conclusion(engine, rid2, snap2, citations=[("c000010", "valid")])
        r2 = c.get(f"/analysis?session_id={sid2}")
        assert r2.status_code == 200
        assert "c000010" in r2.text and "原文暂不可用" in r2.text
        assert "占位快照二" not in r2.text


class TestThemeEvidence:
    def test_IT_41_EVD_03_主题卡片证据原文与非法不展示(self, app_client):
        app, c = app_client
        engine = app.state.engine
        sid = _create_session(c, app)
        ts = 1_733_300_500.0
        rid, snap_id = _seed_run(
            engine, sid, run_type="theme_analysis",
            snapshot_comments=[
                ("c000001", "用户甲**", "主题证据原文甲", ts),
                ("c000002", "用户乙**", "非法主题原文不应出现", ts),
                ("c000004", "用户丙**", "主题证据原文丙", ts + 30),
            ],
            total_in_range=3, chunk_count=1,
        )
        _add_conclusion(
            engine, rid, snap_id, conclusion_type="theme",
            title="尺码问题", summary="用户关注尺码", citations=[
                ("c000001", "valid"), ("c000002", "invalid"), ("c000004", "valid"), ("c000999", "valid"),
            ],
        )
        html = c.get(f"/analysis?session_id={sid}&run_id={rid}").text
        assert "证据原文" in html
        assert "主题证据原文甲" in html and "主题证据原文丙" in html
        assert "用户甲**" in html and _fmt(ts) in html
        assert "非法主题原文不应出现" not in html
        # c000999 有效但快照查不到 → 原文暂不可用
        assert "c000999" in html and "原文暂不可用" in html

    def test_IT_41_EVD_05_XSS转义与模板禁用safe(self, app_client):
        app, c = app_client
        engine = app.state.engine
        sid = _create_session(c, app)
        payload = "<script>alert('xss-evidence')</script>\n第二行"
        rid, snap_id = _seed_run(
            engine, sid, run_type="theme_analysis",
            snapshot_comments=[("c000001", "用户<script>bad</script>", payload, 1_733_300_000.0)],
        )
        _add_conclusion(
            engine, rid, snap_id, conclusion_type="theme",
            title="XSS主题", summary="摘要", citations=[("c000001", "valid")],
        )
        html = c.get(f"/analysis?session_id={sid}&run_id={rid}").text
        assert payload not in html, "原始脚本不得出现在响应中"
        assert html_module.escape(payload).replace("&#x27;", "&#39;") in html
        assert "<script>bad</script>" not in html
        for name in (
            "analysis/_themes.html",
            "analysis/_qa_turn.html",
            "compare/_result.html",
            "sessions/_recent_comments.html",
        ):
            src = (TEMPLATE_DIR / name).read_text(encoding="utf-8")
            assert "|safe" not in src, f"{name} 禁用 |safe"

    def test_IT_41_EVD_06_task输出结构不变(self, app_client):
        app, c = app_client
        engine = app.state.engine
        sid = _create_session(c, app)
        rid, snap_id = _seed_run(
            engine, sid, run_type="qa",
            snapshot_comments=[("c000001", "用户A**", "原文一不应进入taskJSON", 1_733_300_000.0)],
            question="结构问题", thread_id="thr_evd_06", turn_no=1,
        )
        _add_conclusion(engine, rid, snap_id, citations=[("c000001", "valid")])
        task = app.state.task_service.get_task(rid)
        assert task is not None
        cites = task["result"]["items"][0]["citations"]
        assert cites == [{"selection_key": "c000001", "status": "valid"}]
        dumped = json.dumps(task, ensure_ascii=False)
        assert "原文一不应进入taskJSON" not in dumped
        for forbidden in ("content", "author_name_masked", "occurred_at_human"):
            assert forbidden not in cites[0]


class TestCompareEvidence:
    def test_IT_41_EVD_04_对比结果引用原文与缺失降级(self, app_client):
        app, c = app_client
        engine = app.state.engine
        sid_a = _create_session(c, app, name="对比证据场A", room_id="ROOM-EVD")
        sid_b = _create_session(c, app, name="对比证据场B", room_id="ROOM-EVD")
        ts = 1_733_300_800.0
        now = time.time()
        rid_a, snap_a = _seed_run(
            engine, sid_a, run_type="theme_analysis",
            snapshot_comments=[
                ("c000001", "用户A**", "对比证据原文A", ts),
                ("c000003", "用户Z**", "非法对比原文不应出现", ts),
            ],
        )
        rid_b, snap_b = _seed_run(
            engine, sid_b, run_type="theme_analysis",
            snapshot_comments=[("c000001", "用户B**", "对比证据原文B", ts + 60)],
        )
        cmp_repo = SqlCompareRepository(engine)
        cmp_id = f"cmp_{uuid.uuid4().hex[:10]}"
        cmp_repo.create_run({
            "compare_run_id": cmp_id, "room_id": "ROOM-EVD", "status": "succeeded",
            "summary": "对比摘要", "started_at": now, "created_at": now,
        })
        cmp_repo.add_inputs(cmp_id, [
            {"ordinal": 0, "session_id": sid_a, "session_name": "对比证据场A",
             "theme_run_id": rid_a, "snapshot_id": snap_a, "coverage_json": "{}", "comment_count": 2},
            {"ordinal": 1, "session_id": sid_b, "session_name": "对比证据场B",
             "theme_run_id": rid_b, "snapshot_id": snap_b, "coverage_json": "{}", "comment_count": 1},
        ])
        cids = cmp_repo.add_conclusions(cmp_id, [{
            "ordinal": 0, "category": "common", "label": "共同主题X",
            "summary": "摘要X", "evidence_status": "sufficient", "created_at": now,
        }])
        cmp_repo.add_citations(cids[0], [
            {"source_session_id": sid_a, "selection_key": "c000001", "status": "valid",
             "reason": None, "comment_excerpt": None, "checked_at": now},
            {"source_session_id": sid_b, "selection_key": "c000001", "status": "valid",
             "reason": None, "comment_excerpt": None, "checked_at": now},
            {"source_session_id": sid_a, "selection_key": "c000002", "status": "valid",
             "reason": None, "comment_excerpt": None, "checked_at": now},
            {"source_session_id": sid_a, "selection_key": "c000003", "status": "invalid",
             "reason": "bad_key", "comment_excerpt": None, "checked_at": now},
        ])
        r = c.get(f"/compare/{cmp_id}/result")
        assert r.status_code == 200
        html = r.text
        assert "对比证据原文A" in html and "对比证据原文B" in html
        assert "用户A**" in html and "用户B**" in html
        assert _fmt(ts) in html
        assert "原文暂不可用" in html, "快照查不到的 key 应降级"
        assert "非法对比原文不应出现" not in html
        assert "c000001" in html and "共同主题X" in html and "各场覆盖率" in html

    def test_IT_41_EVD_04b_来源场次快照缺失不500(self, app_client):
        app, c = app_client
        engine = app.state.engine
        sid = _create_session(c, app, name="对比缺快照场", room_id="ROOM-EVD2")
        now = time.time()
        cmp_repo = SqlCompareRepository(engine)
        cmp_id = f"cmp_{uuid.uuid4().hex[:10]}"
        cmp_repo.create_run({
            "compare_run_id": cmp_id, "room_id": "ROOM-EVD2", "status": "succeeded",
            "started_at": now, "created_at": now,
        })
        cmp_repo.add_inputs(cmp_id, [{
            "ordinal": 0, "session_id": sid, "session_name": "对比缺快照场",
            "theme_run_id": None, "snapshot_id": None, "coverage_json": "{}", "comment_count": 0,
        }])
        cids = cmp_repo.add_conclusions(cmp_id, [{
            "ordinal": 0, "category": "appeared", "label": "新主题Y",
            "summary": "摘要Y", "evidence_status": "sufficient", "created_at": now,
        }])
        cmp_repo.add_citations(cids[0], [{
            "source_session_id": sid, "selection_key": "c000001", "status": "valid",
            "reason": None, "comment_excerpt": None, "checked_at": now,
        }])
        r = c.get(f"/compare/{cmp_id}/result")
        assert r.status_code == 200
        assert "原文暂不可用" in r.text and "c000001" in r.text


class TestScopeAndParticipation:
    def test_IT_41_SCOPE_01_无run显示真实范围与参与总数(self, app_client):
        app, c = app_client
        sid = _create_session(c, app)
        csv_bytes = _make_csv([
            ["room888", "早评论", "1733300000", "m1", "u1", "小明"],
            ["room888", "晚评论", "1733303600", "m2", "u2", "小红"],
        ])
        assert _upload(c, _token(app), sid, csv_bytes).status_code == 201
        html = c.get(f"/analysis?session_id={sid}").text
        exp = f"{time.strftime('%m-%d %H:%M', time.localtime(1733300000))} → " \
              f"{time.strftime('%m-%d %H:%M', time.localtime(1733303600))}"
        assert exp in html, f"范围应显示实际起止 {exp}"
        assert "? → ?" not in html
        assert re.search(r"参与</span>\s*2\s*条", html), "未运行时参与应显示评论总数 2"
        assert re.search(r"来源</span>\s*上传文件", html)

    def test_IT_41_SCOPE_02_有run显示快照范围与参与数与分块(self, app_client):
        app, c = app_client
        engine = app.state.engine
        sid = _create_session(c, app)
        csv_bytes = _make_csv([["room888", "场次评论", "1733300000", "m1", "u1", "小明"]])
        assert _upload(c, _token(app), sid, csv_bytes).status_code == 201
        rid, _ = _seed_run(
            engine, sid, run_type="theme_analysis",
            snapshot_comments=[
                ("c000001", "用户A**", "快照评论1", 1_733_305_000.0),
                ("c000002", "用户B**", "快照评论2", 1_733_305_900.0),
            ],
            total_in_range=9, chunk_count=3,
        )
        html = c.get(f"/analysis?session_id={sid}&run_id={rid}").text
        exp = f"{time.strftime('%m-%d %H:%M', time.localtime(1733305000))} → " \
              f"{time.strftime('%m-%d %H:%M', time.localtime(1733305900))}"
        assert exp in html
        assert "? → ?" not in html
        assert re.search(r"参与</span>\s*9\s*条", html), "指定 run 时参与显示 run.total_in_range"
        assert re.search(r"分块</span>\s*3", html)
        assert re.search(r"来源</span>\s*上传文件", html)

    def test_IT_41_SCOPE_03_无评论场次(self, app_client):
        app, c = app_client
        sid = _create_session(c, app)
        html = c.get(f"/analysis?session_id={sid}").text
        assert "暂无评论" in html
        assert "? → ?" not in html
        assert re.search(r"参与</span>\s*0\s*条", html)
        assert re.search(r"来源</span>\s*无数据", html)

    def test_IT_41_SCOPE_04_快照缺失(self, app_client):
        app, c = app_client
        engine = app.state.engine
        sid = _create_session(c, app)
        rid, _ = _seed_run(
            engine, sid, run_type="theme_analysis",
            snapshot_comments=[("c000001", "用户A**", "占位", 1_733_300_000.0)],
            run_snapshot_id="snap_missing_scope", total_in_range=1,
        )
        r = c.get(f"/analysis?session_id={sid}&run_id={rid}")
        assert r.status_code == 200
        assert "范围不可用（快照缺失）" in r.text
        assert "? → ?" not in r.text

    def test_IT_41_SCOPE_05_run不属于当前场次时忽略并回退(self, app_client):
        app, c = app_client
        engine = app.state.engine
        sid_a = _create_session(c, app, name="范围场A", room_id="ROOM-S1")
        sid_b = _create_session(c, app, name="范围场B", room_id="ROOM-S1")
        csv_bytes = _make_csv([
            ["room888", "A早", "1733300000", "m1", "u1", "小明"],
            ["room888", "A晚", "1733300600", "m2", "u2", "小红"],
        ])
        assert _upload(c, _token(app), sid_a, csv_bytes).status_code == 201
        rid_b, _ = _seed_run(
            engine, sid_b, run_type="theme_analysis",
            snapshot_comments=[("c000001", "用户B**", "B快照", 1_700_000_000.0)],
            total_in_range=77, chunk_count=5,
        )
        html = c.get(f"/analysis?session_id={sid_a}&run_id={rid_b}").text
        exp = f"{time.strftime('%m-%d %H:%M', time.localtime(1733300000))} → " \
              f"{time.strftime('%m-%d %H:%M', time.localtime(1733300600))}"
        assert exp in html
        assert re.search(r"参与</span>\s*2\s*条", html), "run 不属于当前场次应忽略，回退为当前场次评论总数"
        assert "分块" not in html, "run 已忽略，不应展示其分块与快照范围"
        assert "? → ?" not in html
