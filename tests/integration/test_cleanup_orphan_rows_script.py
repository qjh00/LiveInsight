"""DEV-43 R-43-08：cleanup_orphan_rows.py 全路径测试（只读审计 / 备份 / 单事务删除 / 回滚 / 幂等）"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest
import sqlalchemy as sa

ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = ROOT / "scripts" / "cleanup_orphan_rows.py"

LONG_CONTENT = "这是一条很长的评论原文，包含敏感内容，不应完整出现在审计报告或标准输出中。"


def _load_script():
    spec = importlib.util.spec_from_file_location("cleanup_orphan_rows_dev43", SCRIPT_PATH)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    h.update(p.read_bytes())
    return h.hexdigest()


def _make_project(tmp_path: Path, *, with_outside_violation: bool = False) -> Path:
    import sys
    sys.path.insert(0, str(ROOT / "src"))
    from liveinsight.adapters.db import models as dbm

    root = tmp_path / "proj"
    (root / "data").mkdir(parents=True)
    db = root / "data" / "liveinsight.db"
    engine = sa.create_engine(f"sqlite:///{db.as_posix()}")
    dbm.metadata.create_all(engine)
    engine.dispose()

    conn = sqlite3.connect(str(db))
    try:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute(
            "insert into sessions(session_id,name,platform,created_at,updated_at) "
            "values('sess_ok','正常场','douyin',1,1)"
        )
        conn.execute(
            "insert into import_batches(batch_id,session_id,source_type,status,imported_at) "
            "values('bat_ok','sess_ok','csv_upload','done',1)"
        )
        conn.execute(
            "insert into comments(comment_id,session_id,batch_id,source,source_type,channel_id,"
            "author_name,author_name_masked,content,content_norm,occurred_at,dedup_key,created_at) "
            "values('com_ok','sess_ok','bat_ok','upload','csv_upload','ch','u','u*','正常评论','正常评论',1,'dk_ok',1)"
        )
        conn.execute(
            "insert into runs(run_id,session_id,run_type,status,started_at) "
            "values('run_ok','sess_ok','theme_analysis','succeeded',1)"
        )
        conn.execute(
            "insert into run_chunks(run_chunk_id,run_id,chunk_no,from_at,to_at,comment_count,status) "
            "values('rc_ok','run_ok',1,0,10,1,'succeeded')"
        )
        conn.execute(
            "insert into run_chunks(run_chunk_id,run_id,chunk_no,from_at,to_at,comment_count,status,attempts) "
            "values('rc_orphan_1','run_missing_1',1,0,10,1,'failed',2)"
        )
        conn.execute(
            "insert into run_chunks(run_chunk_id,run_id,chunk_no,from_at,to_at,comment_count,status,attempts) "
            "values('rc_orphan_2','run_missing_2',2,10,20,1,'succeeded',1)"
        )
        conn.execute(
            "insert into snapshots(snapshot_id,session_id,run_id,from_at,to_at,total_in_range,"
            "analyzed_count,truncated,sampling_policy,coverage_json,payload_sha256,created_at) "
            "values('snap_ok','sess_ok','run_ok',0,10,1,1,0,'all','{}','sha',1)"
        )
        conn.execute(
            "insert into snapshot_comments(snapshot_id,selection_key,comment_id,author_name_masked,"
            "content,occurred_at,message_id) values('snap_ok','c000001','com_ok','u*','正常',1,'m_ok')"
        )
        for snap_id in ("snap_orphan_1", "snap_orphan_2"):
            for key in ("c000001", "c000002"):
                conn.execute(
                    "insert into snapshot_comments(snapshot_id,selection_key,comment_id,"
                    "author_name_masked,content,occurred_at,message_id) "
                    "values(?,?,'com_x','用*',?,1,'m_x')",
                    (snap_id, key, LONG_CONTENT),
                )
        if with_outside_violation:
            conn.execute(
                "insert into import_batches(batch_id,session_id,source_type,status,imported_at) "
                "values('bat_orphan','sess_missing','csv_upload','done',1)"
            )
        conn.commit()
    finally:
        conn.close()
    return root


def _count(db: Path, table: str) -> int:
    conn = sqlite3.connect(str(db))
    try:
        return conn.execute(f"select count(*) from {table}").fetchone()[0]
    finally:
        conn.close()


class TestDryRunAudit:
    def test_dry_run_readonly_counts_and_no_content_leak(self, tmp_path, capsys):
        script = _load_script()
        root = _make_project(tmp_path)
        db = root / "data" / "liveinsight.db"
        h0 = _sha(db)
        out = root / "backup" / "audit.json"
        rc = script.main(["--project-root", str(root), "--output", str(out)])
        assert rc == 0
        stdout = capsys.readouterr().out
        assert "run_chunks 孤儿行数：2" in stdout
        assert "snapshot_comments 孤儿行数：4" in stdout
        assert "rc_orphan_1" in stdout and "snap_orphan_2" in stdout
        assert "不应完整出现在审计报告或标准输出中" not in stdout
        assert _sha(db) == h0
        assert not (root / "backup" / "cleanup-orphans").exists()
        data = json.loads(out.read_text(encoding="utf-8"))
        assert data["db_unchanged"] is True
        assert data["integrity_check"] == "ok"
        assert data["foreign_key_violation_count"] == 6
        assert data["whitelist"]["run_chunks_missing_run"]["count"] == 2
        assert data["whitelist"]["snapshot_comments_missing_snapshot"]["count"] == 4
        assert data["whitelist_total_rows"] == 6
        assert data["outside_whitelist_violations"] == []
        # 内容摘要 ≤20 字符 + …
        preview = data["whitelist"]["snapshot_comments_missing_snapshot"]["summaries"][0]["content_preview"]
        assert preview.startswith(LONG_CONTENT[:20]) and len(preview) <= 21
        assert LONG_CONTENT not in json.dumps(data, ensure_ascii=False)

    def test_dry_run_markdown_output_and_outside_rejected(self, tmp_path, capsys):
        script = _load_script()
        root = _make_project(tmp_path)
        md = root / "backup" / "audit.md"
        assert script.main(["--project-root", str(root), "--output", str(md)]) == 0
        text = md.read_text(encoding="utf-8")
        assert "白名单合计：**6** 行" in text
        assert "snapshot_comments" in text

        outside = tmp_path / "outside.json"
        rc = script.main(["--project-root", str(root), "--output", str(outside)])
        assert rc == 1
        assert "必须位于项目根目录内" in capsys.readouterr().err
        assert not outside.exists()

    def test_missing_db_and_execute_with_output(self, tmp_path, capsys):
        script = _load_script()
        root = _make_project(tmp_path)
        rc = script.main(["--project-root", str(root), "--execute", "--output", "x.json"])
        assert rc == 1
        assert "--execute" in capsys.readouterr().err
        (root / "data" / "liveinsight.db").unlink()
        assert script.main(["--project-root", str(root)]) == 1
        assert "数据库不存在" in capsys.readouterr().err


class TestExecute:
    def test_execute_backup_dump_delete_verify_and_idempotent(self, tmp_path, capsys):
        script = _load_script()
        root = _make_project(tmp_path)
        db = root / "data" / "liveinsight.db"
        before_counts = {t: _count(db, t) for t in (
            "sessions", "import_batches", "comments", "runs", "run_chunks",
            "snapshots", "snapshot_comments", "conclusions",
        )}
        h_before = _sha(db)
        rc = script.main(["--project-root", str(root), "--execute"])
        assert rc == 0, capsys.readouterr().err

        runs_dir = root / "backup" / "cleanup-orphans"
        run_dirs = sorted(p for p in runs_dir.iterdir() if p.is_dir())
        assert len(run_dirs) == 1
        rdir = run_dirs[0]
        backup = rdir / "liveinsight.db"
        assert backup.exists()
        conn = sqlite3.connect(str(backup))
        try:
            assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert conn.execute("select count(*) from run_chunks where run_chunk_id like 'rc_orphan%'").fetchone()[0] == 2
        finally:
            conn.close()

        dump = json.loads((rdir / "orphans_dump.json").read_text(encoding="utf-8"))
        assert dump["tables"]["run_chunks"]["row_count"] == 2
        assert dump["tables"]["snapshot_comments"]["row_count"] == 4
        assert dump["tables"]["snapshot_comments"]["rows"][0]["content"] == LONG_CONTENT
        assert set(dump["tables"]["run_chunks"]["rows"][0].keys()) >= {
            "run_chunk_id", "run_id", "chunk_no", "from_at", "to_at", "comment_count",
            "status", "attempts", "error_kind", "started_at", "finished_at",
        }

        report = json.loads((rdir / "cleanup_report.json").read_text(encoding="utf-8"))
        assert report["exit_code"] == 0
        assert report["db_sha256_before"] == h_before
        assert report["db_sha256_after"] == _sha(db)
        assert report["backup_sha256"] == _sha(backup)
        assert report["backup_integrity_check"] == "ok"
        assert report["orphans_dump_rows"] == 6
        assert report["deleted"]["run_chunks"]["deleted"] == 2
        assert report["deleted"]["snapshot_comments"]["deleted"] == 4
        assert report["deleted_total_rows"] == 6
        assert report["foreign_key_violations_before"] == 6
        assert report["foreign_key_violations_after"] == 0
        assert report["integrity_check_after"] == "ok"
        assert report["table_counts_after"]["run_chunks"] == before_counts["run_chunks"] - 2
        assert report["table_counts_after"]["snapshot_comments"] == before_counts["snapshot_comments"] - 4
        for t in ("sessions", "import_batches", "comments", "runs", "snapshots", "conclusions"):
            assert report["table_counts_after"][t] == before_counts[t]
            assert _count(db, t) == before_counts[t]
        assert (rdir / "cleanup_report.md").exists()
        assert "run_chunks" in (rdir / "cleanup_report.md").read_text(encoding="utf-8")
        # 审计标准输出不打印完整原文
        assert LONG_CONTENT not in capsys.readouterr().out

        conn = sqlite3.connect(str(db))
        try:
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
            assert conn.execute("select count(*) from run_chunks where run_chunk_id='rc_ok'").fetchone()[0] == 1
            assert conn.execute("select count(*) from snapshot_comments where snapshot_id='snap_ok'").fetchone()[0] == 1
        finally:
            conn.close()

        # 幂等：第二次 --execute 无需处理，无新备份
        h_after = _sha(db)
        rc2 = script.main(["--project-root", str(root), "--execute"])
        assert rc2 == 0
        assert "无需处理" in capsys.readouterr().out
        assert sorted(p for p in runs_dir.iterdir() if p.is_dir()) == run_dirs
        assert _sha(db) == h_after

    def test_execute_without_orphans_no_backup_dir(self, tmp_path, capsys):
        script = _load_script()
        root = _make_project(tmp_path)
        db = root / "data" / "liveinsight.db"
        conn = sqlite3.connect(str(db))
        conn.execute("delete from run_chunks where run_chunk_id like 'rc_orphan%'")
        conn.execute("delete from snapshot_comments where snapshot_id like 'snap_orphan%'")
        conn.commit()
        conn.close()
        h0 = _sha(db)
        assert script.main(["--project-root", str(root), "--execute"]) == 0
        assert "无需处理" in capsys.readouterr().out
        assert not (root / "backup" / "cleanup-orphans").exists()
        assert _sha(db) == h0

    def test_backup_failure_exit_3_zero_deletion(self, tmp_path, capsys, monkeypatch):
        script = _load_script()
        root = _make_project(tmp_path)
        db = root / "data" / "liveinsight.db"
        h0 = _sha(db)
        monkeypatch.setattr(script, "_do_backup", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("disk full")))
        rc = script.main(["--project-root", str(root), "--execute"])
        assert rc == 3
        assert "备份失败" in capsys.readouterr().err
        assert _sha(db) == h0
        assert _count(db, "run_chunks") == 3
        assert _count(db, "snapshot_comments") == 5

    def test_concurrent_orphan_insert_between_audit_and_tx_rolls_back_exit_2(
        self, tmp_path, capsys, monkeypatch
    ):
        script = _load_script()
        root = _make_project(tmp_path)
        db = root / "data" / "liveinsight.db"
        orig_backup = script._do_backup

        def backup_then_insert(db_path, backup_path):
            orig_backup(db_path, backup_path)
            conn = sqlite3.connect(str(db))
            try:
                conn.execute(
                    "insert into run_chunks(run_chunk_id,run_id,chunk_no,from_at,to_at,"
                    "comment_count,status,attempts) "
                    "values('rc_orphan_race','run_missing_race',3,20,30,1,'failed',1)"
                )
                conn.commit()
            finally:
                conn.close()

        monkeypatch.setattr(script, "_do_backup", backup_then_insert)
        rc = script.main(["--project-root", str(root), "--execute"])
        assert rc == 2
        err = capsys.readouterr().err
        assert "事务内" in err and "不一致" in err and "已回滚" in err
        # 并发插入的孤儿与原有 2+4 孤儿均保留，未发生部分删除
        assert _count(db, "run_chunks") == 4
        assert _count(db, "snapshot_comments") == 5
        conn = sqlite3.connect(str(db))
        try:
            assert len(conn.execute("PRAGMA foreign_key_check").fetchall()) == 7
        finally:
            conn.close()
        run_dirs = list((root / "backup" / "cleanup-orphans").iterdir())
        assert all(not (d / "cleanup_report.json").exists() for d in run_dirs)

    def test_verify_failure_rolls_back_exit_2(self, tmp_path, capsys, monkeypatch):
        script = _load_script()
        root = _make_project(tmp_path)
        db = root / "data" / "liveinsight.db"
        h0 = _sha(db)
        before_chunks = _count(db, "run_chunks")
        before_sc = _count(db, "snapshot_comments")

        def boom(*a, **k):
            raise script.OrphanError("模拟复核失败", 2)

        monkeypatch.setattr(script, "_verify_post_delete", boom)
        rc = script.main(["--project-root", str(root), "--execute"])
        assert rc == 2
        assert "已回滚" in capsys.readouterr().err
        assert _sha(db) == h0
        assert _count(db, "run_chunks") == before_chunks
        assert _count(db, "snapshot_comments") == before_sc
        conn = sqlite3.connect(str(db))
        try:
            assert len(conn.execute("PRAGMA foreign_key_check").fetchall()) == 6
        finally:
            conn.close()
        run_dirs = list((root / "backup" / "cleanup-orphans").iterdir())
        assert all(not (d / "cleanup_report.json").exists() for d in run_dirs)

    def test_outside_whitelist_violation_refuses_execute(self, tmp_path, capsys):
        script = _load_script()
        root = _make_project(tmp_path, with_outside_violation=True)
        db = root / "data" / "liveinsight.db"
        h0 = _sha(db)
        assert script.main(["--project-root", str(root), "--execute"]) == 1
        err = capsys.readouterr().err
        assert "白名单外" in err and "拒绝执行" in err
        assert _sha(db) == h0
        assert not (root / "backup" / "cleanup-orphans").exists()
        # dry-run 明确标注
        out = root / "backup" / "audit.json"
        assert script.main(["--project-root", str(root), "--output", str(out)]) == 0
        data = json.loads(out.read_text(encoding="utf-8"))
        assert data["outside_whitelist_violations"], data
        names = {(v["table"], v["parent_table"]) for v in data["outside_whitelist_violations"]}
        assert ("import_batches", "sessions") in names
