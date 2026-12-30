"""DEV-18 数据删除应用服务。

职责：
  - preview_delete（预执行：返回将删的计数，不真删）
  - execute_delete（两阶段：先删 DB 记录再删报告文件，失败写审计）
  - 审计记录查询

级联删除顺序（叶子到根，**不可逆**）：
  citations → conclusions → snapshot_comments → reports
  → run_chunks → snapshots → runs → comments → import_rejections
  → import_batches → sessions
"""
from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from typing import Literal

import sqlalchemy as sa

from liveinsight.adapters.db import models as dbm
from liveinsight.adapters.db.repositories import (
    SqlCitationRepository,
    SqlCommentRepository,
    SqlConclusionRepository,
    SqlImportBatchRepository,
    SqlImportRejectionRepository,
    SqlReportRepository,
    SqlRunRepository,
    SqlSnapshotRepository,
    SqlSessionRepository,
)
from liveinsight.adapters.db.run_chunk_repository import SqlRunChunkRepository
from liveinsight.adapters.db.deletion_repository import SqlDeletionAuditRepository


# scope=all 时，从这些表**清所有记录**（除 deletion_audits 自身保留）
# 顺序 = 叶子到根；同层顺序无关但按外键依赖排列可读性好
BUSINESS_TABLES_ORDERED_FOR_DELETE = [
    # === compare 链（DEV-32） ===
    dbm.compare_citations,          # 依赖 compare_conclusions
    dbm.compare_conclusions,        # 依赖 compare_runs
    dbm.compare_run_inputs,         # 依赖 compare_runs + sessions（BUT session 还没删！）
    dbm.compare_runs,
    # === 行动项 / 监控 ===
    dbm.action_items,                # 依赖 sessions
    dbm.hotwords,                    # 依赖 sessions
    dbm.recording_gaps,              # 依赖 sessions
    dbm.session_insights,            # 依赖 sessions
    dbm.radar_snapshots,             # 依赖 sessions
    # === 原有主链 ===
    dbm.citations,
    dbm.conclusions,
    dbm.snapshot_comments,
    dbm.reports,
    dbm.run_chunks,
    dbm.snapshots,
    dbm.runs,
    dbm.comments,
    dbm.import_rejections,
    dbm.import_batches,
    dbm.sessions,
]


class DataManagementService:

    def __init__(
        self,
        engine: sa.Engine,
        session_repo: SqlSessionRepository,
        comment_repo: SqlCommentRepository,
        batch_repo: SqlImportBatchRepository,
        rejection_repo: SqlImportRejectionRepository,
        run_repo: SqlRunRepository,
        chunk_repo: SqlRunChunkRepository,
        snap_repo: SqlSnapshotRepository,
        conclusion_repo: SqlConclusionRepository,
        citation_repo: SqlCitationRepository,
        report_repo: SqlReportRepository,
        audit_repo: SqlDeletionAuditRepository,
        backup_dir: Path | None = None,
        log_dir: Path | None = None,
    ) -> None:
        self._engine = engine
        self._session = session_repo
        self._comment = comment_repo
        self._batch = batch_repo
        self._rejection = rejection_repo
        self._run = run_repo
        self._chunk = chunk_repo
        self._snap = snap_repo
        self._conclusion = conclusion_repo
        self._citation = citation_repo
        self._report = report_repo
        self._audit = audit_repo
        self._backup_dir = Path(backup_dir) if backup_dir else None
        self._log_dir = Path(log_dir) if log_dir else None

    def _retention_notice(self) -> dict:
        """SEC-007：删除不覆盖的备份/日志保留声明（位置 + 保留原因 + 现存计数）。

        删除只覆盖数据库业务表与报告文件；备份目录与运行日志不在删除范围，
        按 PRD §14.7 必须明确提示其存在、位置与保留原因。
        """
        items = []
        for path, reason in (
            (self._backup_dir, "备份目录：手动备份留存，删除操作不覆盖，需自行清理"),
            (self._log_dir, "运行日志：保留用于排障审计，按运维约定定期清理"),
        ):
            if path is None:
                continue
            p = Path(path)
            count = sum(1 for f in p.rglob("*") if f.is_file()) if p.exists() else 0
            items.append({"path": str(path), "reason": reason, "file_count": count})
        return {
            "message": "以下数据未随本次删除清除（位置与保留原因见 items）",
            "items": items,
        }

    # ================================================================
    # 1. 预执行（返回将删的计数，不真删）
    # ================================================================

    def preview_delete(
        self,
        scope: Literal["session", "all"],
        session_id: str | None = None,
    ) -> dict:
        """不修改任何数据，只返回将删哪些表的多少行 + 报告文件列表。"""
        if scope == "session":
            if not session_id:
                raise ValueError("scope=session 必须提供 session_id")
            if self._session.get(session_id) is None:
                raise ValueError(f"场次不存在: {session_id}")
            result = self._count_for_session(session_id)
        else:
            result = self._count_all()
        result["retention_notice"] = self._retention_notice()  # SEC-007
        return result

    def _count_for_session(self, session_id: str) -> dict:
        """count 某 session 下各表行数 + 待删报告文件路径列表。"""
        with self._engine.connect() as conn:
            c = self._count_table_by_session(conn, dbm.comments, session_id)
            imp = self._count_table_by_session(conn, dbm.import_batches, session_id)
            rej = self._count_table_by_session(conn, dbm.import_rejections, session_id, via_batch=True)
            runs = self._count_table_by_session(conn, dbm.runs, session_id)
            chunks = self._count_chunks_by_session(conn, session_id)
            snaps = self._count_table_by_session(conn, dbm.snapshots, session_id)
            conclusions = self._count_conclusions_by_session(conn, session_id)
            citations = self._count_citations_by_session(conn, session_id)
            reports = self._count_reports_by_session(conn, session_id)

            report_files = self._collect_report_file_paths_for_session(conn, session_id)

        return {
            "scope": "session",
            "session_id": session_id,
            "counts": {
                "comments": c,
                "import_batches": imp,
                "import_rejections": rej,
                "runs": runs,
                "run_chunks": chunks,
                "snapshots": snaps,
                "conclusions": conclusions,
                "citations": citations,
                "reports": reports,
            },
            "report_files_to_delete": report_files,
            "total_items": c + imp + rej + runs + chunks + snaps + conclusions + citations + reports,
        }

    def _count_all(self) -> dict:
        """count 全部业务表（除 deletion_audits / settings）。"""
        with self._engine.connect() as conn:
            counts = {}
            for table in BUSINESS_TABLES_ORDERED_FOR_DELETE:
                cnt = conn.execute(
                    sa.select(sa.func.count()).select_from(table)
                ).scalar_one()
                counts[table.name] = cnt

            report_files = self._collect_all_report_file_paths(conn)
            # run_chunks 单独算（因为列表里没）
            chunks_total = conn.execute(
                sa.select(sa.func.count()).select_from(dbm.run_chunks)
            ).scalar_one()
            counts["run_chunks"] = chunks_total

        total = sum(counts.values())
        return {
            "scope": "all",
            "counts": counts,
            "report_files_to_delete": report_files,
            "total_items": total,
            "audit_records_preserved": self._audit.list_recent(limit=10**9),  # 备份现有审计
        }

    # --- count 辅助（直接用 SQLAlchemy，绕过仓储） ---

    @staticmethod
    def _count_table_by_session(conn, table, session_id, via_batch=False) -> int:
        if via_batch:
            # import_rejections → import_batches → session
            batch_ids = [r[0] for r in conn.execute(
                sa.select(dbm.import_batches.c.batch_id).where(
                    dbm.import_batches.c.session_id == session_id
                )
            ).all()]
            if not batch_ids:
                return 0
            return conn.execute(
                sa.select(sa.func.count()).select_from(table).where(
                    table.c.batch_id.in_(batch_ids)
                )
            ).scalar_one()
        return conn.execute(
            sa.select(sa.func.count()).select_from(table).where(
                table.c.session_id == session_id
            )
        ).scalar_one()

    def _count_chunks_by_session(self, conn, session_id: str) -> int:
        run_ids = self._run_ids_for_session(conn, session_id)
        if not run_ids:
            return 0
        return conn.execute(
            sa.select(sa.func.count()).select_from(dbm.run_chunks).where(
                dbm.run_chunks.c.run_id.in_(run_ids)
            )
        ).scalar_one()

    def _count_conclusions_by_session(self, conn, session_id: str) -> int:
        run_ids = self._run_ids_for_session(conn, session_id)
        if not run_ids:
            return 0
        return conn.execute(
            sa.select(sa.func.count()).select_from(dbm.conclusions).where(
                dbm.conclusions.c.run_id.in_(run_ids)
            )
        ).scalar_one()

    def _count_citations_by_session(self, conn, session_id: str) -> int:
        run_ids = self._run_ids_for_session(conn, session_id)
        if not run_ids:
            return 0
        conclusion_ids = [r[0] for r in conn.execute(
            sa.select(dbm.conclusions.c.conclusion_id).where(
                dbm.conclusions.c.run_id.in_(run_ids)
            )
        ).all()]
        if not conclusion_ids:
            return 0
        return conn.execute(
            sa.select(sa.func.count()).select_from(dbm.citations).where(
                dbm.citations.c.conclusion_id.in_(conclusion_ids)
            )
        ).scalar_one()

    def _count_reports_by_session(self, conn, session_id: str) -> int:
        run_ids = self._run_ids_for_session(conn, session_id)
        if not run_ids:
            return 0
        return conn.execute(
            sa.select(sa.func.count()).select_from(dbm.reports).where(
                dbm.reports.c.run_id.in_(run_ids)
            )
        ).scalar_one()

    def _run_ids_for_session(self, conn, session_id: str) -> list[str]:
        return [
            r[0] for r in conn.execute(
                sa.select(dbm.runs.c.run_id).where(
                    dbm.runs.c.session_id == session_id
                )
            ).all()
        ]

    def _collect_report_file_paths_for_session(
        self, conn, session_id: str
    ) -> list[str]:
        run_ids = self._run_ids_for_session(conn, session_id)
        if not run_ids:
            return []
        rows = conn.execute(
            sa.select(dbm.reports.c.file_path).where(
                dbm.reports.c.run_id.in_(run_ids)
            )
        ).all()
        return [r[0] for r in rows if r[0]]

    def _collect_all_report_file_paths(self, conn) -> list[str]:
        rows = conn.execute(
            sa.select(dbm.reports.c.file_path)
        ).all()
        return [r[0] for r in rows if r[0]]

    # ================================================================
    # 2. 真删（两阶段：DB → 文件，失败写审计）
    # ================================================================

    def execute_delete(
        self,
        scope: Literal["session", "all"],
        confirm: bool,
        session_id: str | None = None,
    ) -> dict:
        """执行真实删除。必须 confirm=True。

        成功 → status=completed。
        文件部分失败 → status=partial，artifact_paths_left 记录残留。
        DB 失败 → status=failed，事务回滚。
        """
        if not confirm:
            # 返回 preview，标记 confirm_required
            preview = self.preview_delete(scope, session_id)
            return {
                "confirm_required": True,
                "message": "删除前请确认（传 confirm=true 重新调用）",
                "preview": preview,
            }

        # 1. 先 preview（拿计数 + 报告文件列表）
        preview = self.preview_delete(scope, session_id)
        counts = preview["counts"]
        report_files = preview["report_files_to_delete"]

        # 2. 创建审计（status=started）
        audit_id = self._audit.create({
            "delete_id": uuid.uuid4().hex,
            "scope": scope,
            "session_id": session_id,
            "counts_json": counts,
            "status": "started",
            "requested_at": time.time(),
        })

        try:
            # 3. 删 DB
            if scope == "session":
                self._delete_database_for_session(session_id)
            else:
                # scope=all：备份所有审计记录 → **连 deletion_audits 一起清** → 重建审计
                preserved_audits = self._audit.list_all_raw()
                self._delete_all_business_tables_and_audits()
                for row in preserved_audits:
                    self._audit.create(row)  # 用已有的 delete_id 原封不动重建

            # 4. 删报告文件（DB 已提交，文件在 commit 后执行）
            left_files = []
            for fpath in report_files:
                try:
                    if os.path.exists(fpath):
                        os.remove(fpath)
                except OSError as e:
                    left_files.append(f"{fpath}: {e}")

            # 5. 更新审计
            finished = time.time()
            if left_files:
                self._audit.update_status(
                    audit_id, "partial",
                    patch={
                        "finished_at": finished,
                        "artifact_paths_left": left_files,
                        "error_detail_masked": f"{len(left_files)} 个报告文件删除失败",
                    },
                )
            else:
                self._audit.update_status(
                    audit_id, "completed",
                    patch={"finished_at": finished},
                )

            return {
                "audit_id": audit_id,
                "status": "partial" if left_files else "completed",
                "deleted_counts": counts,
                "report_files_deleted": len(report_files) - len(left_files),
                "report_files_failed": left_files,
                "retention_notice": self._retention_notice(),  # SEC-007
            }

        except Exception as e:
            # DB 删失败 → 审计标记 failed
            self._audit.update_status(
                audit_id, "failed",
                patch={
                    "finished_at": time.time(),
                    "error_detail_masked": str(e)[:500],
                },
            )
            raise

    # --- DB 删除辅助 ---

    def _delete_database_for_session(self, session_id: str) -> None:
        """级联删单场，按叶子到根顺序。单事务：任何一步失败全部回滚（BUG-DEL-002）。"""
        with self._engine.begin() as conn:
            # === 先在同连接上查好所有需要的 ID 列表 ===
            run_ids = [
                r[0] for r in conn.execute(
                    sa.select(dbm.runs.c.run_id).where(
                        dbm.runs.c.session_id == session_id
                    )
                ).all()
            ]
            conclusion_ids = []
            if run_ids:
                conclusion_ids = [
                    r[0] for r in conn.execute(
                        sa.select(dbm.conclusions.c.conclusion_id).where(
                            dbm.conclusions.c.run_id.in_(run_ids)
                        )
                    ).all()
                ]
            snap_ids = [
                r[0] for r in conn.execute(
                    sa.select(dbm.snapshots.c.snapshot_id).where(
                        dbm.snapshots.c.session_id == session_id
                    )
                ).all()
            ]
            batch_ids = [
                r[0] for r in conn.execute(
                    sa.select(dbm.import_batches.c.batch_id).where(
                        dbm.import_batches.c.session_id == session_id
                    )
                ).all()
            ]
            # compare 链：查孤儿 compare_runs（inputs 被删后没有任何引用的）
            conn.execute(dbm.compare_run_inputs.delete().where(
                dbm.compare_run_inputs.c.session_id == session_id,
            ))
            orphan_crids = [
                r[0] for r in conn.execute(
                    sa.select(dbm.compare_runs.c.compare_run_id).where(
                        dbm.compare_runs.c.compare_run_id.notin_(
                            sa.select(dbm.compare_run_inputs.c.compare_run_id).distinct()
                        )
                    )
                ).all()
            ]
            orphan_conc_ids = []
            if orphan_crids:
                orphan_conc_ids = [
                    r[0] for r in conn.execute(
                        sa.select(dbm.compare_conclusions.c.compare_conclusion_id).where(
                            dbm.compare_conclusions.c.compare_run_id.in_(orphan_crids)
                        )
                    ).all()
                ]

            # === 叶子到根按顺序 DELETE（全部同一个 conn，同一个事务） ===

            # BUG-DEL-001 遗漏子表
            conn.execute(dbm.action_items.delete().where(
                dbm.action_items.c.session_id == session_id,
            ))
            conn.execute(dbm.hotwords.delete().where(
                dbm.hotwords.c.session_id == session_id,
            ))
            conn.execute(dbm.recording_gaps.delete().where(
                dbm.recording_gaps.c.session_id == session_id,
            ))
            conn.execute(dbm.session_insights.delete().where(
                dbm.session_insights.c.session_id == session_id,
            ))
            conn.execute(dbm.radar_snapshots.delete().where(
                dbm.radar_snapshots.c.session_id == session_id,
            ))

            # compare 孤儿链
            if orphan_conc_ids:
                conn.execute(dbm.compare_citations.delete().where(
                    dbm.compare_citations.c.compare_conclusion_id.in_(orphan_conc_ids),
                ))
            if orphan_crids:
                conn.execute(dbm.compare_conclusions.delete().where(
                    dbm.compare_conclusions.c.compare_run_id.in_(orphan_crids),
                ))
                conn.execute(dbm.compare_run_inputs.delete().where(
                    dbm.compare_run_inputs.c.compare_run_id.in_(orphan_crids),
                ))
                conn.execute(dbm.compare_runs.delete().where(
                    dbm.compare_runs.c.compare_run_id.in_(orphan_crids),
                ))

            # 原有主链（叶子到根）
            if conclusion_ids:
                conn.execute(dbm.citations.delete().where(
                    dbm.citations.c.conclusion_id.in_(conclusion_ids),
                ))
            if run_ids:
                conn.execute(dbm.conclusions.delete().where(
                    dbm.conclusions.c.run_id.in_(run_ids),
                ))
            if snap_ids:
                conn.execute(dbm.snapshot_comments.delete().where(
                    dbm.snapshot_comments.c.snapshot_id.in_(snap_ids),
                ))
            if run_ids:
                conn.execute(dbm.reports.delete().where(
                    dbm.reports.c.run_id.in_(run_ids),
                ))
                conn.execute(dbm.run_chunks.delete().where(
                    dbm.run_chunks.c.run_id.in_(run_ids),
                ))
            conn.execute(dbm.snapshots.delete().where(
                dbm.snapshots.c.session_id == session_id,
            ))
            conn.execute(dbm.runs.delete().where(
                dbm.runs.c.session_id == session_id,
            ))
            conn.execute(dbm.comments.delete().where(
                dbm.comments.c.session_id == session_id,
            ))
            if batch_ids:
                conn.execute(dbm.import_rejections.delete().where(
                    dbm.import_rejections.c.batch_id.in_(batch_ids),
                ))
            conn.execute(dbm.import_batches.delete().where(
                dbm.import_batches.c.session_id == session_id,
            ))

            # 根节点 session
            conn.execute(dbm.sessions.delete().where(
                dbm.sessions.c.session_id == session_id,
            ))

    def _delete_all_business_tables_and_audits(self) -> None:
        """scope=all：单事务清所有业务表（settings 保留），再单事务清 deletion_audits。"""
        # 所有业务表一个大事务
        with self._engine.begin() as conn:
            for table in BUSINESS_TABLES_ORDERED_FOR_DELETE:
                conn.execute(table.delete())
        # deletion_audits 单独清（调用方已备份再重建）
        with self._engine.begin() as conn:
            conn.execute(dbm.deletion_audits.delete())

    # ================================================================
    # 3. 审计记录查询
    # ================================================================

    def list_audits(self, limit: int = 20) -> list[dict]:
        return self._audit.list_recent(limit=limit)

    def get_audit(self, delete_id: str) -> dict | None:
        return self._audit.get(delete_id)
