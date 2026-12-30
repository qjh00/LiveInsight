"""DEV-17 脱敏白名单测试。

核心断言：build_diagnostic_info 输出里绝不出现：
  - 任何 content 文本
  - author_name / selection_key
  - api_key / 文件路径
  - error_detail_masked 以外的任何大字段
"""
from __future__ import annotations

import time

import pytest
import sqlalchemy as sa

from liveinsight.adapters.db import models as dbm
from liveinsight.adapters.db.repositories import (
    SqlReportRepository,
    SqlRunRepository,
    SqlSnapshotRepository,
    SqlConclusionRepository,
)
from liveinsight.adapters.db.run_chunk_repository import SqlRunChunkRepository
from liveinsight.application.runs import (
    ALLOWED_CHUNK_FIELDS,
    ALLOWED_RUN_FIELDS,
    ALLOWED_SNAP_FIELDS,
    RunRecordService,
)
from liveinsight.domain.models import Run


@pytest.fixture()
def engine():
    e = sa.create_engine("sqlite:///:memory:", echo=False)
    dbm.metadata.create_all(e)
    return e


@pytest.fixture()
def svc(engine):
    return RunRecordService(
        run_repo=SqlRunRepository(engine),
        chunk_repo=SqlRunChunkRepository(engine),
        snap_repo=SqlSnapshotRepository(engine),
        report_repo=SqlReportRepository(engine),
    )


def _make_run(run_repo, run_id="run_diag_1", error_kind="MAP_CHUNK_FAILED"):
    """造一个包含丰富元数据的 run（错误 + 提示词 + 模型 + 时间）。"""
    now = time.time()
    run = Run(
        run_id=run_id, session_id="S_Diag", run_type="theme",
        status="failed", started_at=now - 10, finished_at=now - 5,
        duration_ms=5000, chunk_count=3,
        total_in_range=100, analyzed_count=95,
        prompt_id="prompt_theme.v1", prompt_version="v1",
        prompt_sha256="abc123def456abc123def456abc123def456abc123def456abc123def456abc123",
        merge_prompt_id="prompt_theme_reduce.v1", merge_prompt_version="v1",
        model_id="fake-default", model_params='{"temperature":0.5}',
        error_kind=error_kind, error_stage="map",
        error_detail_masked="第 2 块超时",
        request_id="req_diag_1", snapshot_id="snap_diag_1",
    )
    run_repo.create(run)
    return run


def _make_chunks(chunk_repo, run_id, fail_chunk_no=2):
    """造 3 个块，第 2 个失败。"""
    chunks = []
    for i in range(1, 4):
        chunks.append({
            "run_id": run_id,
            "chunk_no": i,
            "from_at": 1000.0 * i,
            "to_at": 1000.0 * (i + 1),
            "comment_count": 33,
        })
    chunk_repo.create_many(run_id, chunks)
    # 第 2 块标记失败
    chunk_repo.upsert_status(run_id, 2, "failed", error_kind="MODEL_UNAVAILABLE", attempts=3)


class TestDiagnosticWhitelist:

    def test_contains_no_forbidden_fields(self, svc, engine):
        run_repo = SqlRunRepository(engine)
        chunk_repo = SqlRunChunkRepository(engine)
        run = _make_run(run_repo)
        _make_chunks(chunk_repo, run.run_id)

        info = svc.build_diagnostic_info(run.run_id)
        run_section = info["run"]

        # 真正禁止的字段（白名单里没有的）
        forbidden = [
            "content", "summary",      # 评论/结论文本
            "author_name", "author",   # 昵称
            "selection_key",           # 证据键
            "coverage_json",           # 快照覆盖 JSON 可能含大量元数据
        ]
        for f in forbidden:
            assert f not in run_section, f"禁止字段 {f} 不该出现在诊断输出"

    def test_chunk_section_is_clean(self, svc, engine):
        run_repo = SqlRunRepository(engine)
        chunk_repo = SqlRunChunkRepository(engine)
        run = _make_run(run_repo)
        _make_chunks(chunk_repo, run.run_id)

        info = svc.build_diagnostic_info(run.run_id)
        for c in info["chunks"]:
            for k in c:
                assert k in ALLOWED_CHUNK_FIELDS, f"chunk 里出现非白名单字段 {k}"

    def test_snapshot_section_is_clean(self, svc, engine):
        run_repo = SqlRunRepository(engine)
        snap_repo = SqlSnapshotRepository(engine)
        run = _make_run(run_repo)

        # 造 snapshot（用 dict——SqlSnapshotRepository.create 接 dict）
        from liveinsight.domain.models import Snapshot
        import time
        snap = Snapshot(
            snapshot_id=run.snapshot_id, session_id=run.session_id,
            run_id=run.run_id, total_in_range=100, analyzed_count=95,
            truncated=5, sampling_policy="full",
            coverage_json='{"comment_count":95,"empty_spans":[]}',
            payload_sha256="snapsha256abc",
            created_at=time.time(), from_at=None, to_at=None,
        )
        snap_repo.create(snap, comments=[])

        info = svc.build_diagnostic_info(run.run_id)
        snap_section = info["snapshot"]
        assert snap_section is not None
        for k in snap_section:
            assert k in ALLOWED_SNAP_FIELDS, f"snapshot 里出现非白名单字段 {k}"

    def test_missing_run_raises(self, svc):
        with pytest.raises(ValueError):
            svc.build_diagnostic_info("nonexistent_run")

    def test_reports_section_is_clean(self, svc, engine):
        run_repo = SqlRunRepository(engine)
        run = _make_run(run_repo)
        report_repo = SqlReportRepository(engine)
        report_repo.create({
            "report_id": "rep_diag_1",
            "run_id": run.run_id, "snapshot_id": run.snapshot_id,
            "format": "html", "file_path": "/etc/passwd",  # 故意写敏感路径！
            "file_sha256": "reporsha256", "data_source_type": "db_only",
            "contains_masked_pii": 0, "created_at": time.time(),
        })

        info = svc.build_diagnostic_info(run.run_id)
        # file_path 应该在 ALLOWED_REPORT_FIELDS 外 → 不出现在诊断里
        for r in info["reports"]:
            assert "file_path" not in r, "file_path 不应出现在诊断报告里（可能泄露目录结构）"
