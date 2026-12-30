#!/usr/bin/env python3
"""DEV-43 R-43-08：历史孤儿数据只读审计 / 强制备份 / 单事务精确清理工具。

白名单仅两类（D-43-7）：
  1. run_chunks 缺少对应 runs（主键 run_chunk_id）
  2. snapshot_comments 缺少对应 snapshots（复合主键 snapshot_id, selection_key）

用法：
  python scripts/cleanup_orphan_rows.py [--project-root PATH]
  python scripts/cleanup_orphan_rows.py --output backup/x/audit.json
  python scripts/cleanup_orphan_rows.py --execute

退出码：0 成功或无需处理；1 参数/路径/环境/白名单外违规/DB 不存在；
        2 删除或复核失败（已回滚）；3 备份失败（零删除）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

WHITELIST = (
    {
        "name": "run_chunks_missing_run",
        "table": "run_chunks",
        "parent_table": "runs",
        "fk_col": "run_id",
        "parent_pk": "run_id",
        "pk_cols": ("run_chunk_id",),
    },
    {
        "name": "snapshot_comments_missing_snapshot",
        "table": "snapshot_comments",
        "parent_table": "snapshots",
        "fk_col": "snapshot_id",
        "parent_pk": "snapshot_id",
        "pk_cols": ("snapshot_id", "selection_key"),
    },
)
WHITELIST_KEYS = {(w["table"], w["parent_table"], w["fk_col"]) for w in WHITELIST}


class OrphanError(Exception):
    def __init__(self, message: str, code: int = 1) -> None:
        super().__init__(message)
        self.code = code


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _quote(ident: str) -> str:
    return '"' + ident.replace('"', '""') + '"'


def _resolve_output_path(project_root: Path, value: str | None) -> Path | None:
    if not value:
        return None
    root = project_root.resolve()
    p = Path(value)
    candidate = p if p.is_absolute() else root / p
    resolved = candidate.resolve(strict=False)
    root_s = os.path.normcase(str(root))
    cand_s = os.path.normcase(str(resolved))
    inside = cand_s == root_s or cand_s.startswith(root_s + os.sep)
    if not inside:
        raise OrphanError(f"路径必须位于项目根目录内（参数 --output）：{value}", 1)
    return resolved


def _ro_connect(db_path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)


# ============================================================
# 审计（只读）
# ============================================================

def _table_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [r[1] for r in conn.execute(f"PRAGMA table_info({_quote(table)})").fetchall()]


def _pk_cols_from_schema(conn: sqlite3.Connection, table: str) -> list[str]:
    rows = conn.execute(f"PRAGMA table_info({_quote(table)})").fetchall()
    pks = [(r[5], r[1]) for r in rows if r[5]]
    pks.sort()
    return [name for _, name in pks]


def _fk_defs(conn: sqlite3.Connection) -> list[dict]:
    tables = [
        r[0] for r in conn.execute(
            "select name from sqlite_master where type='table' and name not like 'sqlite_%' order by name"
        ).fetchall()
    ]
    defs: list[dict] = []
    for table in tables:
        raw = conn.execute(f"PRAGMA foreign_key_list({_quote(table)})").fetchall()
        grouped: dict[int, list] = {}
        for row in raw:
            grouped.setdefault(int(row[0]), []).append(row)
        for _, rows in sorted(grouped.items()):
            rows.sort(key=lambda r: int(r[1]))
            parent = rows[0][2]
            cols = [r[3] for r in rows]
            parent_cols = []
            parent_pk = _pk_cols_from_schema(conn, parent)
            for r in rows:
                to = r[4]
                if to is None:
                    # 引用父表主键：按 seq 对应
                    idx = int(r[1])
                    to = parent_pk[idx] if idx < len(parent_pk) else parent_pk[0]
                parent_cols.append(to)
            defs.append({
                "table": table,
                "parent_table": parent,
                "columns": cols,
                "parent_columns": parent_cols,
            })
    return defs


def _count_fk_orphans(conn: sqlite3.Connection, fk: dict) -> int:
    child, parent = _quote(fk["table"]), _quote(fk["parent_table"])
    not_null = " AND ".join(f"c.{_quote(c)} IS NOT NULL" for c in fk["columns"])
    match = " AND ".join(
        f"p.{_quote(pc)} = c.{_quote(c)}" for c, pc in zip(fk["columns"], fk["parent_columns"])
    )
    sql = (
        f"SELECT count(*) FROM {child} c WHERE {not_null} "
        f"AND NOT EXISTS (SELECT 1 FROM {parent} p WHERE {match})"
    )
    return int(conn.execute(sql).fetchone()[0])


def _select_whitelist_rows(conn: sqlite3.Connection, w: dict) -> list[dict]:
    table = _quote(w["table"])
    parent = _quote(w["parent_table"])
    fk = _quote(w["fk_col"])
    ppk = _quote(w["parent_pk"])
    cols = _table_columns(conn, w["table"])
    col_list = ", ".join(f"c.{_quote(c)}" for c in cols)
    order = ", ".join(f"c.{_quote(c)}" for c in w["pk_cols"])
    sql = (
        f"SELECT {col_list} FROM {table} c WHERE NOT EXISTS "
        f"(SELECT 1 FROM {parent} p WHERE p.{ppk} = c.{fk}) ORDER BY {order}"
    )
    rows = []
    for row in conn.execute(sql).fetchall():
        rows.append(dict(zip(cols, row)))
    return rows


def _pk_of(w: dict, row: dict) -> tuple:
    return tuple(row[c] for c in w["pk_cols"])


def _row_summary(w: dict, row: dict) -> dict:
    """报告输出用的短摘要：绝不输出完整评论原文（最多 20 字符）。"""
    if w["name"] == "run_chunks_missing_run":
        keys = ("run_chunk_id", "run_id", "chunk_no", "from_at", "to_at",
                "status", "attempts", "started_at", "finished_at")
        return {k: row.get(k) for k in keys}
    content = row.get("content")
    preview = (str(content)[:20] + "…") if content is not None and len(str(content)) > 20 else content
    return {
        "snapshot_id": row.get("snapshot_id"),
        "selection_key": row.get("selection_key"),
        "comment_id": row.get("comment_id"),
        "author_name_masked": row.get("author_name_masked"),
        "occurred_at": row.get("occurred_at"),
        "content_preview": preview,
    }


def audit_database(db_path: Path) -> dict:
    """只读审计：完整性、全量外键、白名单明细、全表计数。"""
    started_sha = _sha256(db_path)
    conn = _ro_connect(db_path)
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        integrity_rows = [r[0] for r in conn.execute("PRAGMA integrity_check").fetchall()]
        integrity = "ok" if integrity_rows == ["ok"] else "; ".join(str(x) for x in integrity_rows)
        fk_rows = conn.execute("PRAGMA foreign_key_check").fetchall()
        fk_violations = [
            {"table": str(r[0]), "rowid": r[1], "parent": str(r[2]), "fkid": r[3]}
            for r in fk_rows
        ]
        tables = [
            r[0] for r in conn.execute(
                "select name from sqlite_master where type='table' and name not like 'sqlite_%' order by name"
            ).fetchall()
        ]
        table_counts = {
            t: int(conn.execute(f"SELECT count(*) FROM {_quote(t)}").fetchone()[0]) for t in tables
        }

        fk_defs = _fk_defs(conn)
        whitelist_audit: dict[str, dict] = {}
        for w in WHITELIST:
            rows = _select_whitelist_rows(conn, w)
            whitelist_audit[w["name"]] = {
                "table": w["table"],
                "parent_table": w["parent_table"],
                "fk_col": w["fk_col"],
                "pk_cols": list(w["pk_cols"]),
                "count": len(rows),
                "pks": [list(_pk_of(w, r)) for r in rows],
                "summaries": [_row_summary(w, r) for r in rows],
                "_rows": rows,  # 内部原始行（含完整列，用于 dump；不直接写入审计 JSON）
            }

        other_relations = []
        outside = []
        for fk in fk_defs:
            count = _count_fk_orphans(conn, fk)
            entry = {
                "table": fk["table"],
                "parent_table": fk["parent_table"],
                "fk_cols": fk["columns"],
                "count": count,
            }
            other_relations.append(entry)
            key = (fk["table"], fk["parent_table"], fk["columns"][0] if len(fk["columns"]) == 1 else None)
            if count > 0 and key not in WHITELIST_KEYS:
                outside.append({**entry, "reason": "白名单外，拒绝自动处理"})

        sha_after = _sha256(db_path)
        return {
            "generated_at": _now_iso(),
            "db_path": str(db_path),
            "db_sha256": started_sha,
            "db_sha256_after_audit": sha_after,
            "db_unchanged": started_sha == sha_after,
            "integrity_check": integrity,
            "foreign_key_violation_count": len(fk_violations),
            "foreign_key_violations": fk_violations,
            "whitelist": whitelist_audit,
            "whitelist_total_rows": sum(v["count"] for v in whitelist_audit.values()),
            "fk_relations": other_relations,
            "outside_whitelist_violations": outside,
            "table_counts": table_counts,
        }
    finally:
        conn.close()


def _public_audit(audit: dict) -> dict:
    """去掉内部 _rows，得到可写入 JSON 的审计视图。"""
    out = dict(audit)
    out["whitelist"] = {
        name: {k: v for k, v in entry.items() if k != "_rows"}
        for name, entry in audit["whitelist"].items()
    }
    return out


def _print_audit_summary(audit: dict) -> None:
    print(f"数据库：{audit['db_path']}")
    print(f"SHA-256：{audit['db_sha256']}")
    print(f"完整性检查：{audit['integrity_check']}")
    print(f"外键违规总数：{audit['foreign_key_violation_count']}")
    for name, entry in audit["whitelist"].items():
        print(f"白名单 [{name}] {entry['table']} 孤儿行数：{entry['count']}")
        for s in entry["summaries"]:
            print("  - " + " | ".join(f"{k}={v}" for k, v in s.items()))
    if audit["outside_whitelist_violations"]:
        print("白名单外外键违规（拒绝自动处理）：")
        for item in audit["outside_whitelist_violations"]:
            print(f"  - {item['table']} -> {item['parent_table']} ({item['fk_cols']}) 行数={item['count']}")
    else:
        print("白名单外外键违规：0")


def _audit_markdown(audit_pub: dict) -> str:
    lines = [
        "# 孤儿行只读审计报告（DEV-43 R-43-08）",
        "",
        f"- 生成时间：{audit_pub['generated_at']}",
        f"- 数据库：`{audit_pub['db_path']}`",
        f"- 删除前 SHA-256：`{audit_pub['db_sha256']}`",
        f"- 完整性检查：`{audit_pub['integrity_check']}`",
        f"- 外键违规总数：{audit_pub['foreign_key_violation_count']}",
        "",
        "## 白名单孤儿",
        "",
        "| 类别 | 表 | 行数 |",
        "|---|---|---|",
    ]
    for name, entry in audit_pub["whitelist"].items():
        lines.append(f"| {name} | {entry['table']} | {entry['count']} |")
    lines.append(f"\n白名单合计：**{audit_pub['whitelist_total_rows']}** 行")
    for name, entry in audit_pub["whitelist"].items():
        lines.append(f"\n### {name} 明细（{entry['count']} 行）\n")
        for s in entry["summaries"]:
            lines.append("- " + "，".join(f"{k}={v}" for k, v in s.items()))
    if audit_pub["outside_whitelist_violations"]:
        lines += ["\n## 白名单外外键违规（拒绝自动处理）\n"]
        for item in audit_pub["outside_whitelist_violations"]:
            lines.append(f"- {item['table']} → {item['parent_table']} {item['fk_cols']} 行数={item['count']}")
    else:
        lines.append("\n白名单外外键违规：0")
    lines += ["", "## 表行数快照", "", "| 表 | 行数 |", "|---|---|"]
    for table, count in audit_pub["table_counts"].items():
        lines.append(f"| {table} | {count} |")
    return "\n".join(lines) + "\n"


# ============================================================
# 备份 / 导出 / 事务删除 / 复核
# ============================================================

def _do_backup(db_path: Path, backup_path: Path) -> None:
    """SQLite 在线备份 API 生成一致性备份。"""
    src = _ro_connect(db_path)
    dst = sqlite3.connect(str(backup_path))
    try:
        with src, dst:
            src.backup(dst)
    finally:
        dst.close()
        src.close()


def _check_backup(backup_path: Path) -> tuple[str, str]:
    conn = sqlite3.connect(str(backup_path))
    try:
        rows = [r[0] for r in conn.execute("PRAGMA integrity_check").fetchall()]
    finally:
        conn.close()
    integrity = "ok" if rows == ["ok"] else "; ".join(str(x) for x in rows)
    return integrity, _sha256(backup_path)


def _delete_whitelist_rows(conn: sqlite3.Connection, w: dict, pks: list[tuple]) -> int:
    table = _quote(w["table"])
    cols = [_quote(c) for c in w["pk_cols"]]
    where = " AND ".join(f"{_quote(c)} IS ?" for c in w["pk_cols"])
    sql = f"DELETE FROM {table} WHERE {where}"
    deleted = 0
    for pk in pks:
        cur = conn.execute(sql, pk)
        if cur.rowcount != 1:
            raise OrphanError(
                f"删除 {w['table']} 主键 {pk} 影响行数 {cur.rowcount} ≠ 1", 2
            )
        deleted += 1
    return deleted


def _verify_post_delete(
    conn: sqlite3.Connection, audit: dict, new_counts: dict, deleted_rows: int,
) -> tuple[list, str]:
    """复核外键/完整性/表计数；返回 (fk_rows, integrity)。失败抛 OrphanError(code=2)。"""
    fk_rows = conn.execute("PRAGMA foreign_key_check").fetchall()
    allowed = audit["foreign_key_violation_count"] - sum(
        e["count"] for e in audit["whitelist"].values()
    )
    if len(fk_rows) != max(0, allowed):
        raise OrphanError(
            f"删除后外键违规 {len(fk_rows)} 条，期望 {max(0, allowed)} 条", 2
        )
    integrity_rows = [r[0] for r in conn.execute("PRAGMA integrity_check").fetchall()]
    if integrity_rows != ["ok"]:
        raise OrphanError(f"删除后完整性检查失败：{integrity_rows[:3]}", 2)
    before_counts = audit["table_counts"]
    for table, before_count in before_counts.items():
        expected = before_count
        for w in WHITELIST:
            if w["table"] == table:
                expected = before_count - audit["whitelist"][w["name"]]["count"]
        actual = new_counts.get(table)
        if actual != expected:
            raise OrphanError(
                f"删除后表 {table} 行数 {actual} ≠ 期望 {expected}", 2
            )
    return fk_rows, "ok"


def run_audit(project_root: Path, output: str | None) -> int:
    db_path = project_root / "data" / "liveinsight.db"
    try:
        out_path = _resolve_output_path(project_root, output)
    except OrphanError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if not db_path.exists():
        print(f"数据库不存在：{db_path}", file=sys.stderr)
        return 1
    try:
        audit = audit_database(db_path)
    except sqlite3.Error as exc:
        print(f"只读审计失败：{exc}", file=sys.stderr)
        return 1
    _print_audit_summary(audit)
    if not audit["db_unchanged"]:
        print("错误：审计期间数据库发生变化（SHA-256 前后不一致）", file=sys.stderr)
        return 1
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        pub = _public_audit(audit)
        if out_path.suffix.lower() == ".md":
            out_path.write_text(_audit_markdown(pub), encoding="utf-8")
        else:
            out_path.write_text(json.dumps(pub, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"审计报告已写入：{out_path}")
    print("只读审计完成（未修改数据库、未创建备份目录）")
    return 0


def run_execute(project_root: Path) -> int:
    db_path = project_root / "data" / "liveinsight.db"
    if not db_path.exists():
        print(f"数据库不存在：{db_path}", file=sys.stderr)
        return 1
    try:
        audit = audit_database(db_path)
    except sqlite3.Error as exc:
        print(f"只读审计失败：{exc}", file=sys.stderr)
        return 1
    if not audit["db_unchanged"]:
        print("错误：审计期间数据库发生变化（SHA-256 前后不一致）", file=sys.stderr)
        return 1

    if audit["outside_whitelist_violations"]:
        _print_audit_summary(audit)
        print("存在白名单外外键违规，拒绝执行（未备份、未删除）", file=sys.stderr)
        return 1

    if audit["whitelist_total_rows"] == 0:
        print("无白名单孤儿行，无需处理")
        return 0

    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir = project_root / "backup" / "cleanup-orphans" / ts
    root_resolved = project_root.resolve()
    try:
        inside = os.path.normcase(str(run_dir.resolve(strict=False))).startswith(
            os.path.normcase(str(root_resolved)) + os.sep
        )
    except OSError:
        inside = False
    if not inside:
        print(f"内部备份目录不在项目根内：{run_dir}", file=sys.stderr)
        return 1

    backup_path = run_dir / "liveinsight.db"
    dump_path = run_dir / "orphans_dump.json"
    report_json = run_dir / "cleanup_report.json"
    report_md = run_dir / "cleanup_report.md"

    # ---------- 强制备份（失败 → 退出 3，零删除） ----------
    try:
        run_dir.mkdir(parents=True, exist_ok=True)
        _do_backup(db_path, backup_path)
        backup_integrity, backup_sha = _check_backup(backup_path)
        if backup_integrity != "ok":
            raise OrphanError(f"备份完整性检查失败：{backup_integrity}", 3)
    except OrphanError as exc:
        print(f"备份失败：{exc}（零删除）", file=sys.stderr)
        return exc.code
    except Exception as exc:  # noqa: BLE001
        print(f"备份失败：{type(exc).__name__}: {exc}（零删除）", file=sys.stderr)
        return 3

    # ---------- 导出孤儿原始行（含完整列，仅本地 backup/） ----------
    dump = {
        "generated_at": _now_iso(),
        "db_path": str(db_path),
        "db_sha256_before": audit["db_sha256"],
        "backup_path": str(backup_path),
        "backup_sha256": backup_sha,
        "tables": {},
    }
    for w in WHITELIST:
        entry = audit["whitelist"][w["name"]]
        dump["tables"][w["table"]] = {
            "whitelist_name": w["name"],
            "pk_cols": list(w["pk_cols"]),
            "row_count": entry["count"],
            "pks": entry["pks"],
            "rows": entry["_rows"],
        }
    dump_path.write_text(json.dumps(dump, ensure_ascii=False, indent=2), encoding="utf-8")

    # ---------- 单事务精确删除 + 复核 ----------
    conn = sqlite3.connect(str(db_path), isolation_level=None)
    exit_code = 0
    deleted_summary: dict[str, dict] = {}
    post_fk: list = []
    post_integrity = ""
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("BEGIN IMMEDIATE")
        try:
            # 事务内重新读取并核对主键集合
            tx_rows: dict[str, list[dict]] = {}
            for w in WHITELIST:
                rows = _select_whitelist_rows(conn, w)
                expected_pks = [tuple(x) for x in audit["whitelist"][w["name"]]["pks"]]
                actual_pks = [_pk_of(w, r) for r in rows]
                if actual_pks != expected_pks:
                    raise OrphanError(
                        f"事务内 {w['table']} 孤儿集合与审计不一致"
                        f"（审计 {len(expected_pks)}，当前 {len(actual_pks)}）", 2
                    )
                tx_rows[w["name"]] = rows

            for w in WHITELIST:
                pks = [_pk_of(w, r) for r in tx_rows[w["name"]]]
                deleted = _delete_whitelist_rows(conn, w, pks)
                deleted_summary[w["table"]] = {
                    "whitelist_name": w["name"],
                    "deleted": deleted,
                    "pks": [list(pk) for pk in pks],
                }

            new_counts = {
                t: int(conn.execute(f"SELECT count(*) FROM {_quote(t)}").fetchone()[0])
                for t in audit["table_counts"]
            }
            post_fk, post_integrity = _verify_post_delete(
                conn, audit, new_counts,
                sum(v["deleted"] for v in deleted_summary.values()),
            )
            conn.execute("COMMIT")
        except OrphanError as exc:
            conn.execute("ROLLBACK")
            print(f"删除/复核失败：{exc}（已回滚，数据未变更）", file=sys.stderr)
            exit_code = exc.code or 2
        except sqlite3.Error as exc:
            conn.execute("ROLLBACK")
            print(f"数据库操作失败：{exc}（已回滚，数据未变更）", file=sys.stderr)
            exit_code = 2
    finally:
        conn.close()

    if exit_code != 0:
        # 失败时备份/dump 保留供排查，不写成功报告
        return exit_code

    db_sha_after = _sha256(db_path)
    now = _now_iso()
    report = {
        "generated_at": now,
        "db_path": str(db_path),
        "db_sha256_before": audit["db_sha256"],
        "db_sha256_after": db_sha_after,
        "backup_path": str(backup_path),
        "backup_sha256": backup_sha,
        "backup_integrity_check": backup_integrity,
        "orphans_dump_path": str(dump_path),
        "orphans_dump_rows": audit["whitelist_total_rows"],
        "deleted": deleted_summary,
        "deleted_total_rows": sum(v["deleted"] for v in deleted_summary.values()),
        "foreign_key_violations_before": audit["foreign_key_violation_count"],
        "foreign_key_violations_before_details": audit["foreign_key_violations"],
        "foreign_key_violations_after": len(post_fk),
        "foreign_key_violations_after_details": [
            {"table": str(r[0]), "rowid": r[1], "parent": str(r[2]), "fkid": r[3]}
            for r in post_fk
        ],
        "integrity_check_before": audit["integrity_check"],
        "integrity_check_after": post_integrity,
        "table_counts_before": audit["table_counts"],
        "table_counts_after": {
            t: (audit["table_counts"][t] - deleted_summary[t]["deleted"]
                if t in deleted_summary else audit["table_counts"][t])
            for t in audit["table_counts"]
        },
        "exit_code": 0,
    }
    report_json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    md = [
        "# 孤儿行清理报告（DEV-43 R-43-08）",
        "",
        f"- 生成时间：{now}",
        f"- 数据库：`{db_path}`",
        f"- 删除前 SHA-256：`{audit['db_sha256']}`",
        f"- 删除后 SHA-256：`{db_sha_after}`",
        f"- 备份：`{backup_path}`（SHA-256 `{backup_sha}`，完整性 `{backup_integrity}`）",
        f"- 孤儿原始行：`{dump_path}`（{audit['whitelist_total_rows']} 行，含原文，仅本地 backup/）",
        f"- 外键违规：{audit['foreign_key_violation_count']} → {len(post_fk)}",
        f"- 完整性检查：{audit['integrity_check']} → {post_integrity}",
        f"- 退出码：0",
        "",
        "## 删除明细",
        "",
        "| 表 | 行数 | 主键 |",
        "|---|---|---|",
    ]
    for table, info in deleted_summary.items():
        pks = ", ".join(str(tuple(pk)) for pk in info["pks"])
        md.append(f"| {table} | {info['deleted']} | {pks} |")
    md += ["", "## 表行数前后对比", "", "| 表 | 前 | 后 |", "|---|---|---|"]
    for t in audit["table_counts"]:
        md.append(f"| {t} | {audit['table_counts'][t]} | {report['table_counts_after'][t]} |")
    report_md.write_text("\n".join(md) + "\n", encoding="utf-8")

    print(f"清理完成：共删除 {report['deleted_total_rows']} 行")
    for table, info in deleted_summary.items():
        print(f"  - {table}: {info['deleted']} 行")
    print(f"外键违规：{audit['foreign_key_violation_count']} -> {len(post_fk)}；完整性：{post_integrity}")
    print(f"备份：{backup_path}（SHA-256 {backup_sha}）")
    print(f"报告：{report_json}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LiveInsight 历史孤儿数据治理（默认只读）")
    parser.add_argument("--project-root", default=str(Path(__file__).resolve().parents[1]))
    parser.add_argument("--execute", action="store_true", help="强制备份后单事务清理（默认关闭）")
    parser.add_argument("--output", default=None, help="只读审计报告输出路径（项目根内）")
    args = parser.parse_args(argv)
    project_root = Path(args.project_root).resolve()
    if args.execute and args.output:
        print("--execute 模式不接受 --output（报告固定写入备份目录）", file=sys.stderr)
        return 1
    if args.execute:
        return run_execute(project_root)
    return run_audit(project_root, args.output)


if __name__ == "__main__":
    raise SystemExit(main())
