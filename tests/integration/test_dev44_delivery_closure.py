"""DEV-44 交付收口：QA-43-02 块级状态 + QA-43-05 正式边界测试。"""
from __future__ import annotations

import re
import time
import uuid
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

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
from liveinsight.adapters.db.run_chunk_repository import SqlRunChunkRepository
from liveinsight.adapters.model_fake import FakeModelGateway
from liveinsight.adapters.prompt_loader import PromptLoader
from liveinsight.application.analysis import AnalysisSettings
from liveinsight.application.analysis_pipeline import AnalysisPipeline
from liveinsight.application.evidence_service import EvidenceService
from liveinsight.application.qa import QAAppService
from liveinsight.config import Settings
from liveinsight.domain.models import CommentEvent, ImportBatch, Session
from tests.conftest import make_settings

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture()
def app_client(tmp_path):
    from liveinsight.app import create_app

    app = create_app(make_settings(tmp_path))
    client = TestClient(app, raise_server_exceptions=False)
    return app, client


def _mk_session(engine, name: str, *, platform: str = "douyin", updated_at: float) -> str:
    sid = f"ses_{uuid.uuid4().hex[:10]}"
    SqlSessionRepository(engine).create(Session(
        session_id=sid, name=name, platform=platform,
        created_at=updated_at, updated_at=updated_at,
    ))
    return sid


def _seed_comments(engine, sid: str, source_type: str) -> None:
    batch_id = f"bat_{uuid.uuid4().hex[:10]}"
    now = time.time()
    SqlImportBatchRepository(engine).create(ImportBatch(
        batch_id=batch_id, session_id=sid, source_type="csv_upload", status="done",
        imported_at=now, total_rows=1, accepted_rows=1, dedup_rows=0,
        rejected_rows=0, file_name="seed.csv",
    ))
    SqlCommentRepository(engine).insert_batch(sid, batch_id, [CommentEvent(
        source="douyin", source_type=source_type, channel_id=f"ch_{sid}",
        author_name="用户1", content=f"{source_type}评论",
        occurred_at=1_733_300_000.0, message_id=f"m_{sid}_1", metadata={},
    )])


class TestHomeAndAnalysisBoundary:
    def test_home_truncates_to_50_and_recognizes_explicit_old_session(self, app_client):
        app, c = app_client
        engine = app.state.engine
        ids = [
            _mk_session(engine, f"场次{i:02d}", updated_at=1_000_000.0 + i)
            for i in range(60)
        ]
        html = c.get("/").text
        rows = re.findall(r'data-session-row="([^"]+)"', html)
        assert len(rows) == 50, "首页默认最多展示 50 个场次"
        assert set(rows) == set(ids[10:]), "按 updated_at 倒序保留最新 50 个场次"
        assert ids[0] not in rows

        old_html = c.get(f"/?session_id={ids[0]}").text
        assert f'data-session-id="{ids[0]}"' in old_html
        assert f'data-session-row="{ids[0]}"' not in old_html
        assert len(re.findall(r'data-session-row="([^"]+)"', old_html)) == 50

    def test_analysis_compensates_explicit_current_session_excluded_by_filter(self, app_client):
        app, c = app_client
        engine = app.state.engine
        s_upload = _mk_session(engine, "上传场", updated_at=2_000_002.0)
        s_live = _mk_session(engine, "直播场", updated_at=2_000_001.0)
        _seed_comments(engine, s_upload, "csv_upload")
        _seed_comments(engine, s_live, "live_comment")

        r = c.get(f"/analysis?session_id={s_upload}&data_type=live")
        assert r.status_code == 200, r.text[:300]
        html = r.text
        assert "（当前场次，不符合筛选）" in html
        assert re.search(
            rf'<option value="{re.escape(s_upload)}"[^>]*selected[^>]*>[^<]*当前场次，不符合筛选',
            html,
        )
        assert f'value="{s_live}"' in html

    def test_empty_database_pages_keep_empty_copy(self, app_client):
        _app, c = app_client
        home = c.get("/")
        analysis = c.get("/analysis")
        compare = c.get("/compare")
        data = c.get("/data")
        for resp in (home, analysis, compare, data):
            assert resp.status_code == 200
        assert "还没有场次" in home.text
        assert "还没有场次" in analysis.text
        assert "暂无可对比的房间" in compare.text
        assert "还没有场次" in data.text


class _FakeCommentRepository:
    def __init__(self, count: int = 69) -> None:
        base = time.time() - 3600 * 24
        self._comments = [{
            "comment_id": f"c{i + 1:06d}",
            "session_id": "SessQA44",
            "author_name_masked": f"用户{i % 5}",
            "content": f"评论内容 {i + 1}",
            "occurred_at": base + i * 30,
            "message_id": f"msg_{i + 1}",
            "channel_id": "chan_QA44",
            "author_id": f"u{i % 5}",
            "source": "mock",
            "source_type": "mock",
        } for i in range(count)]
        self._from_at = base
        self._to_at = base + count * 30 + 60

    def count_range(self, session_id, from_at, to_at) -> int:
        return len(self._comments)

    def fetch_range(self, session_id, from_at, to_at) -> list[dict]:
        return list(self._comments)

    @property
    def session_id(self) -> str:
        return "SessQA44"


class TestQAPartialChunkFailure:
    def test_chunk3_fail_keeps_successful_qa_chunks(self):
        engine = sa.create_engine("sqlite:///:memory:")
        dbm.metadata.create_all(engine)
        run_repo = SqlRunRepository(engine)
        run_chunk_repo = SqlRunChunkRepository(engine)
        snapshot_repo = SqlSnapshotRepository(engine)
        conclusion_repo = SqlConclusionRepository(engine)
        citation_repo = SqlCitationRepository(engine)
        comments = _FakeCommentRepository(count=69)
        fixture = ROOT / "tests" / "fixtures" / "golden" / "fake_chunk3_fail.json"
        settings = Settings(
            project_root=ROOT,
            analysis_chunk_target=14,
            analysis_chunk_cap=1200,
            analysis_chunk_max_count=20,
            analysis_map_concurrency=1,
        )
        pipeline = AnalysisPipeline(
            model_gateway=FakeModelGateway(fixtures_path=fixture),
            settings=settings,
            prompt_loader=PromptLoader(ROOT),
        )
        svc = QAAppService(
            run_repo=run_repo,
            snapshot_repo=snapshot_repo,
            comment_repo=comments,
            run_chunk_repo=run_chunk_repo,
            conclusion_repo=conclusion_repo,
            citation_repo=citation_repo,
            pipeline=pipeline,
            evidence_svc=EvidenceService(),
            settings=AnalysisSettings(
                max_range_comments=5000, chunk_target=14, chunk_cap=1200, chunk_max=20,
            ),
        )
        question = "这个价格是多少？"
        rid = svc.submit_qa(
            session_id=comments.session_id,
            from_at=comments._from_at,
            to_at=comments._to_at,
            question=question,
        )
        run = svc.execute_run(rid, question=question)
        assert run.status == "failed"
        assert run.error_kind == "MAP_CHUNK_FAILED"
        with engine.connect() as conn:
            rows = conn.execute(sa.text(
                "select chunk_no, status, error_kind from run_chunks "
                "where run_id = :rid order by chunk_no"
            ), {"rid": rid}).all()
        by_no = {int(r[0]): (r[1], r[2]) for r in rows}
        assert {n: by_no[n][0] for n in range(1, 6)} == {
            1: "succeeded", 2: "succeeded", 3: "failed",
            4: "succeeded", 5: "succeeded",
        }
        assert [by_no[n][1] for n in (1, 2, 4, 5)] == [None] * 4
        assert by_no[3][1] == "MODEL_UNKNOWN_ERROR"
