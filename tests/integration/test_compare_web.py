"""DEV-32 T9：Web 对比页 集成测试（TDD 先红后绿）。

覆盖：
- GET /compare 首页 200（带房/场次选择器）
- POST 提交 → htmx 轮询 → /compare/{id}/result 展示四类结论与覆盖率
"""
from __future__ import annotations

import time

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from liveinsight.adapters.db import models as dbm
from liveinsight.adapters.db.repositories import (
    SqlCitationRepository,
    SqlConclusionRepository,
    SqlRunRepository,
    SqlSessionRepository,
    SqlSnapshotRepository,
)
from liveinsight.domain.models import Run, Session, Snapshot, SnapshotComment
from tests.conftest import make_settings


def _seed_theme_session(engine, session_repo, run_repo, snapshot_repo,
                        conclusion_repo, citation_repo,
                        session_id, room_id, keys, themes):
    now = time.time()
    session_repo.create(Session(
        session_id=session_id, name=f"场次{session_id}", platform="douyin",
        room_id=room_id, created_at=now, updated_at=now,
    ))
    snap_id = f"snap_{session_id}"
    run_id = f"run_{session_id}"
    run_repo.create(Run(
        run_id=run_id, session_id=session_id, run_type="theme_analysis",
        status="succeeded", started_at=now,
    ))
    snapshot_repo.create(
        Snapshot(snapshot_id=snap_id, session_id=session_id, run_id=run_id,
                 total_in_range=len(keys), analyzed_count=len(keys), truncated=0,
                 sampling_policy="none", coverage_json="{}", payload_sha256="x",
                 created_at=now),
        [SnapshotComment(snapshot_id=snap_id, selection_key=k,
                         author_name_masked="用户x", content=f"评论{k}", occurred_at=now + i)
         for i, k in enumerate(keys)],
    )
    with engine.begin() as conn:
        conn.execute(sa.update(dbm.runs).where(dbm.runs.c.run_id == run_id)
                     .values(snapshot_id=snap_id))
    for ordinal, th in enumerate(themes):
        cid = f"conc_{session_id}_{ordinal:03d}"
        conclusion_repo.create({
            "conclusion_id": cid, "run_id": run_id, "snapshot_id": snap_id,
            "type": "theme", "ordinal": ordinal, "title": th["label"],
            "summary": th["summary"], "salience": "medium",
            "evidence_status": "sufficient", "support_status": "unchecked", "created_at": now,
        })
        for k in th["valid_keys"]:
            citation_repo.create({
                "citation_id": f"cit_{cid[-8:]}_{k}", "conclusion_id": cid,
                "selection_key": k, "status": "valid", "reason": None, "checked_at": now,
            })


@pytest.fixture()
def compare_web(tmp_path):
    from liveinsight.app import create_app

    settings = make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app, raise_server_exceptions=False)
    token = app.state.boot_token
    engine = app.state.engine

    session_repo = SqlSessionRepository(engine)
    run_repo = SqlRunRepository(engine)
    snapshot_repo = SqlSnapshotRepository(engine)
    conclusion_repo = SqlConclusionRepository(engine)
    citation_repo = SqlCitationRepository(engine)

    _seed_theme_session(engine, session_repo, run_repo, snapshot_repo, conclusion_repo,
                        citation_repo, "ses_a", "ROOM-X",
                        keys=["c001", "c002"],
                        themes=[{"label": "尺码", "summary": "问尺码", "valid_keys": ["c001"]}])
    _seed_theme_session(engine, session_repo, run_repo, snapshot_repo, conclusion_repo,
                        citation_repo, "ses_b", "ROOM-X",
                        keys=["c003", "c004"],
                        themes=[{"label": "价格", "summary": "问价格", "valid_keys": ["c003"]}])
    _seed_theme_session(engine, session_repo, run_repo, snapshot_repo, conclusion_repo,
                        citation_repo, "ses_c", "ROOM-X",
                        keys=["c005"],
                        themes=[{"label": "物流", "summary": "问物流", "valid_keys": ["c005"]}])

    yield {"client": client, "token": token}


class TestCompareWebIndex:
    def test_index_200_展示选择器与场次(self, compare_web):
        client = compare_web["client"]
        resp = client.get("/compare")
        assert resp.status_code == 200
        html = resp.text
        assert "LiveInsight" in html
        # 房间选择器（同 room_id="ROOM-X" 的场次）
        assert "ROOM-X" in html
        # 场次名/ID 应在列表中
        assert "ses_a" in html
        assert "ses_b" in html

    def test_index_空房_提示无可对比场次(self, compare_web):
        client = compare_web["client"]
        resp = client.get("/compare?room_id=ROOM-EMPTY")
        assert resp.status_code == 200
        # 空房无场次 → 页面应给提示（不崩溃）
        assert "无可对比" in resp.text or "暂无" in resp.text.lower()


class TestCompareWebEndToEnd:
    def test_post后进度片段_显示succeeded_并能看四类结论(self, compare_web):
        client = compare_web["client"]
        token = compare_web["token"]

        # 1) 页面带令牌提交对比
        resp = client.post(
            "/api/v1/compare",
            json={"session_ids": ["ses_a", "ses_b"]},
            headers={"X-Session-Token": token},
        )
        assert resp.status_code == 202
        cid = resp.json()["compare_run_id"]

        # 2) 进度片段应显示 succeeded
        prog = client.get(f"/compare/{cid}/progress")
        assert prog.status_code == 200
        assert 'data-status="succeeded"' in prog.text

        # 3) 结果片段展示四类结论标签（common + appeared）+ 覆盖率
        result = client.get(f"/compare/{cid}/result")
        assert result.status_code == 200
        html = result.text
        assert "尺码" in html   # common 类别
        assert "物流时效" in html  # appeared 类别（假模型 fixture 固定值）
        # 覆盖率展示
        assert "ses_a" in html and "ses_b" in html

    def test_result_未知id_404(self, compare_web):
        client = compare_web["client"]
        resp = client.get("/compare/cmp_not_exist/result")
        assert resp.status_code == 404

    def test_full_page_resume_renders_progress_status(self, compare_web):
        """DEV-40 R-40-1：直接打开/刷新结果页时，进度区应渲染已完成/耗时/结论数且无自动刷新脚本。"""
        client = compare_web["client"]
        token = compare_web["token"]

        resp = client.post(
            "/api/v1/compare",
            json={"session_ids": ["ses_a", "ses_b"]},
            headers={"X-Session-Token": token},
        )
        assert resp.status_code == 202
        cid = resp.json()["compare_run_id"]

        page = client.get(f"/compare?room_id=ROOM-X&compare_run_id={cid}")
        assert page.status_code == 200
        html = page.text
        assert 'data-status="succeeded"' in html, "整页加载应渲染成功状态"
        assert "已完成" in html
        assert "耗时" in html
        assert "条对比结论" in html
        assert "location.reload()" not in html, "已终态整页不应带自动刷新脚本"
