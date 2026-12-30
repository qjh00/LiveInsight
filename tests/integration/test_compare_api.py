"""DEV-32 T8：同房间多场对比 REST API + htmx 进度片段 集成测试（TDD 先红后绿）。

覆盖 UT-32-40~43 + 安全：
- POST /api/v1/compare → 202 排队 + 后台执行（TestClient 同步刷新后台任务）
- 幂等：相同输入重复提交返回同一 compare_run_id
- 安全：POST 无/错令牌 → 403；GET 免令牌
- 异常映射：数量越界/非同房间/缺主题分析 → 400；未知 id → 404
- GET /api/v1/compare/{id} 聚合（状态/结论/覆盖率）
- GET /compare/{id}/progress htmx 片段（200 html；未知 404）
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
def compare_app(tmp_path):
    """构建应用（假模型）+ 预置 3 个有主题分析的场次（ses_a/ses_b 同房 ROOM-X，ses_y 房 ROOM-Y）
    + 1 个无分析的场次 ses_c（ROOM-X）。"""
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
                        citation_repo, "ses_y", "ROOM-Y",
                        keys=["c100"],
                        themes=[{"label": "L", "summary": "s", "valid_keys": ["c100"]}])
    # ses_c：同房但无任何主题分析（用于前置条件拒绝用例）
    session_repo.create(Session(session_id="ses_c", name="空场", platform="douyin",
                                room_id="ROOM-X", created_at=time.time(), updated_at=time.time()))

    yield {"client": client, "token": token, "engine": engine}


class TestCompareApiSubmit:
    def test_post_202_排队并后台执行成功(self, compare_app):
        client = compare_app["client"]
        token = compare_app["token"]
        resp = client.post(
            "/api/v1/compare",
            json={"session_ids": ["ses_a", "ses_b"], "compare_question": "主题变化"},
            headers={"X-Session-Token": token},
        )
        assert resp.status_code == 202
        body = resp.json()
        assert body["compare_run_id"].startswith("cmp_")
        assert body["status"] == "queued"

        # TestClient 会同步刷新后台任务 → execute_compare 已完成（假模型）
        cid = body["compare_run_id"]
        detail = client.get(f"/api/v1/compare/{cid}")
        assert detail.status_code == 200
        data = detail.json()
        assert data["compare_run"]["status"] == "succeeded"
        assert len(data["conclusions"]) == 2
        assert data["coverage"]["ses_a"] == 2
        assert data["coverage"]["ses_b"] == 2

    def test_post_幂等_相同输入返回同一id(self, compare_app):
        client = compare_app["client"]
        token = compare_app["token"]
        r1 = client.post("/api/v1/compare", json={"session_ids": ["ses_a", "ses_b"]},
                         headers={"X-Session-Token": token})
        r2 = client.post("/api/v1/compare", json={"session_ids": ["ses_b", "ses_a"]},
                         headers={"X-Session-Token": token})
        assert r1.status_code == 202 and r2.status_code == 202
        assert r1.json()["compare_run_id"] == r2.json()["compare_run_id"]


class TestCompareApiSecurity:
    def test_post_无令牌_403(self, compare_app):
        client = compare_app["client"]
        resp = client.post("/api/v1/compare", json={"session_ids": ["ses_a", "ses_b"]})
        assert resp.status_code == 403
        assert resp.json()["code"] == "AUTH_TOKEN_MISSING"

    def test_post_错令牌_403(self, compare_app):
        client = compare_app["client"]
        resp = client.post("/api/v1/compare", json={"session_ids": ["ses_a", "ses_b"]},
                           headers={"X-Session-Token": "wrong"})
        assert resp.status_code == 403
        assert resp.json()["code"] == "AUTH_TOKEN_INVALID"

    def test_get_免令牌_200(self, compare_app):
        client = compare_app["client"]
        token = compare_app["token"]
        cid = client.post("/api/v1/compare", json={"session_ids": ["ses_a", "ses_b"]},
                          headers={"X-Session-Token": token}).json()["compare_run_id"]
        # 不带令牌的 GET 应放行（读方法）
        resp = client.get(f"/api/v1/compare/{cid}")
        assert resp.status_code == 200


class TestCompareApiErrorMapping:
    @pytest.mark.parametrize("n", [1, 6])
    def test_场次数量越界_400(self, compare_app, n):
        client = compare_app["client"]
        token = compare_app["token"]
        resp = client.post("/api/v1/compare",
                           json={"session_ids": [f"ses_{i}" for i in range(n)]},
                           headers={"X-Session-Token": token})
        assert resp.status_code == 400
        assert "code" in resp.json()

    def test_非同房间_400(self, compare_app):
        client = compare_app["client"]
        token = compare_app["token"]
        resp = client.post("/api/v1/compare", json={"session_ids": ["ses_a", "ses_y"]},
                           headers={"X-Session-Token": token})
        assert resp.status_code == 400

    def test_缺主题分析_400(self, compare_app):
        client = compare_app["client"]
        token = compare_app["token"]
        resp = client.post("/api/v1/compare", json={"session_ids": ["ses_a", "ses_c"]},
                           headers={"X-Session-Token": token})
        assert resp.status_code == 400

    def test_get_未知id_404(self, compare_app):
        client = compare_app["client"]
        resp = client.get("/api/v1/compare/cmp_not_exist")
        assert resp.status_code == 404


class TestCompareApiProgress:
    def test_progress_片段_200_html(self, compare_app):
        client = compare_app["client"]
        token = compare_app["token"]
        cid = client.post("/api/v1/compare", json={"session_ids": ["ses_a", "ses_b"]},
                          headers={"X-Session-Token": token}).json()["compare_run_id"]
        resp = client.get(f"/compare/{cid}/progress")
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/html")
        assert "succeeded" in resp.text

    def test_progress_未知id_404(self, compare_app):
        client = compare_app["client"]
        resp = client.get("/compare/cmp_not_exist/progress")
        assert resp.status_code == 404
