"""DEV-42 T5：清理脚本单元/临时 SQLite 集成测试。

覆盖 A-42-25～32：
  - 候选清单只读、疑似标签提示、manifest 模板
  - manifest 空/缺字段/未知/重复/通配/all 拒绝（退出 1，不备份不删库）
  - dry-run 输出 preview/report 文件且 DB 哈希不变（退出 0）
  - --execute 生成备份+SHA256、仅删白名单、级联子表与 compare 孤儿、审计 completed、报告无敏感内容
  - 备份失败退出 3 且零删除；单场失败继续其余、报告标注、退出 2
  - 无新增删除页面/API 入口
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sqlite3
import subprocess
import time
from pathlib import Path

import pytest
import sqlalchemy as sa

from liveinsight.adapters.db import models as dbm

ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = ROOT / "scripts" / "cleanup_test_sessions.py"


def _load_script():
    spec = importlib.util.spec_from_file_location("cleanup_test_sessions", SCRIPT_PATH)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


cleanup = _load_script()


# ======================================================================== fixtures / seed

def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


@pytest.fixture()
def project_root(tmp_path):
    root = tmp_path / "proj"
    (root / "data" / "logs").mkdir(parents=True)
    (root / "backup").mkdir(parents=True)
    (root / "data" / "reports").mkdir(parents=True)
    engine = sa.create_engine(f"sqlite:///{(root / 'data' / 'liveinsight.db').as_posix()}")
    dbm.metadata.create_all(engine)
    engine.dispose()
    yield root


def _connect_db(root: Path) -> sa.Engine:
    return sa.create_engine(f"sqlite:///{(root / 'data' / 'liveinsight.db').as_posix()}")


def _table_count(root: Path, table) -> int:
    e = _connect_db(root)
    try:
        with e.connect() as conn:
            return conn.execute(sa.select(sa.func.count()).select_from(table)).scalar_one()
    finally:
        e.dispose()


def _seed_session(
    root: Path,
    sid: str,
    *,
    name: str,
    room_id: str | None,
    with_data: bool = True,
    shared_compare_with: str | None = None,
    content_marker: str = "敏感评论正文ABC",
) -> Path | None:
    """造一个场次及可选完整子表/compare 链/报告文件；返回报告文件路径（无则 None）。"""
    engine = _connect_db(root)
    now = time.time()
    report_path: Path | None = None
    try:
        with engine.begin() as conn:
            conn.execute(dbm.sessions.insert().values(
                session_id=sid, name=name, platform="bilibili", room_id=room_id,
                created_at=now, updated_at=now, started_at=now - 3600,
                visibility="shared", share_token=f"token_{sid}_SECRET",
            ))
            if not with_data:
                return None

            batch_id = f"imp_{sid}"
            conn.execute(dbm.import_batches.insert().values(
                batch_id=batch_id, session_id=sid, source_type="csv_upload",
                file_name="data.csv", file_sha256="f" * 64,
                total_rows=2, accepted_rows=2, rejected_rows=0, dedup_rows=0,
                status="done", imported_at=now,
            ))
            conn.execute(dbm.import_rejections.insert().values(
                batch_id=batch_id, row_no=1, reason_code="BAD_FIELD",
                field="content", raw_excerpt_masked="***",
            ))
            for i in range(2):
                conn.execute(dbm.comments.insert().values(
                    comment_id=f"c_{sid}_{i}", session_id=sid, batch_id=batch_id,
                    source="upload", source_type="csv_upload", channel_id="room",
                    message_id=f"m_{sid}_{i}", author_id=f"u{i}",
                    author_name=f"用户{i}", author_name_masked=f"用*{i}",
                    content=f"{content_marker}-{i}", content_norm=f"{content_marker}-{i}",
                    occurred_at=now + i, dedup_key=f"dk_{sid}_{i}", created_at=now,
                ))

            run_id = f"run_{sid}"
            snap_id = f"snap_{sid}"
            conn.execute(dbm.runs.insert().values(
                run_id=run_id, session_id=sid, run_type="theme_analysis",
                status="succeeded", started_at=now, finished_at=now + 1,
                prompt_id="prompt_theme", prompt_version="v1",
                model_id="fake", snapshot_id=snap_id,
            ))
            conn.execute(dbm.run_chunks.insert().values(
                run_chunk_id=f"rc_{sid}", run_id=run_id, chunk_no=1,
                from_at=0, to_at=100, comment_count=2, status="done", attempts=1,
            ))
            conn.execute(dbm.snapshots.insert().values(
                snapshot_id=snap_id, session_id=sid, run_id=run_id,
                total_in_range=2, analyzed_count=2, truncated=0,
                sampling_policy="full", coverage_json="{}",
                payload_sha256="a" * 64, created_at=now,
            ))
            conn.execute(dbm.snapshot_comments.insert().values(
                snapshot_id=snap_id, selection_key="k1", comment_id=f"c_{sid}_0",
                author_name_masked="用*0", content=content_marker,
                occurred_at=now, message_id=f"m_{sid}_0",
            ))
            conclusion_id = f"con_{sid}"
            conn.execute(dbm.conclusions.insert().values(
                conclusion_id=conclusion_id, run_id=run_id, snapshot_id=snap_id,
                type="theme", ordinal=1, title="主题一", summary="摘要",
                salience="high", evidence_status="has_evidence",
                support_status="ok", created_at=now,
            ))
            conn.execute(dbm.citations.insert().values(
                citation_id=f"cit_{sid}", conclusion_id=conclusion_id,
                selection_key="k1", status="valid", checked_at=now,
            ))
            report_path = root / "data" / "reports" / f"{sid}.html"
            report_path.write_text("<html>report</html>", encoding="utf-8")
            conn.execute(dbm.reports.insert().values(
                report_id=f"rep_{sid}", run_id=run_id, snapshot_id=snap_id,
                format="html", file_path=str(report_path), file_sha256="b" * 64,
                data_source_type="db_only", contains_masked_pii=0, created_at=now,
            ))
            conn.execute(dbm.action_items.insert().values(
                item_id=f"ai_{sid}", session_id=sid, title="行动项",
                status="pending", created_at=now, updated_at=now,
            ))
            conn.execute(dbm.hotwords.insert().values(
                hotword_id=f"hw_{sid}", session_id=sid, term="福利",
                frequency=2, rank=1, created_at=now,
            ))
            conn.execute(dbm.recording_gaps.insert().values(
                gap_id=f"gap_{sid}", collector_id="fake", session_id=sid,
                gap_type="DISCONNECTED", started_at=now - 10, ended_at=now,
                reason_detail="test",
            ))
            conn.execute(dbm.session_insights.insert().values(
                insight_id=f"ins_{sid}", session_id=sid, prompt_id="insight",
                prompt_version="v1", model_id="fake", summary="总结", created_at=now,
            ))
            conn.execute(dbm.radar_snapshots.insert().values(
                snapshot_id=f"radar_{sid}", session_id=sid,
                window_start=now - 300, window_end=now, comment_count=2,
                hotwords_json="[]", created_at=now,
            ))

            # compare 链：仅含本场的 run（删后成为孤儿，应被清理）
            cr_only = f"cr_only_{sid}"
            conn.execute(dbm.compare_runs.insert().values(
                compare_run_id=cr_only, room_id=room_id or sid,
                status="succeeded", started_at=now, created_at=now,
            ))
            conn.execute(dbm.compare_run_inputs.insert().values(
                compare_run_id=cr_only, ordinal=1, session_id=sid,
                session_name=name, theme_run_id=run_id, snapshot_id=snap_id,
            ))
            cc_id = f"cc_only_{sid}"
            conn.execute(dbm.compare_conclusions.insert().values(
                compare_conclusion_id=cc_id, compare_run_id=cr_only,
                ordinal=1, category="theme", label="主题一", summary="摘要",
                evidence_status="has_evidence", created_at=now,
            ))
            conn.execute(dbm.compare_citations.insert().values(
                compare_citation_id=f"ccit_only_{sid}",
                compare_conclusion_id=cc_id, source_session_id=sid,
                selection_key="k1", status="valid", checked_at=now,
            ))

            # 共享 compare run（同时引用本场与另一场；删本场后应保留）
            if shared_compare_with:
                cr_shared = f"cr_shared_{shared_compare_with}"
                exists = conn.execute(
                    sa.select(dbm.compare_runs.c.compare_run_id).where(
                        dbm.compare_runs.c.compare_run_id == cr_shared
                    )
                ).first()
                if not exists:
                    conn.execute(dbm.compare_runs.insert().values(
                        compare_run_id=cr_shared, room_id=room_id or sid,
                        status="succeeded", started_at=now, created_at=now,
                    ))
                conn.execute(dbm.compare_run_inputs.insert().values(
                    compare_run_id=cr_shared, ordinal=1, session_id=sid,
                    session_name=name, theme_run_id=run_id, snapshot_id=snap_id,
                ))
                conn.execute(dbm.compare_run_inputs.insert().values(
                    compare_run_id=cr_shared, ordinal=2, session_id=shared_compare_with,
                    session_name="另一场", theme_run_id=f"run_{shared_compare_with}",
                    snapshot_id=f"snap_{shared_compare_with}",
                ))
                conn.execute(dbm.compare_conclusions.insert().values(
                    compare_conclusion_id=f"cc_shared_{sid}", compare_run_id=cr_shared,
                    ordinal=1, category="theme", label="共享主题", summary="共享摘要",
                    evidence_status="has_evidence", created_at=now,
                ))
                conn.execute(dbm.compare_citations.insert().values(
                    compare_citation_id=f"ccit_shared_{sid}",
                    compare_conclusion_id=f"cc_shared_{sid}", source_session_id=sid,
                    selection_key="k1", status="valid", checked_at=now,
                ))
        return report_path
    finally:
        engine.dispose()


def _write_manifest(root: Path, sessions: list[dict], *, overrides: dict | None = None) -> Path:
    data = {
        "confirmed_by": "产品负责人",
        "confirmed_at": "2026-12-20",
        "reason": "清理开发库测试/演示数据",
        "sessions": sessions,
    }
    if overrides:
        data.update(overrides)
    path = root / "manifest.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _run_dirs(root: Path) -> list[Path]:
    base = root / "backup" / "cleanup-test-data"
    if not base.exists():
        return []
    return [p for p in base.iterdir() if p.is_dir()]


def _latest_report(root: Path) -> tuple[Path, dict]:
    dirs = sorted(_run_dirs(root), key=lambda p: p.stat().st_mtime)
    assert dirs, "未生成清理运行目录"
    run_dir = dirs[-1]
    report = json.loads((run_dir / "cleanup_report.json").read_text(encoding="utf-8"))
    return run_dir, report


# ======================================================================== 候选清单

class TestListCandidates:
    def test_list_candidates_read_only_and_tags(self, project_root):
        root = project_root
        _seed_session(root, "ses_del1", name="QA demo 测试场", room_id="https://live.bilibili.com/123")
        _seed_session(root, "ses_del2", name="回归场次", room_id="room_qa", with_data=False)
        _seed_session(root, "ses_keep", name="真实直播场", room_id="room_real_live")
        db = root / "data" / "liveinsight.db"
        h0 = _sha256(db)

        out = root / "backup" / "cleanup-test-data" / "candidates.md"
        tpl = root / "backup" / "cleanup-test-data" / "manifest.template.json"
        rc = cleanup.main([
            "--project-root", str(root), "--list-candidates",
            "--output", str(out), "--write-manifest", str(tpl),
        ])
        assert rc == 0
        assert _sha256(db) == h0, "候选清单必须只读（DB 文件哈希不变）"
        assert out.exists() and tpl.exists()
        text = out.read_text(encoding="utf-8")
        for sid in ("ses_del1", "ses_del2", "ses_keep"):
            assert sid in text
        assert "疑似标签" in text and "不会自动" in text
        assert "房间像 URL" in text
        assert "无评论" in text
        assert "有成功分析" in text
        assert "https://live.bilibili.com/123" in text
        template = json.loads(tpl.read_text(encoding="utf-8"))
        assert template == {"confirmed_by": "", "confirmed_at": "", "reason": "", "sessions": []}
        assert _table_count(root, dbm.sessions) == 3


# ======================================================================== manifest 校验

class TestManifestValidation:
    @pytest.mark.parametrize(
        "name,writer",
        [
            ("missing_file", lambda root: root / "nope.json"),
            ("invalid_json", lambda root: (root / "manifest.json").write_text("{bad", encoding="utf-8") or root / "manifest.json"),
            ("empty_sessions", lambda root: _write_manifest(root, [])),
            ("empty_confirmed_by", lambda root: _write_manifest(root, [{"session_id": "ses_del1", "reason": "测试"}], overrides={"confirmed_by": ""})),
            ("missing_reason", lambda root: _write_manifest(root, [{"session_id": "ses_del1", "reason": ""}])),
            ("duplicate", lambda root: _write_manifest(root, [
                {"session_id": "ses_del1", "reason": "测试"},
                {"session_id": "ses_del1", "reason": "重复"},
            ])),
            ("top_level_all", lambda root: _write_manifest(root, [{"session_id": "ses_del1", "reason": "测试"}], overrides={"all": True})),
            ("wildcard", lambda root: _write_manifest(root, [{"session_id": "ses_*", "reason": "通配"}])),
            ("unknown_id", lambda root: _write_manifest(root, [{"session_id": "ses_unknown", "reason": "不存在"}])),
        ],
    )
    def test_bad_manifest_rejected_exit_1_no_backup_no_delete(self, project_root, name, writer):
        root = project_root
        _seed_session(root, "ses_del1", name="测试场", room_id="room_1")
        db = root / "data" / "liveinsight.db"
        h0 = _sha256(db)
        manifest_path = writer(root)
        rc = cleanup.main([
            "--project-root", str(root), "--manifest", str(manifest_path), "--execute",
        ])
        assert rc == 1, f"{name} 应退出 1"
        assert _sha256(db) == h0, f"{name} 不应修改数据库"
        assert _table_count(root, dbm.sessions) == 1
        assert _run_dirs(root) == [], f"{name} 不应生成备份运行目录"
        assert _table_count(root, dbm.deletion_audits) == 0


# ======================================================================== 预演

class TestPreview:
    def test_preview_outputs_counts_and_keeps_hash(self, project_root):
        root = project_root
        _seed_session(root, "ses_del1", name="测试一", room_id="room_1")
        _seed_session(root, "ses_del2", name="测试二", room_id="room_2")
        _seed_session(root, "ses_keep", name="保留", room_id="room_real")
        manifest = _write_manifest(root, [
            {"session_id": "ses_del1", "reason": "测试一"},
            {"session_id": "ses_del2", "reason": "测试二"},
        ])
        db = root / "data" / "liveinsight.db"
        h0 = _sha256(db)
        out = root / "backup" / "cleanup-test-data" / "preview.txt"
        rc = cleanup.main([
            "--project-root", str(root), "--manifest", str(manifest), "--output", str(out),
        ])
        assert rc == 0
        assert _sha256(db) == h0, "dry-run 必须不改库"
        assert out.exists()
        text = out.read_text(encoding="utf-8")
        assert "ses_del1" in text and "ses_del2" in text
        assert "comments=2" in text and "import_batches=1" in text
        assert "报告文件 1 个" in text
        assert "ses_keep" not in text.split("白名单场次数")[1] if "白名单场次数" in text else True
        assert _table_count(root, dbm.sessions) == 3
        assert _table_count(root, dbm.deletion_audits) == 0
        assert _run_dirs(root) == []
        assert not list((root / "backup" / "cleanup-test-data").rglob("liveinsight.db"))


# ======================================================================== 执行

class TestExecute:
    def test_execute_deletes_whitelist_with_backup_audit_and_report(self, project_root):
        root = project_root
        rep1 = _seed_session(
            root, "ses_del1", name="测试一", room_id="room_1",
            shared_compare_with="ses_keep", content_marker="敏感评论正文ABC",
        )
        rep2 = _seed_session(root, "ses_del2", name="测试二", room_id="room_2", content_marker="另一条敏感评论DEF")
        rep_keep = _seed_session(root, "ses_keep", name="保留场", room_id="room_real")
        manifest = _write_manifest(root, [
            {"session_id": "ses_del1", "reason": "测试一"},
            {"session_id": "ses_del2", "reason": "测试二"},
        ])

        rc = cleanup.main(["--project-root", str(root), "--manifest", str(manifest), "--execute"])
        assert rc == 0, "全部成功应退出 0"

        # 备份与报告
        run_dir, report = _latest_report(root)
        backup_path = Path(report["backup"]["path"])
        assert backup_path.exists() and backup_path.parent == run_dir
        assert report["backup"]["sha256"] == _sha256(backup_path)
        assert report["backup"]["integrity_check"] == "ok"
        assert (run_dir / "manifest.resolved.json").exists()
        assert (run_dir / "cleanup_report.md").exists()
        # 备份库是删除前状态（3 场）
        bconn = sqlite3.connect(f"file:{backup_path.as_posix()}?mode=ro", uri=True)
        try:
            assert bconn.execute("select count(*) from sessions").fetchone()[0] == 3
            assert bconn.execute("select count(*) from comments").fetchone()[0] == 6
        finally:
            bconn.close()

        # 仅保留非白名单场次
        assert _table_count(root, dbm.sessions) == 1
        e = _connect_db(root)
        try:
            with e.connect() as conn:
                assert conn.execute(sa.select(dbm.sessions.c.session_id)).scalars().all() == ["ses_keep"]
                # 被删场次主链无残留
                for table in (
                    dbm.comments, dbm.import_batches, dbm.runs, dbm.snapshots,
                    dbm.action_items, dbm.hotwords, dbm.recording_gaps,
                    dbm.session_insights, dbm.radar_snapshots, dbm.compare_run_inputs,
                ):
                    for sid in ("ses_del1", "ses_del2"):
                        cnt = conn.execute(
                            sa.select(sa.func.count()).select_from(table).where(table.c.session_id == sid)
                        ).scalar_one()
                        assert cnt == 0, f"{table.name} 仍残留 {sid}"
                assert conn.execute(sa.select(sa.func.count()).select_from(dbm.import_rejections)).scalar_one() == 1
                assert conn.execute(sa.select(sa.func.count()).select_from(dbm.comments)).scalar_one() == 2
                assert conn.execute(sa.select(sa.func.count()).select_from(dbm.runs)).scalar_one() == 1
                assert conn.execute(sa.select(sa.func.count()).select_from(dbm.snapshots)).scalar_one() == 1
                # compare 孤儿链清理；共享 run 与非白名单自己的 run 保留
                cr_ids = set(conn.execute(sa.select(dbm.compare_runs.c.compare_run_id)).scalars().all())
                assert cr_ids == {"cr_shared_ses_keep", "cr_only_ses_keep"}, f"compare_runs 异常：{cr_ids}"
                assert conn.execute(sa.select(sa.func.count()).select_from(dbm.compare_conclusions)).scalar_one() == 2
                assert conn.execute(sa.select(sa.func.count()).select_from(dbm.compare_citations)).scalar_one() == 2
                # 审计
                audits = conn.execute(sa.select(dbm.deletion_audits)).mappings().all()
                assert len(audits) == 2
                assert all(a["scope"] == "session" and a["status"] == "completed" for a in audits)
                assert {a["session_id"] for a in audits} == {"ses_del1", "ses_del2"}
        finally:
            e.dispose()

        # 报告文件删除
        assert rep1 is not None and not rep1.exists()
        assert rep2 is not None and not rep2.exists()
        assert rep_keep is not None and rep_keep.exists()

        # 报告内容与复核
        assert report["exit_code"] == 0 and report["verification_ok"] is True
        assert report["non_whitelist_check"]["unchanged"] is True
        assert all(v["passed"] for v in report["orphan_checks"].values())
        assert report["before"]["session_count"] == 3 and report["after"]["session_count"] == 1
        statuses = {r["session_id"]: r for r in report["results"]}
        assert statuses["ses_del1"]["status"] == "completed"
        assert statuses["ses_del2"]["status"] == "completed"
        assert statuses["ses_del1"]["audit_id"]
        assert report["audits"], "报告应包含审计记录"
        raw_json = (run_dir / "cleanup_report.json").read_text(encoding="utf-8")
        raw_md = (run_dir / "cleanup_report.md").read_text(encoding="utf-8")
        for secret in ("敏感评论正文ABC", "另一条敏感评论DEF", "SECRET"):
            assert secret not in raw_json and secret not in raw_md

    def test_backup_failure_exits_3_no_deletion(self, project_root, monkeypatch):
        root = project_root
        _seed_session(root, "ses_del1", name="测试一", room_id="room_1")
        _seed_session(root, "ses_keep", name="保留", room_id="room_real")
        manifest = _write_manifest(root, [{"session_id": "ses_del1", "reason": "测试一"}])
        db = root / "data" / "liveinsight.db"
        h0 = _sha256(db)

        def _boom(db_path, dest_path):
            raise RuntimeError("simulated backup failure")

        monkeypatch.setattr(cleanup, "backup_database", _boom)
        rc = cleanup.main(["--project-root", str(root), "--manifest", str(manifest), "--execute"])
        assert rc == 3
        assert _sha256(db) == h0
        assert _table_count(root, dbm.sessions) == 2
        assert _table_count(root, dbm.deletion_audits) == 0
        dirs = _run_dirs(root)
        assert len(dirs) == 1
        assert not (dirs[0] / "liveinsight.db").exists()
        assert (dirs[0] / "backup_failed.txt").exists()

    def test_one_session_failure_continues_exit_2_and_reports(self, project_root, monkeypatch):
        root = project_root
        _seed_session(root, "ses_del1", name="测试一", room_id="room_1")
        _seed_session(root, "ses_del2", name="测试二", room_id="room_2")
        _seed_session(root, "ses_keep", name="保留", room_id="room_real")
        manifest = _write_manifest(root, [
            {"session_id": "ses_del1", "reason": "测试一"},
            {"session_id": "ses_del2", "reason": "测试二"},
        ])
        original_build = cleanup.build_data_service

        class _Flaky:
            def __init__(self, real):
                self._real = real

            def execute_delete(self, *args, **kwargs):
                if kwargs.get("session_id") == "ses_del1":
                    raise RuntimeError("simulated failure [parameters: ('隐藏评论内容',)]")
                return self._real.execute_delete(*args, **kwargs)

        def _patched(engine, project_root):
            return _Flaky(original_build(engine, project_root))

        monkeypatch.setattr(cleanup, "build_data_service", _patched)
        rc = cleanup.main(["--project-root", str(root), "--manifest", str(manifest), "--execute"])
        assert rc == 2
        # 失败场次数据保持完整；其余场次已删；非白名单保持
        e = _connect_db(root)
        try:
            with e.connect() as conn:
                sids = set(conn.execute(sa.select(dbm.sessions.c.session_id)).scalars().all())
                assert sids == {"ses_del1", "ses_keep"}
                assert conn.execute(
                    sa.select(sa.func.count()).select_from(dbm.comments).where(dbm.comments.c.session_id == "ses_del1")
                ).scalar_one() == 2
                assert conn.execute(
                    sa.select(sa.func.count()).select_from(dbm.comments).where(dbm.comments.c.session_id == "ses_del2")
                ).scalar_one() == 0
        finally:
            e.dispose()
        run_dir, report = _latest_report(root)
        assert report["exit_code"] == 2 and report["verification_ok"] is False
        results = {r["session_id"]: r for r in report["results"]}
        assert results["ses_del1"]["status"] == "failed"
        assert "simulated failure" in results["ses_del1"]["error"]
        assert "隐藏评论内容" not in results["ses_del1"]["error"]
        assert results["ses_del2"]["status"] == "completed"
        assert report["failure_summary"]
        raw_json = (run_dir / "cleanup_report.json").read_text(encoding="utf-8")
        assert "隐藏评论内容" not in raw_json


class TestPathBoundary:
    """DEV-43 R-43-04：所有用户路径参数必须位于项目根内（越界退出 1 且零副作用）。"""

    def _make_outside_link(self, root: Path, outside: Path) -> Path:
        link = root / "escape_link"
        if link.exists():
            return link
        try:
            os.symlink(outside, link, target_is_directory=True)
            return link
        except (OSError, NotImplementedError):
            pass
        # Windows 无符号链接权限时用目录联结（junction，无需管理员）
        r = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(outside)],
            capture_output=True, text=True,
        )
        assert r.returncode == 0, f"无法创建符号链接或目录联结：{r.stderr}"
        return link

    def test_resolve_allows_inside_and_rejects_escape(self, project_root, tmp_path):
        root = project_root
        assert cleanup._resolve_under_project(root, "backup/a.txt") == (root / "backup/a.txt").resolve()
        abs_inside = root / "backup" / "nested" / "b.txt"
        assert cleanup._resolve_under_project(root, str(abs_inside)) == abs_inside.resolve()
        assert cleanup._resolve_under_project(root, "backup/../backup/c.txt") == (root / "backup/c.txt").resolve()
        assert cleanup._resolve_under_project(root, str(root)) == root.resolve()
        assert cleanup._resolve_under_project(root, None) is None

        outside = tmp_path / "outside"
        outside.mkdir(exist_ok=True)
        sibling = tmp_path / "proj-evil"
        sibling.mkdir(exist_ok=True)
        bad_values = [
            "../outside/x.txt",
            str(outside / "x.txt"),
            str(sibling / "x.txt"),
        ]
        for bad in bad_values:
            with pytest.raises(cleanup.PathBoundaryError) as ei:
                cleanup._resolve_under_project(root, bad, param="--output")
            assert "必须位于项目根目录内" in str(ei.value)
            assert "--output" in str(ei.value)

        link = self._make_outside_link(root, outside)
        with pytest.raises(cleanup.PathBoundaryError):
            cleanup._resolve_under_project(root, str(link / "escaped.txt"))

    def test_cli_outside_output_and_write_manifest_rejected_no_side_effects(self, project_root, tmp_path, capsys):
        root = project_root
        _seed_session(root, "ses_del1", name="测试场", room_id="room_1")
        db = root / "data" / "liveinsight.db"
        h0 = _sha256(db)
        outside = tmp_path / "outside"
        outside.mkdir(exist_ok=True)
        out = outside / "candidates.md"
        tpl = outside / "manifest.template.json"

        rc = cleanup.main([
            "--project-root", str(root), "--list-candidates",
            "--output", str(out), "--write-manifest", str(tpl),
        ])
        assert rc == 1
        err = capsys.readouterr().err
        assert "必须位于项目根目录内" in err and "--output" in err
        assert not out.exists() and not tpl.exists()
        assert _sha256(db) == h0
        assert not (root / "backup" / "cleanup-test-data" / "candidates.md").exists()

        rc = cleanup.main([
            "--project-root", str(root), "--list-candidates",
            "--write-manifest", str(tpl),
        ])
        assert rc == 1
        err = capsys.readouterr().err
        assert "必须位于项目根目录内" in err and "--write-manifest" in err
        assert not tpl.exists()

    def test_cli_outside_paths_do_not_read_manifest_or_delete(self, project_root, tmp_path, capsys):
        root = project_root
        _seed_session(root, "ses_del1", name="测试场", room_id="room_1")
        db = root / "data" / "liveinsight.db"
        h0 = _sha256(db)
        outside = tmp_path / "outside"
        outside.mkdir(exist_ok=True)

        # 非法 JSON（根内） + 根外 output → 必须先报路径错误，证明未读取 manifest
        bad_inside = root / "bad.json"
        bad_inside.write_text("{bad", encoding="utf-8")
        out = outside / "preview.txt"
        rc = cleanup.main([
            "--project-root", str(root), "--manifest", str(bad_inside), "--output", str(out),
        ])
        assert rc == 1
        err = capsys.readouterr().err
        assert "必须位于项目根目录内" in err and "--output" in err
        assert not out.exists()

        # 根外 manifest（--execute）→ 退出 1、无备份、无删除
        manifest_outside = outside / "manifest.json"
        manifest_outside.write_text("{}", encoding="utf-8")
        rc = cleanup.main([
            "--project-root", str(root), "--manifest", str(manifest_outside), "--execute",
        ])
        assert rc == 1
        err = capsys.readouterr().err
        assert "必须位于项目根目录内" in err and "--manifest" in err
        assert _sha256(db) == h0
        assert _run_dirs(root) == []
        assert _table_count(root, dbm.sessions) == 1


class TestIsolation:
    def test_no_new_delete_ui_or_api_used_by_script(self):
        src = SCRIPT_PATH.read_text(encoding="utf-8")
        assert "/api/v1/data/delete" not in src
        assert "TestClient" not in src and "requests" not in src and "httpx" not in src
        assert 'scope="all"' not in src and "scope='all'" not in src
        assert "--scope" not in src
        # 页面模板不出现清理脚本入口
        for path in (ROOT / "src" / "liveinsight" / "web" / "templates").rglob("*.html"):
            text = path.read_text(encoding="utf-8")
            assert "cleanup_test_sessions" not in text
            assert "清理测试数据" not in text
