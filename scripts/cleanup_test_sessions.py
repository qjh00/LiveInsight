"""DEV-42 R-42-05：开发库测试场次清理脚本（一次性本地运维工具）。

模式：
  1) 只读候选清单：
       python scripts/cleanup_test_sessions.py --list-candidates \
           --output backup/cleanup-test-data/candidates.md
       python scripts/cleanup_test_sessions.py --list-candidates \
           --write-manifest backup/cleanup-test-data/manifest.template.json
  2) 预演（默认 dry-run，不删库）：
       python scripts/cleanup_test_sessions.py --manifest backup/cleanup-test-data/manifest.json
  3) 执行（显式 --execute；先强制备份，再逐场复用 DataManagementService 级联删除+审计）：
       python scripts/cleanup_test_sessions.py --manifest backup/cleanup-test-data/manifest.json --execute

退出码：0 全部成功；1 参数/清单校验错误；2 部分失败或复核不通过；3 备份失败。
约束：只接受显式白名单 session_id；拒绝 all / 通配符；不新增页面/API 入口；不执行 VACUUM。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT_DEFAULT = Path(__file__).resolve().parent.parent
_SRC = ROOT_DEFAULT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import sqlalchemy as sa  # noqa: E402

from liveinsight.adapters.db import models as dbm  # noqa: E402
from liveinsight.adapters.db.deletion_repository import SqlDeletionAuditRepository  # noqa: E402
from liveinsight.adapters.db.repositories import (  # noqa: E402
    SqlCitationRepository,
    SqlCommentRepository,
    SqlConclusionRepository,
    SqlImportBatchRepository,
    SqlImportRejectionRepository,
    SqlReportRepository,
    SqlRunRepository,
    SqlSessionRepository,
    SqlSnapshotRepository,
)
from liveinsight.adapters.db.run_chunk_repository import SqlRunChunkRepository  # noqa: E402
from liveinsight.application.data_management import (  # noqa: E402
    BUSINESS_TABLES_ORDERED_FOR_DELETE,
    DataManagementService,
)

SUSPECT_KEYWORDS = ("test", "qa", "demo", "bug", "mock", "测试", "回归", "示例")

SESSION_SCOPED_TABLES = (
    "sessions",
    "comments",
    "import_batches",
    "runs",
    "snapshots",
    "action_items",
    "hotwords",
    "recording_gaps",
    "session_insights",
    "radar_snapshots",
    "compare_run_inputs",
)

_TABLE_NAMES = [t.name for t in BUSINESS_TABLES_ORDERED_FOR_DELETE]
for _extra in ("run_chunks", "deletion_audits"):
    if _extra not in _TABLE_NAMES:
        _TABLE_NAMES.append(_extra)
SNAPSHOT_TABLES = tuple(_TABLE_NAMES)

ORPHAN_QUERIES = {
    "import_rejections_missing_batch": (
        "select count(*) from import_rejections r "
        "left join import_batches b on r.batch_id = b.batch_id "
        "where b.batch_id is null"
    ),
    "conclusions_missing_run": (
        "select count(*) from conclusions c "
        "left join runs r on c.run_id = r.run_id where r.run_id is null"
    ),
    "citations_missing_conclusion": (
        "select count(*) from citations c "
        "left join conclusions k on c.conclusion_id = k.conclusion_id "
        "where k.conclusion_id is null"
    ),
    "reports_missing_run": (
        "select count(*) from reports p "
        "left join runs r on p.run_id = r.run_id where r.run_id is null"
    ),
    "run_chunks_missing_run": (
        "select count(*) from run_chunks rc "
        "left join runs r on rc.run_id = r.run_id where r.run_id is null"
    ),
    "snapshot_comments_missing_snapshot": (
        "select count(*) from snapshot_comments sc "
        "left join snapshots s on sc.snapshot_id = s.snapshot_id "
        "where s.snapshot_id is null"
    ),
    "compare_citations_missing_conclusion": (
        "select count(*) from compare_citations cc "
        "left join compare_conclusions c on cc.compare_conclusion_id = c.compare_conclusion_id "
        "where c.compare_conclusion_id is null"
    ),
    "compare_conclusions_missing_run": (
        "select count(*) from compare_conclusions cc "
        "left join compare_runs cr on cc.compare_run_id = cr.compare_run_id "
        "where cr.compare_run_id is null"
    ),
    "compare_run_inputs_missing_session": (
        "select count(*) from compare_run_inputs i "
        "left join sessions s on i.session_id = s.session_id "
        "where s.session_id is null"
    ),
    "compare_run_inputs_missing_run": (
        "select count(*) from compare_run_inputs i "
        "left join compare_runs cr on i.compare_run_id = cr.compare_run_id "
        "where cr.compare_run_id is null"
    ),
    "compare_runs_without_inputs": (
        "select count(*) from compare_runs cr where not exists ("
        "select 1 from compare_run_inputs i where i.compare_run_id = cr.compare_run_id)"
    ),
}


class ManifestError(Exception):
    """manifest 校验失败（对应退出码 1）。"""

    def __init__(self, errors: list[str]) -> None:
        super().__init__("; ".join(errors))
        self.errors = errors


class PathBoundaryError(ValueError):
    """DEV-43 R-43-04：用户传入路径越出项目根（参数错误，退出码 1）。"""


# ======================================================================== 基础工具

def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _resolve_under_project(
    project_root: Path, value: str | None, *, param: str = ""
) -> Path | None:
    """解析并强制路径位于项目根内（含 .. 与符号链接/目录联结真实目标）。

    strict=False 解析，路径不存在也参与边界判断；越界抛 PathBoundaryError。
    """
    if not value:
        return None
    root = project_root.resolve()
    p = Path(value)
    candidate = p if p.is_absolute() else (root / p)
    resolved = candidate.resolve(strict=False)
    root_s = os.path.normcase(str(root))
    cand_s = os.path.normcase(str(resolved))
    inside = cand_s == root_s or cand_s.startswith(root_s + os.sep)
    if not inside:
        label = f"（参数 {param}）" if param else ""
        raise PathBoundaryError(f"路径必须位于项目根目录内{label}：{value}")
    return resolved


def _ro_connect(db_path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)


def _ro_sa_engine(db_path: Path) -> sa.Engine:
    uri = f"file:{db_path.as_posix()}?mode=ro"

    def _connect():
        return sqlite3.connect(uri, uri=True)

    return sa.create_engine("sqlite://", creator=_connect, poolclass=sa.pool.NullPool)


def _rw_sa_engine(db_path: Path) -> sa.Engine:
    engine = sa.create_engine(f"sqlite:///{db_path.as_posix()}", future=True)

    @sa.event.listens_for(engine, "connect")
    def _set_pragmas(dbapi_connection, _):  # noqa: ANN001
        cur = dbapi_connection.cursor()
        try:
            cur.execute("PRAGMA busy_timeout=5000")
            cur.execute("PRAGMA foreign_keys=ON")
        finally:
            cur.close()

    return engine


def build_data_service(engine: sa.Engine, project_root: Path) -> DataManagementService:
    """按 app.py 同样依赖装配 DataManagementService（复用既有删除/审计逻辑）。"""
    return DataManagementService(
        engine=engine,
        session_repo=SqlSessionRepository(engine),
        comment_repo=SqlCommentRepository(engine),
        batch_repo=SqlImportBatchRepository(engine),
        rejection_repo=SqlImportRejectionRepository(engine),
        run_repo=SqlRunRepository(engine),
        chunk_repo=SqlRunChunkRepository(engine),
        snap_repo=SqlSnapshotRepository(engine),
        conclusion_repo=SqlConclusionRepository(engine),
        citation_repo=SqlCitationRepository(engine),
        report_repo=SqlReportRepository(engine),
        audit_repo=SqlDeletionAuditRepository(engine),
        backup_dir=project_root / "backup",
        log_dir=project_root / "data" / "logs",
    )


def backup_database(db_path: Path, dest_path: Path) -> str:
    """SQLite 在线备份 + integrity_check；返回备份文件 SHA-256。失败抛异常。"""
    src = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    dst = sqlite3.connect(dest_path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    chk = sqlite3.connect(f"file:{dest_path.as_posix()}?mode=ro", uri=True)
    try:
        row = chk.execute("PRAGMA integrity_check").fetchone()
        integrity = row[0] if row else ""
    finally:
        chk.close()
    if str(integrity).lower() != "ok":
        raise RuntimeError(f"备份完整性校验失败: {integrity}")
    return sha256_file(dest_path)


def _mask_error(exc: Exception) -> str:
    msg = f"{type(exc).__name__}: {exc}"
    # SQLAlchemy 错误可能带参数值（可能含评论原文）；截掉 parameters 段并截断
    msg = msg.split("[parameters:")[0]
    msg = re.sub(r"\s+", " ", msg).strip()
    return msg[:300]


# ======================================================================== 候选清单

def _format_created(ts: float | None) -> str:
    if not ts:
        return "-"
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d")
    except (TypeError, ValueError, OSError):
        return "-"


def _suspect_tags(name: str, room_id: str | None, stats: dict) -> list[str]:
    tags: list[str] = []
    if "://" in (room_id or ""):
        tags.append("房间像 URL")
    hay = f"{name or ''} {room_id or ''}".lower()
    if any(k in hay for k in SUSPECT_KEYWORDS):
        tags.append("名称/房间含 test/qa/demo/bug/mock/测试/回归/示例")
    if stats["comments"] == 0:
        tags.append("无评论")
    if stats["theme_success"] > 0:
        tags.append("有成功分析")
    return tags or ["-"]


def _md_cell(value) -> str:
    text = "-" if value is None or value == "" else str(value)
    return text.replace("|", "\\|").replace("\n", " ").replace("\r", " ")


def _query_candidates(db_path: Path) -> list[dict]:
    conn = _ro_connect(db_path)
    try:
        sessions = conn.execute(
            "select session_id, name, platform, room_id, created_at from sessions "
            "order by updated_at desc, session_id"
        ).fetchall()
        rows = []
        for sid, name, platform, room_id, created_at in sessions:
            stats = {
                "comments": conn.execute(
                    "select count(*) from comments where session_id=?", (sid,)
                ).fetchone()[0],
                "import_batches": conn.execute(
                    "select count(*) from import_batches where session_id=?", (sid,)
                ).fetchone()[0],
                "runs": conn.execute(
                    "select count(*) from runs where session_id=?", (sid,)
                ).fetchone()[0],
                "theme_success": conn.execute(
                    "select count(*) from runs where session_id=? and run_type='theme_analysis' "
                    "and status='succeeded'",
                    (sid,),
                ).fetchone()[0],
                "snapshots": conn.execute(
                    "select count(*) from snapshots where session_id=?", (sid,)
                ).fetchone()[0],
            }
            rows.append({
                "session_id": sid,
                "name": name,
                "platform": platform,
                "room_id": room_id,
                "created_at": created_at,
                "stats": stats,
                "tags": _suspect_tags(name, room_id, stats),
            })
        return rows
    finally:
        conn.close()


def _render_candidates_md(rows: list[dict], db_path: Path) -> str:
    lines = [
        "# 开发库测试场次候选清单（只读）",
        "",
        f"- 生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"- 数据库：`{db_path}`",
        f"- 场次总数：{len(rows)}",
        "- **说明：以下“疑似标签”仅供人工判断，脚本不会自动把任何场次加入白名单，也不会自动执行删除。**",
        "- 必须由产品负责人显式填写 manifest（confirmed_by / confirmed_at / reason / sessions）后，先 dry-run 再 --execute。",
        "",
        "| session_id | 名称 | 平台 | room_id | 创建日期 | 评论数 | 批次数 | 运行数 | 主题分析成功数 | 疑似标签 |",
        "|---|---|---|---|---|---:|---:|---:|---:|---|",
    ]
    for row in rows:
        st = row["stats"]
        lines.append(
            "| "
            + " | ".join([
                _md_cell(row["session_id"]),
                _md_cell(row["name"]),
                _md_cell(row["platform"]),
                _md_cell(row["room_id"]),
                _md_cell(_format_created(row["created_at"])),
                str(st["comments"]),
                str(st["import_batches"]),
                str(st["runs"]),
                str(st["theme_success"]),
                _md_cell("；".join(row["tags"])),
            ])
            + " |"
        )
    lines.append("")
    return "\n".join(lines)


def list_candidates(
    project_root: Path,
    output: str | None = None,
    write_manifest: str | None = None,
) -> int:
    # 先解析/校验全部用户路径，再读库与写文件（越界时零副作用）
    out_path = _resolve_under_project(project_root, output, param="--output") or (
        project_root / "backup" / "cleanup-test-data" / "candidates.md"
    )
    mpath = (
        _resolve_under_project(project_root, write_manifest, param="--write-manifest")
        if write_manifest else None
    )
    db_path = project_root / "data" / "liveinsight.db"
    if not db_path.exists():
        print(f"数据库不存在：{db_path}", file=sys.stderr)
        return 1
    hash_before = sha256_file(db_path)
    rows = _query_candidates(db_path)
    md = _render_candidates_md(rows, db_path)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(md, encoding="utf-8")
    print(f"候选清单已写入：{out_path}（场次总数 {len(rows)}，只读）")

    if mpath is not None:
        mpath.parent.mkdir(parents=True, exist_ok=True)
        template = {"confirmed_by": "", "confirmed_at": "", "reason": "", "sessions": []}
        mpath.write_text(
            json.dumps(template, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(f"白名单清单模板已写入：{mpath}（空清单，需产品负责人手工填写）")

    hash_after = sha256_file(db_path)
    if hash_after != hash_before:
        print("错误：只读候选清单前后数据库哈希不一致", file=sys.stderr)
        return 1
    return 0


# ======================================================================== manifest 校验

def load_manifest(project_root: Path, manifest_arg: str) -> tuple[dict, Path]:
    db_path = project_root / "data" / "liveinsight.db"
    mpath = _resolve_under_project(project_root, manifest_arg, param="--manifest")
    errors: list[str] = []
    if mpath is None or not mpath.exists():
        raise ManifestError([f"manifest 不存在：{mpath}"])
    if not db_path.exists():
        raise ManifestError([f"数据库不存在：{db_path}"])
    try:
        data = json.loads(mpath.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ManifestError([f"manifest 不是合法 JSON：{exc}"])

    if not isinstance(data, dict):
        raise ManifestError(["manifest 顶层必须是 JSON 对象"])
    if "all" in data:
        errors.append("禁止出现顶层 all 字段（只接受显式白名单）")
    for key in ("confirmed_by", "confirmed_at", "reason"):
        val = data.get(key)
        if not isinstance(val, str) or not val.strip():
            errors.append(f"{key} 必须是非空字符串")
    sessions = data.get("sessions")
    if not isinstance(sessions, list) or not sessions:
        errors.append("sessions 必须是非空数组")
        sessions = []

    seen: set[str] = set()
    clean_sessions: list[dict] = []
    for idx, item in enumerate(sessions):
        if not isinstance(item, dict):
            errors.append(f"sessions[{idx}] 必须是对象")
            continue
        sid = item.get("session_id")
        reason = item.get("reason")
        if not isinstance(sid, str) or not sid.strip():
            errors.append(f"sessions[{idx}].session_id 必须是非空字符串")
            continue
        sid = sid.strip()
        if not isinstance(reason, str) or not reason.strip():
            errors.append(f"sessions[{idx}]({sid}).reason 必须是非空字符串")
            continue
        if "*" in sid or "all" in sid.lower():
            errors.append(f"sessions[{idx}] 禁止通配符/all：{sid}")
            continue
        if sid in seen:
            errors.append(f"session_id 重复：{sid}")
            continue
        seen.add(sid)
        clean_sessions.append({"session_id": sid, "reason": reason.strip()})

    if errors:
        raise ManifestError(errors)

    # 只读校验每个 session_id 存在
    conn = _ro_connect(db_path)
    try:
        existing = {r[0] for r in conn.execute("select session_id from sessions").fetchall()}
    finally:
        conn.close()
    missing = [item["session_id"] for item in clean_sessions if item["session_id"] not in existing]
    if missing:
        raise ManifestError([f"manifest 含不存在的场次：{', '.join(missing)}"])

    normalized = dict(data)
    normalized["sessions"] = clean_sessions
    return normalized, mpath


# ======================================================================== 快照与复核

def _table_count(conn: sqlite3.Connection, table: str) -> int | None:
    try:
        return conn.execute(f"select count(*) from {table}").fetchone()[0]
    except sqlite3.Error:
        return None


def _session_counts(conn: sqlite3.Connection, sid: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for table in SESSION_SCOPED_TABLES:
        try:
            out[table] = conn.execute(
                f"select count(*) from {table} where session_id = ?", (sid,)
            ).fetchone()[0]
        except sqlite3.Error:
            out[table] = 0
    return out


def _orphan_counts(conn: sqlite3.Connection) -> dict[str, int]:
    out: dict[str, int] = {}
    for name, sql in ORPHAN_QUERIES.items():
        try:
            out[name] = int(conn.execute(sql).fetchone()[0])
        except sqlite3.Error:
            out[name] = 0
    return out


def snapshot_db(db_path: Path, whitelist_ids: list[str]) -> dict:
    conn = _ro_connect(db_path)
    try:
        table_counts = {t: _table_count(conn, t) for t in SNAPSHOT_TABLES}
        all_session_ids = [
            r[0] for r in conn.execute("select session_id from sessions order by session_id").fetchall()
        ]
        whitelist_set = set(whitelist_ids)
        non_whitelist = {
            sid: _session_counts(conn, sid)
            for sid in all_session_ids
            if sid not in whitelist_set
        }
        residuals = {sid: _session_counts(conn, sid) for sid in whitelist_ids}
        return {
            "session_count": len(all_session_ids),
            "session_ids": all_session_ids,
            "table_counts": table_counts,
            "non_whitelist": non_whitelist,
            "residuals": residuals,
            "orphans": _orphan_counts(conn),
        }
    finally:
        conn.close()


def _read_audits(db_path: Path, whitelist_ids: list[str], since_ts: float) -> list[dict]:
    conn = _ro_connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        placeholders = ",".join("?" for _ in whitelist_ids)
        sql = (
            "select delete_id, scope, session_id, counts_json, status, artifact_paths_left, "
            "requested_at, finished_at, error_detail_masked from deletion_audits "
            f"where session_id in ({placeholders}) and requested_at >= ? "
            "order by requested_at"
        )
        rows = conn.execute(sql, [*whitelist_ids, since_ts]).fetchall()
        out = []
        for row in rows:
            d = dict(row)
            for k in ("counts_json", "artifact_paths_left"):
                if isinstance(d.get(k), str) and d[k]:
                    try:
                        d[k] = json.loads(d[k])
                    except json.JSONDecodeError:
                        pass
            out.append(d)
        return out
    finally:
        conn.close()


# ======================================================================== 预演

def _preview_lines(manifest: dict, previews: list[dict], db_path: Path) -> list[str]:
    lines = [
        "清理预演（dry-run，不执行任何删除）",
        f"数据库：{db_path}",
        f"确认人：{manifest['confirmed_by']} · 确认时间：{manifest['confirmed_at']}",
        f"原因：{manifest['reason']}",
        f"白名单场次数：{len(manifest['sessions'])}",
        "",
    ]
    for item, preview in zip(manifest["sessions"], previews):
        counts = preview.get("counts", {})
        counts_text = "，".join(f"{k}={v}" for k, v in counts.items())
        files = preview.get("report_files_to_delete", []) or []
        lines.append(
            f"- {item['session_id']}（{item['reason']}）：总计 {preview.get('total_items', 0)} 条"
            f"（{counts_text}）；报告文件 {len(files)} 个"
        )
        for f in files:
            lines.append(f"    - {f}")
    lines.append("")
    lines.append("说明：以上为 DataManagementService 统计口径（9 张主链表）；实际执行还会级联清理")
    lines.append("action_items/hotwords/recording_gaps/session_insights/radar_snapshots 与 compare 孤儿链。")
    return lines


def run_preview(project_root: Path, manifest_arg: str, output: str | None = None) -> int:
    db_path = project_root / "data" / "liveinsight.db"
    # 先校验输出路径（越界时不读取 manifest、不查库、不写文件）
    try:
        out_path = _resolve_under_project(project_root, output, param="--output")
    except PathBoundaryError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    try:
        manifest, _ = load_manifest(project_root, manifest_arg)
    except PathBoundaryError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except ManifestError as exc:
        for err in exc.errors:
            print(f"manifest 校验失败：{err}", file=sys.stderr)
        return 1

    hash_before = sha256_file(db_path)
    engine = _ro_sa_engine(db_path)
    try:
        svc = build_data_service(engine, project_root)
        previews = []
        for item in manifest["sessions"]:
            sid = item["session_id"]
            try:
                previews.append(svc.preview_delete(scope="session", session_id=sid))
            except Exception as exc:  # noqa: BLE001
                print(f"预演失败（{sid}）：{_mask_error(exc)}", file=sys.stderr)
                return 1
    finally:
        engine.dispose()

    lines = _preview_lines(manifest, previews, db_path)
    text = "\n".join(lines)
    print(text)
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text + "\n", encoding="utf-8")
        print(f"预演结果已写入：{out_path}")

    if sha256_file(db_path) != hash_before:
        print("错误：预演前后数据库哈希不一致", file=sys.stderr)
        return 1
    return 0


# ======================================================================== 执行

def _render_report_md(report: dict) -> str:
    lines = [
        "# 测试场次清理报告",
        "",
        f"- 生成时间：{report['generated_at']}",
        f"- 项目根：`{report['project_root']}`",
        f"- 数据库：`{report['db_path']}`",
        f"- 备份文件：`{report['backup']['path']}`",
        f"- 备份 SHA-256：`{report['backup']['sha256']}`",
        f"- 原库 SHA-256：`{report['backup']['source_sha256']}`",
        f"- 备份完整性：{report['backup']['integrity_check']}",
        f"- 确认人 / 时间：{report['manifest']['confirmed_by']} / {report['manifest']['confirmed_at']}",
        f"- 原因：{report['manifest']['reason']}",
        f"- 退出码：{report['exit_code']}",
        "",
        "## 场次与表计数（前后）",
        "",
        f"- 场次总数：{report['before']['session_count']} → {report['after']['session_count']}",
        "",
        "| 表 | 删除前 | 删除后 |",
        "|---|---:|---:|",
    ]
    for table in report["before"]["table_counts"].keys():
        lines.append(
            f"| {table} | {report['before']['table_counts'].get(table)} | "
            f"{report['after']['table_counts'].get(table)} |"
        )
    lines += [
        "",
        "## 白名单逐场结果",
        "",
        "| session_id | 状态 | 审计 delete_id | 报告文件删除 | 失败/错误 | 残留检查 |",
        "|---|---|---|---|---|---|",
    ]
    for r in report["results"]:
        residual = r.get("residual_counts") or {}
        residual_text = "无残留" if all(v == 0 for v in residual.values()) else "有残留"
        lines.append(
            f"| {r['session_id']} | {r['status']} | {r.get('audit_id') or '-'} | "
            f"{r.get('report_files_deleted', 0)} | {_md_cell(r.get('error') or '-')} | {residual_text} |"
        )
    nw = report["non_whitelist_check"]
    lines += [
        "",
        "## 非白名单场次核对",
        "",
        f"- 核对结果：{'一致' if nw['unchanged'] else '不一致'}（核对场次数 {nw['sessions_checked']}）",
    ]
    for diff in nw.get("diff", []):
        lines.append(f"    - {diff}")
    lines += [
        "",
        "## 孤儿检查（删除前 → 删除后）",
        "",
        "| 检查项 | 删除前 | 删除后 | 新增 | 通过 |",
        "|---|---:|---:|---:|---|",
    ]
    for name, chk in report["orphan_checks"].items():
        lines.append(
            f"| {name} | {chk['before']} | {chk['after']} | {chk['new_orphans']} | "
            f"{'是' if chk['passed'] else '否'} |"
        )
    lines += [
        "",
        "## 审计记录",
        "",
    ]
    for audit in report.get("audits", []):
        lines.append(
            f"- delete_id={audit.get('delete_id')} · session={audit.get('session_id')} · "
            f"scope={audit.get('scope')} · status={audit.get('status')}"
        )
    if not report.get("audits"):
        lines.append("- 无")
    lines += [
        "",
        "## 失败摘要",
        "",
    ]
    if report.get("failure_summary"):
        for item in report["failure_summary"]:
            lines.append(f"- {item}")
    else:
        lines.append("- 无")
    lines += [
        "",
        "## 保留声明（SEC-007）",
        "",
        f"- {report.get('retention_notice', {}).get('message', '')}",
    ]
    for item in report.get("retention_notice", {}).get("items", []):
        lines.append(f"    - {item.get('path')} · {item.get('reason')} · 文件数 {item.get('file_count')}")
    lines.append("")
    return "\n".join(lines)


def run_execute(project_root: Path, manifest_arg: str) -> int:
    db_path = project_root / "data" / "liveinsight.db"
    try:
        manifest, _ = load_manifest(project_root, manifest_arg)
    except PathBoundaryError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except ManifestError as exc:
        for err in exc.errors:
            print(f"manifest 校验失败：{err}", file=sys.stderr)
        return 1

    whitelist_ids = [item["session_id"] for item in manifest["sessions"]]
    backup_root = project_root / "backup" / "cleanup-test-data"
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir = backup_root / stamp
    n = 1
    while run_dir.exists():
        run_dir = backup_root / f"{stamp}-{n}"
        n += 1
    try:
        run_dir.mkdir(parents=True, exist_ok=False)
    except Exception as exc:  # noqa: BLE001
        print(f"备份目录创建失败：{_mask_error(exc)}", file=sys.stderr)
        return 3

    backup_path = run_dir / "liveinsight.db"
    source_sha = sha256_file(db_path)
    try:
        backup_sha = backup_database(db_path, backup_path)
    except Exception as exc:  # noqa: BLE001
        reason = _mask_error(exc)
        try:
            (run_dir / "backup_failed.txt").write_text(reason + "\n", encoding="utf-8")
        except OSError:
            pass
        print(f"备份失败，已中止（未删除任何数据）：{reason}", file=sys.stderr)
        return 3

    started_at = time.time()
    resolved = {
        "confirmed_by": manifest["confirmed_by"],
        "confirmed_at": manifest["confirmed_at"],
        "reason": manifest["reason"],
        "sessions": manifest["sessions"],
        "project_root": str(project_root),
        "db_path": str(db_path),
        "backup_path": str(backup_path),
        "backup_sha256": backup_sha,
        "source_sha256": source_sha,
        "backup_integrity_check": "ok",
        "executed_at": started_at,
    }
    (run_dir / "manifest.resolved.json").write_text(
        json.dumps(resolved, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    before = snapshot_db(db_path, whitelist_ids)
    results: list[dict] = []
    retention_notice: dict = {}
    engine = _rw_sa_engine(db_path)
    try:
        svc = build_data_service(engine, project_root)
        for item in manifest["sessions"]:
            sid = item["session_id"]
            entry = {
                "session_id": sid,
                "reason": item["reason"],
                "status": "failed",
                "audit_id": None,
                "deleted_counts": None,
                "report_files_deleted": 0,
                "report_files_failed": [],
                "error": None,
            }
            try:
                res = svc.execute_delete(scope="session", confirm=True, session_id=sid)
                entry["audit_id"] = res.get("audit_id")
                entry["status"] = res.get("status", "failed")
                entry["deleted_counts"] = res.get("deleted_counts")
                entry["report_files_deleted"] = res.get("report_files_deleted", 0)
                entry["report_files_failed"] = res.get("report_files_failed", []) or []
                retention_notice = res.get("retention_notice", {}) or {}
            except Exception as exc:  # noqa: BLE001
                entry["status"] = "failed"
                entry["error"] = _mask_error(exc)
            results.append(entry)
    finally:
        engine.dispose()

    after = snapshot_db(db_path, whitelist_ids)
    audits = _read_audits(db_path, whitelist_ids, started_at - 1.0)

    # 复核：非白名单场次逐表计数前后完全一致
    nw_before = before["non_whitelist"]
    nw_after = after["non_whitelist"]
    nw_diff: list[str] = []
    for sid in sorted(set(nw_before) | set(nw_after)):
        if nw_before.get(sid) != nw_after.get(sid):
            nw_diff.append(f"{sid}: 前={nw_before.get(sid)} 后={nw_after.get(sid)}")
    non_whitelist_unchanged = not nw_diff

    # 复核：孤儿检查（新增孤儿必须为 0；历史已有孤儿单列并区分）
    orphan_checks: dict[str, dict] = {}
    for name in ORPHAN_QUERIES:
        b = before["orphans"].get(name, 0)
        a = after["orphans"].get(name, 0)
        new = max(0, a - b)
        orphan_checks[name] = {
            "before": b,
            "after": a,
            "new_orphans": new,
            "passed": new == 0,
        }

    # 复核：白名单残留 + 审计
    audit_ids = {a.get("delete_id") for a in audits}
    audit_missing: list[str] = []
    failure_summary: list[str] = []
    for entry in results:
        sid = entry["session_id"]
        residual = after["residuals"].get(sid, {})
        entry["residual_counts"] = residual
        if entry["status"] in ("completed", "partial"):
            if any(v != 0 for v in residual.values()):
                failure_summary.append(f"{sid}: 删除后仍有残留 {residual}")
            if entry.get("audit_id") and entry["audit_id"] not in audit_ids:
                audit_missing.append(sid)
                failure_summary.append(f"{sid}: 未找到对应审计记录")
        if entry["status"] == "partial":
            failure_summary.append(f"{sid}: 报告文件部分删除失败 {entry.get('report_files_failed')}")
        elif entry["status"] == "failed":
            failure_summary.append(f"{sid}: 删除失败（{entry.get('error') or '未知错误'}）")

    residual_ok = True
    for entry in results:
        if entry["status"] in ("completed", "partial"):
            if any(v != 0 for v in (entry.get("residual_counts") or {}).values()):
                residual_ok = False
    orphan_all_passed = all(chk["passed"] for chk in orphan_checks.values())
    all_completed = all(r["status"] == "completed" for r in results)
    verification_ok = (
        all_completed and non_whitelist_unchanged and residual_ok
        and orphan_all_passed and not audit_missing
    )
    exit_code = 0 if verification_ok else 2

    # 若前面没有 retention_notice（全部失败），用只读服务补一份展示
    if not retention_notice:
        ro_engine = _ro_sa_engine(db_path)
        try:
            retention_notice = build_data_service(ro_engine, project_root)._retention_notice()
        except Exception:  # noqa: BLE001
            retention_notice = {"message": "", "items": []}
        finally:
            ro_engine.dispose()

    report = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "project_root": str(project_root),
        "db_path": str(db_path),
        "backup": {
            "path": str(backup_path),
            "sha256": backup_sha,
            "source_sha256": source_sha,
            "integrity_check": "ok",
        },
        "manifest": {
            "confirmed_by": manifest["confirmed_by"],
            "confirmed_at": manifest["confirmed_at"],
            "reason": manifest["reason"],
            "sessions": manifest["sessions"],
        },
        "before": {
            "session_count": before["session_count"],
            "table_counts": before["table_counts"],
            "orphans": before["orphans"],
        },
        "after": {
            "session_count": after["session_count"],
            "table_counts": after["table_counts"],
            "orphans": after["orphans"],
        },
        "results": results,
        "non_whitelist_check": {
            "unchanged": non_whitelist_unchanged,
            "sessions_checked": len(nw_before),
            "diff": nw_diff,
        },
        "orphan_checks": orphan_checks,
        "audits": audits,
        "retention_notice": retention_notice,
        "verification_ok": verification_ok,
        "audit_missing": audit_missing,
        "failure_summary": failure_summary,
        "exit_code": exit_code,
    }
    (run_dir / "cleanup_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (run_dir / "cleanup_report.md").write_text(_render_report_md(report), encoding="utf-8")

    print(f"清理执行完成，退出码 {exit_code}")
    print(f"备份：{backup_path}（sha256={backup_sha}）")
    print(f"报告：{run_dir / 'cleanup_report.json'}")
    if failure_summary:
        for item in failure_summary:
            print(f"  - {item}", file=sys.stderr)
    return exit_code


# ======================================================================== CLI

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="LiveInsight 测试场次清理脚本（白名单 + 备份 + 审计）")
    p.add_argument("--project-root", default=str(ROOT_DEFAULT), help="项目根目录（默认脚本上级目录）")
    p.add_argument("--list-candidates", action="store_true", help="只读输出候选场次清单")
    p.add_argument("--write-manifest", default=None, help="写出空白 manifest 模板路径")
    p.add_argument("--output", default=None, help="候选清单/预演结果输出路径")
    p.add_argument("--manifest", default=None, help="白名单 manifest JSON 路径")
    p.add_argument("--execute", action="store_true", help="真正执行删除（默认仅预演）")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0)
    project_root = Path(args.project_root).resolve()

    # 统一前置路径边界校验：越界即参数错误（退出码 1），不读 manifest、不查库、不写文件
    try:
        if args.output:
            _resolve_under_project(project_root, args.output, param="--output")
        if args.write_manifest:
            _resolve_under_project(project_root, args.write_manifest, param="--write-manifest")
        if args.manifest:
            _resolve_under_project(project_root, args.manifest, param="--manifest")
    except PathBoundaryError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if args.list_candidates and args.manifest:
        print("不能同时使用 --list-candidates 与 --manifest", file=sys.stderr)
        return 1
    if args.list_candidates:
        return list_candidates(project_root, output=args.output, write_manifest=args.write_manifest)
    if args.manifest:
        if args.execute:
            return run_execute(project_root, args.manifest)
        return run_preview(project_root, args.manifest, output=args.output)
    print("请指定 --list-candidates 或 --manifest", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
