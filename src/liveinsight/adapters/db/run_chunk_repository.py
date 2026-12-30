"""run_chunks 仓储适配器（SQLite 实现）。

run_chunks 是 runs 的子表——每块 Map/Reduce 的独立状态。
status 取值：queued / running / succeeded / failed。
"""
from __future__ import annotations

import uuid
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Engine

from liveinsight.adapters.db.models import run_chunks as _table


class SqlRunChunkRepository:
    """实现 ports.RunChunkRepository Protocol。"""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    # ------------------------------------------------------------
    # 初始化（一次 insert 所有块 → queued）
    # ------------------------------------------------------------

    def create_many(self, run_id: str, chunks: list[dict]) -> None:
        """为一个 run 一次性插入所有块，status=queued。"""
        rows = []
        for i, chunk in enumerate(chunks):
            rows.append({
                "run_chunk_id": uuid.uuid4().hex,
                "run_id": run_id,
                "chunk_no": chunk.get("chunk_no", i + 1),
                "from_at": chunk.get("from_at", 0.0),
                "to_at": chunk.get("to_at", 0.0),
                "comment_count": chunk.get("comment_count", 0),
                "token_estimate": chunk.get("token_estimate"),
                "status": "queued",
                "attempts": 0,
                "error_kind": None,
                "started_at": None,
                "finished_at": None,
            })
        if rows:
            with self._engine.begin() as conn:
                conn.execute(_table.insert(), rows)

    # ------------------------------------------------------------
    # 列表
    # ------------------------------------------------------------

    def list_by_run(self, run_id: str) -> list[dict]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                _table.select()
                .where(_table.c.run_id == run_id)
                .order_by(_table.c.chunk_no)
            ).mappings().all()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------
    # 状态 upsert（核心！Map 块级状态迁移靠这个）
    # ------------------------------------------------------------

    def upsert_status(
        self,
        run_id: str,
        chunk_no: int,
        status: str,
        *,
        attempts: int | None = None,
        error_kind: str | None = None,
        started_at: float | None = None,
        finished_at: float | None = None,
    ) -> None:
        """更新某块的状态 + 可选的辅助字段。

        用途（AnalysisPipeline 内部调用）：
          1. 块开始执行 → upsert_status(..., status="running", started_at=now)
          2. 块成功 → upsert_status(..., status="succeeded", attempts=N, finished_at=now)
          3. 块失败 → upsert_status(..., status="failed", error_kind=..., attempts=N, finished_at=now)
        """
        patch: dict[str, Any] = {"status": status}
        if attempts is not None:
            patch["attempts"] = attempts
        if error_kind is not None:
            patch["error_kind"] = error_kind
        if started_at is not None:
            patch["started_at"] = started_at
        if finished_at is not None:
            patch["finished_at"] = finished_at

        with self._engine.begin() as conn:
            conn.execute(
                _table.update()
                .where(
                    (_table.c.run_id == run_id)
                    & (_table.c.chunk_no == chunk_no)
                )
                .values(**patch)
            )

    # ------------------------------------------------------------
    # DEV-18 删除
    # ------------------------------------------------------------

    def delete_by_run(self, run_id: str) -> int:
        with self._engine.begin() as conn:
            result = conn.execute(
                _table.delete().where(_table.c.run_id == run_id)
            )
        return result.rowcount or 0

    def delete_by_session(self, session_id: str) -> int:
        with self._engine.begin() as conn:
            from sqlalchemy import select
            from liveinsight.adapters.db.models import runs as _run_table
            run_ids = [
                r[0] for r in conn.execute(
                    select(_run_table.c.run_id).where(
                        _run_table.c.session_id == session_id
                    )
                ).all()
            ]
            if not run_ids:
                return 0
            result = conn.execute(
                _table.delete().where(_table.c.run_id.in_(run_ids))
            )
        return result.rowcount or 0
