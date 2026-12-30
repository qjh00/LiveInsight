"""SQLite 仓储实现（SQLAlchemy Core），实现 ports 中 P0 必需的 5 个端口。

设计原则：
- 写操作用 `engine.begin()` 事务，失败自动回滚，不留半截数据（架构 §5.7）。
- 时间范围左闭右开 [from_at, to_at)（架构 §5.2）。
- 去重依赖 comments 的 UNIQUE(session_id, dedup_key)（架构 §5.5.4）。
"""
from __future__ import annotations

import time
import uuid
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Engine

from liveinsight.domain.identity import (
    dedup_key as compute_dedup_key,
    detect_pii,
    mask_author_name,
    normalize_content,
)
from liveinsight.domain.models import (
    CommentEvent,
    ImportBatch,
    InsertStats,
    Run,
    Session,
    Snapshot,
    SnapshotComment,
)


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _row_to_session(row: Any) -> Session:
    # owner_name: DB NULL → None（由应用层按需填默认 'local'）
    # visibility: DB default 'private'
    # share_token: DB NULL → None
    return Session(
        session_id=row["session_id"],
        name=row["name"],
        platform=row["platform"],
        room_id=row["room_id"],
        started_at=row["started_at"],
        ended_at=row["ended_at"],
        note=row["note"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        alias=row["alias"],
        owner_name=row.get("owner_name"),
        visibility=row.get("visibility") or "private",
        share_token=row.get("share_token"),
    )


class SqlSessionRepository:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._t = sa.table(
            "sessions",
            sa.column("session_id"), sa.column("name"), sa.column("platform"),
            sa.column("room_id"), sa.column("started_at"), sa.column("ended_at"),
            sa.column("note"), sa.column("created_at"), sa.column("updated_at"),
            sa.column("alias"),
            # DEV-SHARE-01：最小化分享
            sa.column("owner_name"), sa.column("visibility"), sa.column("share_token"),
        )

    def create(self, session: Session) -> str:
        with self._engine.begin() as conn:
            conn.execute(
                self._t.insert().values(
                    session_id=session.session_id, name=session.name, platform=session.platform,
                    room_id=session.room_id, started_at=session.started_at, ended_at=session.ended_at,
                    note=session.note, created_at=session.created_at, updated_at=session.updated_at,
                    alias=session.alias,
                    # DEV-SHARE-01
                    owner_name=session.owner_name or "local",
                    visibility=session.visibility or "private",
                    share_token=session.share_token,
                )
            )
        return session.session_id

    def get(self, session_id: str) -> Session | None:
        with self._engine.connect() as conn:
            row = conn.execute(
                self._t.select().where(self._t.c.session_id == session_id)
            ).mappings().first()
        return _row_to_session(row) if row else None

    def get_by_alias(self, alias: str) -> Session | None:
        with self._engine.connect() as conn:
            row = conn.execute(
                self._t.select().where(self._t.c.alias == alias)
            ).mappings().first()
        return _row_to_session(row) if row else None

    def get_by_share_token(self, share_token: str) -> Session | None:
        """DEV-SHARE-01：通过分享令牌查 Session；无效/被关闭/不存在返回 None。"""
        with self._engine.connect() as conn:
            row = conn.execute(
                self._t.select().where(self._t.c.share_token == share_token)
            ).mappings().first()
        return _row_to_session(row) if row else None

    def list(self, limit: int = 50) -> list[Session]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                self._t.select().order_by(self._t.c.updated_at.desc()).limit(limit)
            ).mappings().all()
        return [_row_to_session(r) for r in rows]

    def find_by_room_id(self, room_id: str, limit: int = 50) -> list[Session]:
        """DEV-32：按房间列场次（room_id 精确匹配，NULL 行不命中——空 room 不算同房间）。"""
        with self._engine.connect() as conn:
            rows = conn.execute(
                self._t.select().where(self._t.c.room_id == room_id)
                .order_by(self._t.c.updated_at.desc()).limit(limit)
            ).mappings().all()
        return [_row_to_session(r) for r in rows]

    def update(self, session_id: str, patch: dict) -> Session:
        allowed = {"name", "note", "room_id", "started_at", "ended_at", "alias"}
        values = {k: v for k, v in patch.items() if k in allowed}
        values["updated_at"] = time.time()
        with self._engine.begin() as conn:
            conn.execute(self._t.update().where(self._t.c.session_id == session_id).values(**values))
        updated = self.get(session_id)
        if updated is None:
            raise KeyError(f"session not found: {session_id}")
        return updated

    def start_share(self, session_id: str, share_token: str) -> None:
        """DEV-SHARE-01：生成/刷新分享令牌（原子覆盖）。"""
        with self._engine.begin() as conn:
            conn.execute(
                self._t.update().where(self._t.c.session_id == session_id).values(
                    share_token=share_token,
                    visibility="shared",
                    updated_at=time.time(),
                )
            )

    def stop_share(self, session_id: str) -> None:
        """DEV-SHARE-01：关闭分享（清空 token + visibility=private）。"""
        with self._engine.begin() as conn:
            conn.execute(
                self._t.update().where(self._t.c.session_id == session_id).values(
                    share_token=None,
                    visibility="private",
                    updated_at=time.time(),
                )
            )

    def delete(self, session_id: str) -> int:
        with self._engine.begin() as conn:
            result = conn.execute(self._t.delete().where(self._t.c.session_id == session_id))
        return result.rowcount or 0


class SqlCommentRepository:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._t = sa.table(
            "comments",
            sa.column("comment_id"), sa.column("session_id"), sa.column("batch_id"),
            sa.column("source"), sa.column("source_type"), sa.column("channel_id"),
            sa.column("message_id"), sa.column("author_id"), sa.column("author_name"),
            sa.column("author_name_masked"), sa.column("content"), sa.column("content_norm"),
            sa.column("occurred_at"), sa.column("server_ts"), sa.column("pii_flags"),
            sa.column("dedup_key"), sa.column("created_at"),
        )

    def _row_values(self, session_id: str, batch_id: str, c: CommentEvent, now: float) -> dict:
        content_norm = normalize_content(c.content)
        return {
            "comment_id": _new_id("c"),
            "session_id": session_id,
            "batch_id": batch_id,
            "source": c.source,
            "source_type": c.source_type,
            "channel_id": c.channel_id,
            "message_id": c.message_id,
            "author_id": c.author_id,
            "author_name": c.author_name,
            "author_name_masked": mask_author_name(c.author_name, c.author_id),
            "content": c.content,
            "content_norm": content_norm,
            "occurred_at": c.occurred_at,
            "server_ts": (c.metadata or {}).get("server_ts"),
            "pii_flags": ",".join(detect_pii(c.content)) or None,
            "dedup_key": compute_dedup_key(
                c.channel_id, c.message_id, c.author_id, c.content, c.occurred_at
            ),
            "created_at": now,
        }

    def insert_batch(
        self, session_id: str, batch_id: str, comments: list[CommentEvent]
    ) -> InsertStats:
        if not comments:
            return InsertStats(accepted=0, inserted=0, dedup=0)
        now = time.time()
        # 同批内按 dedup_key 折叠（保留首次出现）
        seen: dict[str, dict] = {}
        for c in comments:
            row = self._row_values(session_id, batch_id, c, now)
            seen.setdefault(row["dedup_key"], row)
        batch = list(seen.values())
        accepted = len(comments)
        inserted = 0
        with self._engine.begin() as conn:
            for row in batch:
                result = conn.execute(
                    sa.insert(self._t).prefix_with("OR IGNORE").values(**row)
                )
                inserted += result.rowcount or 0
        return InsertStats(accepted=accepted, inserted=inserted, dedup=accepted - inserted)

    def _range_where(self, session_id: str, from_at: float | None, to_at: float | None):
        conds = [self._t.c.session_id == session_id]
        if from_at is not None:
            conds.append(self._t.c.occurred_at >= from_at)
        if to_at is not None:
            conds.append(self._t.c.occurred_at < to_at)
        return sa.and_(*conds)

    def fetch_range(
        self, session_id: str, from_at: float | None, to_at: float | None,
        limit: int = 5000, offset: int = 0,
    ) -> list[dict]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                self._t.select()
                .where(self._range_where(session_id, from_at, to_at))
                .order_by(self._t.c.occurred_at, self._t.c.comment_id)
                .limit(limit)
                .offset(offset)
            ).mappings().all()
        return [dict(r) for r in rows]

    def count_range(self, session_id: str, from_at: float | None, to_at: float | None) -> int:
        with self._engine.connect() as conn:
            row = conn.execute(
                sa.select(sa.func.count()).select_from(self._t).where(
                    self._range_where(session_id, from_at, to_at)
                )
            ).scalar()
        return int(row or 0)

    def min_max_time(self, session_id: str) -> tuple[float | None, float | None]:
        with self._engine.connect() as conn:
            row = conn.execute(
                sa.select(
                    sa.func.min(self._t.c.occurred_at),
                    sa.func.max(self._t.c.occurred_at),
                ).where(self._t.c.session_id == session_id)
            ).first()
        return (row[0], row[1]) if row else (None, None)

    def source_type_counts(self, session_ids: list[str]) -> dict[str, dict[str, int]]:
        """DEV-41：批量统计多场次各 source_type 的评论数（一次分组查询，避免 N+1）。"""
        ids = [sid for sid in session_ids if sid]
        if not ids:
            return {}
        with self._engine.connect() as conn:
            rows = conn.execute(
                sa.select(self._t.c.session_id, self._t.c.source_type, sa.func.count())
                .where(self._t.c.session_id.in_(ids))
                .group_by(self._t.c.session_id, self._t.c.source_type)
            ).all()
        out: dict[str, dict[str, int]] = {}
        for sid, stype, cnt in rows:
            out.setdefault(sid, {})[stype or ""] = int(cnt or 0)
        return out

    def delete_by_session(self, session_id: str) -> int:
        with self._engine.begin() as conn:
            result = conn.execute(self._t.delete().where(self._t.c.session_id == session_id))
        return result.rowcount or 0

    def batch_boundaries_by_range(
        self, session_id: str, from_at: float | None, to_at: float | None
    ) -> list[dict]:
        """返回范围内每个导入批次的时间边界（min/max occurred_at + accepted_rows + source_type）。

        用于计算空档（BR-026）。每个批次一行：
          batch_id, source_type, from_at（该批最早 occurred_at）,
          to_at（该批最晚 occurred_at）, accepted_rows（该批评论数）
        """
        with self._engine.connect() as conn:
            stmt = (
                sa.select(
                    self._t.c.batch_id,
                    self._t.c.source_type,
                    sa.func.min(self._t.c.occurred_at).label("from_at"),
                    sa.func.max(self._t.c.occurred_at).label("to_at"),
                    sa.func.count().label("accepted_rows"),
                )
                .where(self._range_where(session_id, from_at, to_at))
                .group_by(self._t.c.batch_id, self._t.c.source_type)
                .order_by(sa.func.min(self._t.c.occurred_at))
            )
            rows = conn.execute(stmt).mappings().all()
        return [dict(r) for r in rows]

    def get_by_id(self, session_id: str, comment_id: str) -> dict | None:
        with self._engine.connect() as conn:
            row = conn.execute(
                self._t.select().where(
                    sa.and_(
                        self._t.c.session_id == session_id,
                        self._t.c.comment_id == comment_id,
                    )
                )
            ).mappings().first()
        return dict(row) if row else None


def _row_to_import_batch(row: Any) -> ImportBatch:
    return ImportBatch(
        batch_id=row["batch_id"], session_id=row["session_id"], source_type=row["source_type"],
        status=row["status"], imported_at=row["imported_at"], total_rows=row["total_rows"],
        accepted_rows=row["accepted_rows"], rejected_rows=row["rejected_rows"],
        dedup_rows=row["dedup_rows"], file_name=row["file_name"], file_sha256=row["file_sha256"],
        error_summary=row["error_summary"], operator=row["operator"],
    )


class SqlImportBatchRepository:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._t = sa.table(
            "import_batches",
            sa.column("batch_id"), sa.column("session_id"), sa.column("source_type"),
            sa.column("file_name"), sa.column("file_sha256"), sa.column("total_rows"),
            sa.column("accepted_rows"), sa.column("rejected_rows"), sa.column("dedup_rows"),
            sa.column("status"), sa.column("error_summary"), sa.column("imported_at"),
            sa.column("operator"),
        )

    def create(self, batch: ImportBatch) -> str:
        with self._engine.begin() as conn:
            conn.execute(self._t.insert().values(
                batch_id=batch.batch_id, session_id=batch.session_id, source_type=batch.source_type,
                file_name=batch.file_name, file_sha256=batch.file_sha256, total_rows=batch.total_rows,
                accepted_rows=batch.accepted_rows, rejected_rows=batch.rejected_rows,
                dedup_rows=batch.dedup_rows, status=batch.status, error_summary=batch.error_summary,
                imported_at=batch.imported_at, operator=batch.operator,
            ))
        return batch.batch_id

    def finish(
        self, batch_id: str, stats: InsertStats, status: str,
        error_summary: str | None = None,
        rejected_rows: int | None = None,
    ) -> None:
        values: dict[str, Any] = {
            "accepted_rows": stats.accepted,
            "dedup_rows": stats.dedup,
            "status": status,
            "error_summary": error_summary,
        }
        if rejected_rows is not None:
            values["rejected_rows"] = rejected_rows
        with self._engine.begin() as conn:
            conn.execute(self._t.update().where(self._t.c.batch_id == batch_id).values(**values))

    def fail_stale_processing(
        self,
        error_summary: str = "采集中断（服务重启，原采集进程已结束）",
    ) -> int:
        """DEV-47 R-47-03：应用启动时把历史遗留的无主 processing 批次标记为 failed。"""
        with self._engine.begin() as conn:
            result = conn.execute(
                self._t.update()
                .where(self._t.c.status == "processing")
                .values(status="failed", error_summary=error_summary)
            )
        return result.rowcount or 0

    def list_by_session(self, session_id: str, limit: int = 50) -> list[ImportBatch]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                self._t.select().where(self._t.c.session_id == session_id)
                .order_by(self._t.c.imported_at.desc()).limit(limit)
            ).mappings().all()
        return [_row_to_import_batch(r) for r in rows]

    def count_by_sessions(self, session_ids, cap: int = 200) -> dict[str, int]:
        """DEV-43 R-43-01：一次 GROUP BY 统计多场次批次数，输出 min(总数, cap)。

        空集合或仅空值不执行 SQL；调用方传入的 ID 数量远低于 SQLite 参数上限
        （首页仅对最终展示的 ≤50 个场次调用）。
        """
        ids = list(dict.fromkeys(sid for sid in session_ids if sid))
        if not ids:
            return {}
        with self._engine.connect() as conn:
            rows = conn.execute(
                sa.select(self._t.c.session_id, sa.func.count())
                .where(self._t.c.session_id.in_(ids))
                .group_by(self._t.c.session_id)
            ).all()
        return {sid: min(int(cnt or 0), cap) for sid, cnt in rows}

    def find_by_sha(self, session_id: str, file_sha256: str) -> ImportBatch | None:
        """幂等查询：同 session + 同 file_sha256 是否存在已完成的批次。"""
        with self._engine.connect() as conn:
            row = conn.execute(
                self._t.select().where(
                    (self._t.c.session_id == session_id)
                    & (self._t.c.file_sha256 == file_sha256)
                ).order_by(self._t.c.imported_at.desc()).limit(1)
            ).mappings().first()
        return _row_to_import_batch(row) if row else None

    def get(self, batch_id: str) -> ImportBatch | None:
        with self._engine.connect() as conn:
            row = conn.execute(
                self._t.select().where(self._t.c.batch_id == batch_id)
            ).mappings().first()
        return _row_to_import_batch(row) if row else None


# ============================================================
# SqlImportRejectionRepository — 拒绝行明细（DEV-05 新增，不动已有类）
# ============================================================

class SqlImportRejectionRepository:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._t = sa.table(
            "import_rejections",
            sa.column("rejection_id"), sa.column("batch_id"), sa.column("row_no"),
            sa.column("reason_code"), sa.column("field"), sa.column("raw_excerpt_masked"),
        )

    def insert_batch(self, batch_id: str, rejections: list["RejectedRow"]) -> int:
        """批量写入拒绝行明细，返回写入条数。"""
        if not rejections:
            return 0
        values = [
            {
                "batch_id": batch_id,
                "row_no": r.row_no,
                "reason_code": r.reason_code,
                "field": r.field,
                "raw_excerpt_masked": r.raw_excerpt_masked,
            }
            for r in rejections
        ]
        with self._engine.begin() as conn:
            result = conn.execute(self._t.insert(), values)
        return result.rowcount or 0

    def list_by_batch(self, batch_id: str, limit: int = 1000) -> list[dict]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                self._t.select().where(self._t.c.batch_id == batch_id)
                .order_by(self._t.c.row_no).limit(limit)
            ).mappings().all()
        return [dict(r) for r in rows]


def _row_to_run(row: Any) -> Run:
    return Run(
        run_id=row["run_id"], session_id=row["session_id"], run_type=row["run_type"],
        status=row["status"], started_at=row["started_at"], from_at=row["from_at"],
        to_at=row["to_at"], total_in_range=row["total_in_range"],
        analyzed_count=row["analyzed_count"], truncated=row["truncated"] or 0,
        sampling_policy=row["sampling_policy"], chunk_count=row["chunk_count"],
        prompt_id=row.get("prompt_id"), prompt_version=row.get("prompt_version"),
        prompt_sha256=row.get("prompt_sha256"),
        prompt_assembled_sha256=row.get("prompt_assembled_sha256"),
        merge_prompt_id=row.get("merge_prompt_id"),
        merge_prompt_version=row.get("merge_prompt_version"),
        merge_prompt_sha256=row.get("merge_prompt_sha256"),
        merge_prompt_assembled_sha256=row.get("merge_prompt_assembled_sha256"),
        model_id=row.get("model_id"), model_params=row.get("model_params"),
        finished_at=row["finished_at"], duration_ms=row["duration_ms"],
        error_kind=row.get("error_kind"), error_stage=row.get("error_stage"),
        error_detail_masked=row.get("error_detail_masked"),
        request_id=row["request_id"], snapshot_id=row["snapshot_id"],
        thread_id=row.get("thread_id"), turn_no=row.get("turn_no"),
        question=row.get("question"),
    )


class SqlRunRepository:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._t = sa.table(
            "runs",
            sa.column("run_id"), sa.column("session_id"), sa.column("run_type"),
            sa.column("status"), sa.column("from_at"), sa.column("to_at"),
            sa.column("total_in_range"), sa.column("analyzed_count"), sa.column("truncated"),
            sa.column("sampling_policy"), sa.column("chunk_count"),
            sa.column("prompt_id"), sa.column("prompt_version"), sa.column("prompt_sha256"),
            sa.column("prompt_assembled_sha256"),
            sa.column("merge_prompt_id"), sa.column("merge_prompt_version"), sa.column("merge_prompt_sha256"),
            sa.column("merge_prompt_assembled_sha256"),
            sa.column("model_id"), sa.column("model_params"),
            sa.column("started_at"), sa.column("finished_at"), sa.column("duration_ms"),
            sa.column("error_kind"), sa.column("error_stage"), sa.column("error_detail_masked"),
            sa.column("request_id"), sa.column("snapshot_id"),
            sa.column("thread_id"), sa.column("turn_no"), sa.column("question"),
        )

    def create(self, run: Run) -> str:
        with self._engine.begin() as conn:
            conn.execute(self._t.insert().values(
                run_id=run.run_id, session_id=run.session_id, run_type=run.run_type,
                status=run.status, from_at=run.from_at, to_at=run.to_at,
                total_in_range=run.total_in_range, analyzed_count=run.analyzed_count,
                truncated=run.truncated, sampling_policy=run.sampling_policy,
                chunk_count=run.chunk_count,
                prompt_id=run.prompt_id, prompt_version=run.prompt_version,
                prompt_sha256=run.prompt_sha256,
                prompt_assembled_sha256=run.prompt_assembled_sha256,
                merge_prompt_id=run.merge_prompt_id,
                merge_prompt_version=run.merge_prompt_version,
                merge_prompt_sha256=run.merge_prompt_sha256,
                merge_prompt_assembled_sha256=run.merge_prompt_assembled_sha256,
                model_id=run.model_id, model_params=run.model_params,
                started_at=run.started_at,
                finished_at=run.finished_at, duration_ms=run.duration_ms,
                error_kind=run.error_kind, error_stage=run.error_stage,
                error_detail_masked=run.error_detail_masked,
                request_id=run.request_id, snapshot_id=run.snapshot_id,
                thread_id=run.thread_id, turn_no=run.turn_no, question=run.question,
            ))
        return run.run_id

    def update_status(self, run_id: str, status: str, patch: dict | None = None) -> None:
        allowed = {
            "finished_at", "duration_ms", "total_in_range", "analyzed_count",
            "truncated", "sampling_policy", "chunk_count",
            "prompt_id", "prompt_version", "prompt_sha256", "prompt_assembled_sha256",
            "merge_prompt_id", "merge_prompt_version", "merge_prompt_sha256", "merge_prompt_assembled_sha256",
            "model_id", "model_params",
            "error_kind", "error_stage", "error_detail_masked", "snapshot_id",
        }
        values = {k: v for k, v in (patch or {}).items() if k in allowed}
        values["status"] = status
        with self._engine.begin() as conn:
            conn.execute(self._t.update().where(self._t.c.run_id == run_id).values(**values))

    def get(self, run_id: str) -> Run | None:
        with self._engine.connect() as conn:
            row = conn.execute(
                self._t.select().where(self._t.c.run_id == run_id)
            ).mappings().first()
        return _row_to_run(row) if row else None

    def list_by_session(self, session_id: str, limit: int = 50) -> list[Run]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                self._t.select().where(self._t.c.session_id == session_id)
                .order_by(self._t.c.started_at.desc()).limit(limit)
            ).mappings().all()
        return [_row_to_run(r) for r in rows]

    def find_by_idempotency(self, request_id: str) -> Run | None:
        with self._engine.connect() as conn:
            row = conn.execute(
                self._t.select().where(self._t.c.request_id == request_id)
            ).mappings().first()
        return _row_to_run(row) if row else None

    def list_by_status(self, status: str) -> list[Run]:
        """列出所有某状态的运行（用于启动恢复扫描 running 遗留）。"""
        with self._engine.connect() as conn:
            rows = conn.execute(
                self._t.select().where(self._t.c.status == status)
                .order_by(self._t.c.started_at.asc())
            ).mappings().all()
        return [_row_to_run(r) for r in rows]

    def find_active_in_session(
        self, session_id: str, from_at: float | None, to_at: float | None, run_type: str
    ) -> Run | None:
        """同场次/同范围/同类型的 queued 或 running 运行（防重复提交）。

        只拦 queued/running——终态（succeeded/failed/empty/cancelled/interrupted）
        不拦，允许用户重跑。严格幂等（含终态）由 request_id 参数的显式查找负责。
        """
        with self._engine.connect() as conn:
            rows = conn.execute(
                self._t.select().where(
                    (self._t.c.session_id == session_id)
                    & (self._t.c.run_type == run_type)
                    & (self._t.c.status.in_(["queued", "running"]))
                    & (self._t.c.from_at.is_(from_at))
                    & (self._t.c.to_at.is_(to_at))
                ).limit(1)
            ).mappings().all()
        return _row_to_run(rows[0]) if rows else None

    # --- DEV-31 多轮追问：线程判定与上下文组装查询 ---

    def find_latest_qa_in_scope(
        self, session_id: str, from_at: float | None, to_at: float | None
    ) -> Run | None:
        """同场次/同范围最近一条 QA run（任意状态，含 failed——线程归属口径）。

        DEV-31 §三 规则 1/2：线程判定用"最近一条 QA run"，不筛 status；
        上下文内容只取 succeeded 轮次由上层（assemble_context）负责。
        双 None 范围只与双 None 命中（is_ 精确匹配，None ≠ 0.0）。
        """
        with self._engine.connect() as conn:
            rows = conn.execute(
                self._t.select().where(
                    (self._t.c.session_id == session_id)
                    & (self._t.c.run_type == "qa")
                    & (self._t.c.from_at.is_(from_at))
                    & (self._t.c.to_at.is_(to_at))
                ).order_by(self._t.c.started_at.desc()).limit(1)
            ).mappings().all()
        return _row_to_run(rows[0]) if rows else None

    def list_by_thread(self, thread_id: str) -> list[Run]:
        """线程内全部 QA run 按 turn_no 升序（上下文组装输入）。

        不筛 status：失败轮次也返回，由 assemble_context 过滤（只取 succeeded）。
        """
        with self._engine.connect() as conn:
            rows = conn.execute(
                self._t.select().where(self._t.c.thread_id == thread_id)
                .order_by(self._t.c.turn_no.asc())
            ).mappings().all()
        return [_row_to_run(r) for r in rows]

    # --- DEV-32 同房间多场对比：取最近一条 succeeded 主题分析 ---

    def find_latest_succeeded_theme_by_session(self, session_id: str) -> Run | None:
        """某场最近一条 succeeded 的 theme_analysis run（最新非 succeeded 则回溯到更早 succeeded）。

        BR-32-03：每场必须已有 succeeded 主题分析才允许对比；对比不触发、不重跑单场分析。
        筛选 run_type='theme_analysis' AND status='succeeded'，按 started_at 倒序取第一条。
        注意 run_type 取值必须与 AnalysisAppService 落库的真实值一致（"theme_analysis"，
        见 analysis.py:199 / im_commands.RUN_TYPE_LABELS），否则真实链路永远查不到。
        """
        with self._engine.connect() as conn:
            rows = conn.execute(
                self._t.select().where(
                    (self._t.c.session_id == session_id)
                    & (self._t.c.run_type == "theme_analysis")
                    & (self._t.c.status == "succeeded")
                ).order_by(self._t.c.started_at.desc()).limit(1)
            ).mappings().all()
        return _row_to_run(rows[0]) if rows else None

    def sessions_with_succeeded_theme(self, session_ids: list[str]) -> set[str]:
        """DEV-41：批量判定哪些场次存在 succeeded 主题分析（与 compare 前置校验同口径）。"""
        ids = [sid for sid in session_ids if sid]
        if not ids:
            return set()
        with self._engine.connect() as conn:
            rows = conn.execute(
                sa.select(self._t.c.session_id).where(
                    self._t.c.session_id.in_(ids)
                    & (self._t.c.run_type == "theme_analysis")
                    & (self._t.c.status == "succeeded")
                ).distinct()
            ).all()
        return {r[0] for r in rows}

    # --- DEV-17 列表筛选扩展 ---

    def list_all(
        self,
        run_type: str | None = None,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[Run]:
        """全量运行列表（按 started_at 倒序），可选 run_type/status 筛选。"""
        stmt = self._t.select()
        if run_type:
            stmt = stmt.where(self._t.c.run_type == run_type)
        if status:
            stmt = stmt.where(self._t.c.status == status)
        stmt = stmt.order_by(self._t.c.started_at.desc()).limit(limit).offset(offset)
        with self._engine.connect() as conn:
            rows = conn.execute(stmt).mappings().all()
        return [_row_to_run(r) for r in rows]

    def list_by_session_with_filter(
        self,
        session_id: str,
        run_type: str | None = None,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[Run]:
        """指定场次的运行列表（按 started_at 倒序），可选 run_type/status 筛选。"""
        stmt = self._t.select().where(self._t.c.session_id == session_id)
        if run_type:
            stmt = stmt.where(self._t.c.run_type == run_type)
        if status:
            stmt = stmt.where(self._t.c.status == status)
        stmt = stmt.order_by(self._t.c.started_at.desc()).limit(limit).offset(offset)
        with self._engine.connect() as conn:
            rows = conn.execute(stmt).mappings().all()
        return [_row_to_run(r) for r in rows]

    def count_by_session(self, session_id: str) -> int:
        with self._engine.connect() as conn:
            return conn.execute(
                sa.select(sa.func.count()).select_from(self._t).where(
                    self._t.c.session_id == session_id
                )
            ).scalar_one()

    def count_all(
        self, run_type: str | None = None, status: str | None = None
    ) -> int:
        stmt = sa.select(sa.func.count()).select_from(self._t)
        if run_type:
            stmt = stmt.where(self._t.c.run_type == run_type)
        if status:
            stmt = stmt.where(self._t.c.status == status)
        with self._engine.connect() as conn:
            return conn.execute(stmt).scalar_one()


class SqlSnapshotRepository:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._snap = sa.table(
            "snapshots",
            sa.column("snapshot_id"), sa.column("session_id"), sa.column("run_id"),
            sa.column("from_at"), sa.column("to_at"), sa.column("total_in_range"),
            sa.column("analyzed_count"), sa.column("truncated"), sa.column("sampling_policy"),
            sa.column("coverage_json"), sa.column("payload_sha256"), sa.column("created_at"),
        )
        self._sc = sa.table(
            "snapshot_comments",
            sa.column("snapshot_id"), sa.column("selection_key"), sa.column("comment_id"),
            sa.column("author_name_masked"), sa.column("content"), sa.column("occurred_at"),
            sa.column("message_id"),
        )

    def create(self, snapshot: Snapshot, comments: list[SnapshotComment]) -> str:
        with self._engine.begin() as conn:
            conn.execute(self._snap.insert().values(
                snapshot_id=snapshot.snapshot_id, session_id=snapshot.session_id,
                run_id=snapshot.run_id, from_at=snapshot.from_at, to_at=snapshot.to_at,
                total_in_range=snapshot.total_in_range, analyzed_count=snapshot.analyzed_count,
                truncated=snapshot.truncated, sampling_policy=snapshot.sampling_policy,
                coverage_json=snapshot.coverage_json, payload_sha256=snapshot.payload_sha256,
                created_at=snapshot.created_at,
            ))
            if comments:
                conn.execute(self._sc.insert(), [
                    {
                        "snapshot_id": snapshot.snapshot_id,
                        "selection_key": c.selection_key,
                        "comment_id": c.comment_id,
                        "author_name_masked": c.author_name_masked,
                        "content": c.content,
                        "occurred_at": c.occurred_at,
                        "message_id": c.message_id,
                    }
                    for c in comments
                ])
        return snapshot.snapshot_id

    def get(self, snapshot_id: str) -> Snapshot | None:
        with self._engine.connect() as conn:
            row = conn.execute(
                self._snap.select().where(self._snap.c.snapshot_id == snapshot_id)
            ).mappings().first()
        if not row:
            return None
        return Snapshot(
            snapshot_id=row["snapshot_id"], session_id=row["session_id"], run_id=row["run_id"],
            from_at=row["from_at"], to_at=row["to_at"], total_in_range=row["total_in_range"],
            analyzed_count=row["analyzed_count"], truncated=row["truncated"],
            sampling_policy=row["sampling_policy"], coverage_json=row["coverage_json"],
            payload_sha256=row["payload_sha256"], created_at=row["created_at"],
        )

    def resolve(self, snapshot_id: str, selection_keys: list[str]) -> dict[str, SnapshotComment]:
        if not selection_keys:
            return {}
        with self._engine.connect() as conn:
            rows = conn.execute(
                self._sc.select().where(
                    sa.and_(
                        self._sc.c.snapshot_id == snapshot_id,
                        self._sc.c.selection_key.in_(selection_keys),
                    )
                )
            ).mappings().all()
        out: dict[str, SnapshotComment] = {}
        for r in rows:
            out[r["selection_key"]] = SnapshotComment(
                snapshot_id=r["snapshot_id"], selection_key=r["selection_key"],
                author_name_masked=r["author_name_masked"], content=r["content"],
                occurred_at=r["occurred_at"], comment_id=r["comment_id"],
                message_id=r["message_id"],
            )
        return out

    def resolve_many(
        self, snapshot_keys: dict[str, list[str]]
    ) -> dict[tuple[str, str], SnapshotComment]:
        """DEV-41：一次查询批量解析多个快照的指定 key（问答面板多轮共用，避免逐轮查询）。"""
        groups = [
            (sid, list(dict.fromkeys(keys)))
            for sid, keys in (snapshot_keys or {}).items()
            if sid and keys
        ]
        if not groups:
            return {}
        conds = [
            sa.and_(
                self._sc.c.snapshot_id == sid,
                self._sc.c.selection_key.in_(keys),
            )
            for sid, keys in groups
        ]
        with self._engine.connect() as conn:
            rows = conn.execute(sa.select(self._sc).where(sa.or_(*conds))).mappings().all()
        out: dict[tuple[str, str], SnapshotComment] = {}
        for r in rows:
            out[(r["snapshot_id"], r["selection_key"])] = SnapshotComment(
                snapshot_id=r["snapshot_id"], selection_key=r["selection_key"],
                author_name_masked=r["author_name_masked"], content=r["content"],
                occurred_at=r["occurred_at"], comment_id=r["comment_id"],
                message_id=r["message_id"],
            )
        return out

    def min_max_time(self, snapshot_id: str) -> tuple[float | None, float | None] | None:
        """DEV-41：快照实际评论起止时间；快照不存在返回 None（与“无评论”区分）。"""
        with self._engine.connect() as conn:
            exists = conn.execute(
                sa.select(self._snap.c.snapshot_id).where(self._snap.c.snapshot_id == snapshot_id)
            ).first()
            if exists is None:
                return None
            row = conn.execute(
                sa.select(
                    sa.func.min(self._sc.c.occurred_at),
                    sa.func.max(self._sc.c.occurred_at),
                ).where(self._sc.c.snapshot_id == snapshot_id)
            ).first()
        return (row[0], row[1]) if row else (None, None)

    def list_comments(self, snapshot_id: str) -> list[SnapshotComment]:
        """快照全量评论投影（按 selection_key 升序 = 冻结时顺序）。

        DEV-31 追问复用首轮快照时用它还原评论投影（selection_key 原样保留，
        保证追问证据键与首轮快照一致）。
        """
        with self._engine.connect() as conn:
            rows = conn.execute(
                self._sc.select().where(self._sc.c.snapshot_id == snapshot_id)
                .order_by(self._sc.c.selection_key.asc())
            ).mappings().all()
        return [
            SnapshotComment(
                snapshot_id=r["snapshot_id"], selection_key=r["selection_key"],
                author_name_masked=r["author_name_masked"], content=r["content"],
                occurred_at=r["occurred_at"], comment_id=r["comment_id"],
                message_id=r["message_id"],
            )
            for r in rows
        ]

    def delete_by_session(self, session_id: str) -> int:
        with self._engine.begin() as conn:
            snap_ids = [r[0] for r in conn.execute(
                sa.select(self._snap.c.snapshot_id).where(self._snap.c.session_id == session_id)
            ).all()]
            if snap_ids:
                conn.execute(self._sc.delete().where(self._sc.c.snapshot_id.in_(snap_ids)))
            result = conn.execute(self._snap.delete().where(self._snap.c.session_id == session_id))
        return result.rowcount or 0


class SqlConclusionRepository:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._t = sa.table(
            "conclusions",
            sa.column("conclusion_id"), sa.column("run_id"), sa.column("snapshot_id"),
            sa.column("type"), sa.column("ordinal"),
            sa.column("title"), sa.column("summary"), sa.column("salience"),
            sa.column("evidence_status"), sa.column("support_status"),
            sa.column("created_at"),
        )

    def create(self, conclusion: dict) -> str:
        with self._engine.begin() as conn:
            conn.execute(self._t.insert().values(**conclusion))
        return conclusion["conclusion_id"]

    def list_by_run(self, run_id: str) -> list[dict]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                self._t.select().where(self._t.c.run_id == run_id)
                .order_by(self._t.c.ordinal.asc())
            ).mappings().all()
        return [dict(r) for r in rows]

    def delete_by_run(self, run_id: str) -> int:
        with self._engine.begin() as conn:
            result = conn.execute(self._t.delete().where(self._t.c.run_id == run_id))
        return result.rowcount or 0


class SqlCitationRepository:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._t = sa.table(
            "citations",
            sa.column("citation_id"), sa.column("conclusion_id"),
            sa.column("selection_key"), sa.column("status"),
            sa.column("reason"), sa.column("checked_at"),
        )

    def create(self, citation: dict) -> str:
        with self._engine.begin() as conn:
            conn.execute(self._t.insert().values(**citation))
        return citation["citation_id"]

    def list_by_conclusion(self, conclusion_id: str) -> list[dict]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                self._t.select().where(self._t.c.conclusion_id == conclusion_id)
                .order_by(self._t.c.selection_key.asc())
            ).mappings().all()
        return [dict(r) for r in rows]

    def list_by_run(self, run_id: str) -> list[dict]:
        """通过 conclusions 间接查询某次运行的全部引用证据。"""
        from liveinsight.adapters.db import models as dbm

        with self._engine.connect() as conn:
            rows = conn.execute(
                sa.select(self._t, dbm.conclusions.c.snapshot_id)
                .select_from(
                    self._t.join(
                        dbm.conclusions,
                        self._t.c.conclusion_id == dbm.conclusions.c.conclusion_id,
                    )
                )
                .where(dbm.conclusions.c.run_id == run_id)
                .order_by(self._t.c.conclusion_id.asc(), self._t.c.selection_key.asc())
            ).mappings().all()
        return [dict(r) for r in rows]

    def delete_by_run(self, run_id: str) -> int:
        # citations 没有直接的 run_id 列——通过 conclusions 间接关联
        # 实际删除时通常是 AnalysisAppService 先 delete conclusions 级联
        # 但为了保险，这里也提供直接删除入口（conclusion_id IN 范围）
        with self._engine.begin() as conn:
            from liveinsight.adapters.db import models as dbm
            conn_ids = [r[0] for r in conn.execute(
                sa.select(dbm.conclusions.c.conclusion_id).where(
                    dbm.conclusions.c.run_id == run_id
                )
            ).all()]
            if conn_ids:
                result = conn.execute(self._t.delete().where(
                    self._t.c.conclusion_id.in_(conn_ids)
                ))
                return result.rowcount or 0
        return 0

    # --- DEV-34 RAG：单条 conclusion 的 citation 数量（evidence_count） ---
    def count_by_conclusion(self, conclusion_id: str) -> int:
        with self._engine.connect() as conn:
            result = conn.execute(
                sa.select(sa.func.count()).select_from(self._t).where(
                    self._t.c.conclusion_id == conclusion_id
                )
            ).scalar()
        return int(result or 0)


# ============================================================
# DEV-16: SqlReportRepository
# ============================================================

class SqlReportRepository:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._t = sa.table(
            "reports",
            sa.column("report_id"), sa.column("run_id"), sa.column("snapshot_id"),
            sa.column("format"), sa.column("file_path"), sa.column("file_sha256"),
            sa.column("data_source_type"), sa.column("contains_masked_pii"),
            sa.column("created_at"),
        )

    def create(self, report: dict) -> str:
        with self._engine.begin() as conn:
            conn.execute(self._t.insert().values(**report))
        return report["report_id"]

    def get(self, report_id: str) -> dict | None:
        with self._engine.connect() as conn:
            row = conn.execute(
                self._t.select().where(self._t.c.report_id == report_id)
            ).mappings().first()
        return dict(row) if row else None

    def list_by_run(self, run_id: str) -> list[dict]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                self._t.select().where(self._t.c.run_id == run_id)
                .order_by(self._t.c.created_at.desc())
            ).mappings().all()
        return [dict(r) for r in rows]

    def list_by_snapshot(self, snapshot_id: str) -> list[dict]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                self._t.select().where(self._t.c.snapshot_id == snapshot_id)
                .order_by(self._t.c.created_at.desc())
            ).mappings().all()
        return [dict(r) for r in rows]

    def find_by_run_and_format(self, run_id: str, format: str) -> dict | None:
        with self._engine.connect() as conn:
            row = conn.execute(
                self._t.select().where(
                    (self._t.c.run_id == run_id) & (self._t.c.format == format)
                ).order_by(self._t.c.created_at.desc())
            ).mappings().first()
        return dict(row) if row else None

    def delete(self, report_id: str) -> int:
        with self._engine.begin() as conn:
            result = conn.execute(
                self._t.delete().where(self._t.c.report_id == report_id)
            )
        return result.rowcount or 0

    def delete_by_run(self, run_id: str) -> int:
        with self._engine.begin() as conn:
            result = conn.execute(
                self._t.delete().where(self._t.c.run_id == run_id)
            )
        return result.rowcount or 0


# ==================================================================
# recording_gaps（FR-COL-001 P1 真实采集空档记录表仓储）
# ==================================================================

class SqlRecordingGapRepository:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        from liveinsight.adapters.db.models import recording_gaps
        self._t = recording_gaps

    def create(self, gap: dict) -> str:
        """插入一条空档记录。gap dict 需包含 collector_id、session_id、gap_type、started_at。"""
        gap_id = gap.get("gap_id") or _new_id("gap")
        with self._engine.begin() as conn:
            conn.execute(
                self._t.insert().values(
                    gap_id=gap_id,
                    collector_id=gap["collector_id"],
                    session_id=gap["session_id"],
                    gap_type=gap["gap_type"],
                    started_at=gap["started_at"],
                    ended_at=gap.get("ended_at"),
                    reason_detail=gap.get("reason_detail"),
                )
            )
        return gap_id

    def close_gap(self, gap_id: str, ended_at: float) -> None:
        """关闭指定空档记录（回填 ended_at）。"""
        with self._engine.begin() as conn:
            conn.execute(
                self._t.update()
                .where(self._t.c.gap_id == gap_id)
                .values(ended_at=ended_at)
            )

    def list_by_collector(self, collector_id: str) -> list[dict]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                self._t.select().where(self._t.c.collector_id == collector_id)
                .order_by(self._t.c.started_at.asc())
            ).mappings().all()
        return [dict(r) for r in rows]

    def list_by_session(self, session_id: str) -> list[dict]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                self._t.select().where(self._t.c.session_id == session_id)
                .order_by(self._t.c.started_at.asc())
            ).mappings().all()
        return [dict(r) for r in rows]

    def open_gaps_by_collector(self, collector_id: str) -> list[dict]:
        """返回指定采集实例中 ended_at 为 NULL（仍在空档中）的记录。"""
        with self._engine.connect() as conn:
            rows = conn.execute(
                self._t.select().where(
                    (self._t.c.collector_id == collector_id)
                    & (self._t.c.ended_at.is_(None))
                ).order_by(self._t.c.started_at.asc())
            ).mappings().all()
        return [dict(r) for r in rows]
