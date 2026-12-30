"""DEV-32 T11：对比报告导出（HTML + Markdown + 原子写 + sha256 幂等）测试。

TDD 先红后绿。
覆盖 UT-32-60~61：
- 成功导出 html / markdown（原子写 + sha256 + compare_runs 列更新）
- 幂等：force=False → 返回已有
- force=True → 覆盖并更新
- 异常：非 succeeded → ValueError；compare_run 不存在 → ValueError
- 验证：文件真实落盘 + sha256 匹配 + HTML/MD 包含四类结论与证据来源
"""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

import pytest
import sqlalchemy as sa

from liveinsight.adapters.db import models as dbm
from liveinsight.adapters.db.compare_repository import SqlCompareRepository
from liveinsight.adapters.db.engine import create_engine
from liveinsight.adapters.db.migrations import upgrade_to_head
from liveinsight.adapters.db.repositories import (
    SqlCitationRepository,
    SqlConclusionRepository,
    SqlRunRepository,
    SqlSessionRepository,
    SqlSnapshotRepository,
)
from liveinsight.adapters.model_fake import FakeModelGateway
from liveinsight.adapters.prompt_loader import PromptLoader
from liveinsight.application.compare import CompareAppService
from liveinsight.application.reports_compare import CompareReportAppService
from liveinsight.application.evidence_service import EvidenceService
from liveinsight.domain.models import Run, Session, Snapshot, SnapshotComment
from tests.conftest import make_settings

PROJECT_ROOT = Path(__file__).resolve().parents[2]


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
def report_svc(tmp_path):
    settings = make_settings(tmp_path)
    upgrade_to_head(settings)
    engine = create_engine(settings)
    # PRAGMA 覆盖（T10 同口径：channel_tasks.run_id 可能存 compare_run_id，避免 FK 拦截）
    sa.event.listen(engine, "connect",
                    lambda dbapi_conn, conn_record: dbapi_conn.execute("PRAGMA foreign_keys=OFF"))

    compare_repo = SqlCompareRepository(engine)
    session_repo = SqlSessionRepository(engine)
    run_repo = SqlRunRepository(engine)
    snap_repo = SqlSnapshotRepository(engine)
    conc_repo = SqlConclusionRepository(engine)
    cit_repo = SqlCitationRepository(engine)
    gw = FakeModelGateway()
    prompt_loader = PromptLoader(PROJECT_ROOT)
    compare_app = CompareAppService(
        compare_repo=compare_repo, session_repo=session_repo, run_repo=run_repo,
        snapshot_repo=snap_repo, conclusion_repo=conc_repo, citation_repo=cit_repo,
        evidence_svc=EvidenceService(), model_gateway=gw, prompt_loader=prompt_loader,
    )

    _seed_theme_session(engine, session_repo, run_repo, snap_repo, conc_repo, cit_repo,
                        "ses_a", "ROOM-X", ["c001", "c002"],
                        [{"label": "尺码", "summary": "问尺码", "valid_keys": ["c001"]}])
    _seed_theme_session(engine, session_repo, run_repo, snap_repo, conc_repo, cit_repo,
                        "ses_b", "ROOM-X", ["c003", "c004"],
                        [{"label": "价格", "summary": "问价格", "valid_keys": ["c003"]}])

    cid = compare_app.submit_compare(["ses_a", "ses_b"])
    compare_app.execute_compare(cid)

    report_svc = CompareReportAppService(
        compare_repo=compare_repo,
        compare_app=compare_app,
        data_dir=settings.data_dir if hasattr(settings, "data_dir") else tmp_path / "data",
    )
    return report_svc, compare_repo, cid


class TestCompareReportExport:
    def test_export_html_成功_原子写_sha256落库(self, report_svc):
        report_svc, compare_repo, cid = report_svc
        result = report_svc.export_compare_report(cid, "html")
        assert result["format"] == "html"
        file_path = Path(result["file_path"])
        assert file_path.exists()
        assert file_path.suffix == ".html"
        content = file_path.read_text(encoding="utf-8")
        assert "尺码" in content and "物流时效" in content  # common + appeared 两类
        assert "ses_a" in content and "ses_b" in content   # 证据来源场次

        # sha256 匹配
        expected_sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
        assert result["file_sha256"] == expected_sha

        # compare_runs 列更新
        crun = compare_repo.get_run(cid)
        assert crun["report_html_path"].endswith(".html")
        assert crun["report_sha256"] == expected_sha

    def test_export_markdown_成功(self, report_svc):
        report_svc, compare_repo, cid = report_svc
        result = report_svc.export_compare_report(cid, "markdown")
        file_path = Path(result["file_path"])
        assert file_path.exists() and file_path.suffix == ".md"
        content = file_path.read_text(encoding="utf-8")
        assert "尺码" in content and "物流时效" in content
        # compare_runs 列更新
        crun = compare_repo.get_run(cid)
        assert crun["report_md_path"].endswith(".md")

    def test_幂等_force_false_返回已有(self, report_svc):
        report_svc, _, cid = report_svc
        r1 = report_svc.export_compare_report(cid, "html")
        r2 = report_svc.export_compare_report(cid, "html")  # force=False 幂等
        assert r2["file_path"] == r1["file_path"]  # 同文件
        # 文件时间戳不变（原子写 rename 只有第一次改）
        mtime1 = Path(r1["file_path"]).stat().st_mtime
        mtime2 = Path(r2["file_path"]).stat().st_mtime
        assert mtime2 == mtime1

    def test_force_true_覆盖(self, report_svc):
        report_svc, _, cid = report_svc
        r1 = report_svc.export_compare_report(cid, "html")
        time.sleep(1.1)  # 确保文件时间戳不同
        r2 = report_svc.export_compare_report(cid, "html", force=True)
        assert r2["file_path"] != r1["file_path"]  # 新文件名（时间戳变了）
        assert Path(r2["file_path"]).exists()
        assert Path(r1["file_path"]).exists()  # 旧文件也在（原子写没删旧，只让 compare_runs 指向新的）

    def test_异常_非succeeded拒绝(self, report_svc):
        report_svc, compare_repo, _ = report_svc
        # 建一个 queued 的 compare_run
        crun_id = compare_repo.create_run({
            "compare_run_id": "cmp_queued_xxx",
            "room_id": "ROOM-X", "status": "queued",
            "started_at": time.time(), "created_at": time.time(),
        })
        with pytest.raises(ValueError, match="succeeded"):
            report_svc.export_compare_report("cmp_queued_xxx", "html")

    def test_异常_不存在拒绝(self, report_svc):
        report_svc, _, _ = report_svc
        with pytest.raises(ValueError):
            report_svc.export_compare_report("cmp_not_exist", "html")
