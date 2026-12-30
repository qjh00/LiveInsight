"""DEV-32 同房间多场对比：compare_* 四表仓储实现。

一个 SqlCompareRepository 覆盖 compare_runs / inputs / conclusions / citations 四表，
因为它们总是被 CompareAppService 一起使用（高内聚）。风格与 SqlConclusionRepository /
SqlCitationRepository 一致：sa.Table 轻量表对象 + engine.begin() 事务。
"""
from __future__ import annotations

import uuid

from liveinsight.adapters.db.models import (
    compare_citations,
    compare_conclusions,
    compare_run_inputs,
    compare_runs,
)


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


class SqlCompareRepository:
    def __init__(self, engine) -> None:
        self._engine = engine
        self._runs = compare_runs
        self._inputs = compare_run_inputs
        self._conclusions = compare_conclusions
        self._citations = compare_citations

    # ============================================================
    # compare_runs
    # ============================================================
    def create_run(self, record: dict) -> str:
        with self._engine.begin() as conn:
            conn.execute(self._runs.insert().values(**record))
        return record["compare_run_id"]

    def get_run(self, compare_run_id: str) -> dict | None:
        with self._engine.begin() as conn:
            row = conn.execute(
                self._runs.select().where(self._runs.c.compare_run_id == compare_run_id)
            ).mappings().first()
        return dict(row) if row else None

    def update_run_status(self, compare_run_id: str, status: str | None = None, patch: dict | None = None) -> None:
        values = dict(patch or {})
        if status is not None:
            values["status"] = status
        if not values:
            return
        with self._engine.begin() as conn:
            conn.execute(
                self._runs.update()
                .where(self._runs.c.compare_run_id == compare_run_id)
                .values(**values)
            )

    def find_by_request_id(self, request_id: str) -> dict | None:
        with self._engine.begin() as conn:
            row = conn.execute(
                self._runs.select().where(self._runs.c.request_id == request_id)
            ).mappings().first()
        return dict(row) if row else None

    def list_by_room(self, room_id: str, limit: int = 50) -> list[dict]:
        with self._engine.begin() as conn:
            rows = conn.execute(
                self._runs.select()
                .where(self._runs.c.room_id == room_id)
                .order_by(self._runs.c.started_at.desc())
                .limit(limit)
            ).mappings().all()
        return [dict(r) for r in rows]

    # ============================================================
    # compare_run_inputs
    # ============================================================
    def add_inputs(self, compare_run_id: str, inputs: list[dict]) -> None:
        if not inputs:
            return
        rows = [dict(i, compare_run_id=compare_run_id) for i in inputs]
        with self._engine.begin() as conn:
            conn.execute(self._inputs.insert(), rows)

    def list_inputs(self, compare_run_id: str) -> list[dict]:
        with self._engine.begin() as conn:
            rows = conn.execute(
                self._inputs.select()
                .where(self._inputs.c.compare_run_id == compare_run_id)
                .order_by(self._inputs.c.ordinal.asc())
            ).mappings().all()
        return [dict(r) for r in rows]

    # ============================================================
    # compare_conclusions
    # ============================================================
    def add_conclusions(self, compare_run_id: str, conclusions: list[dict]) -> list[str]:
        ids: list[str] = []
        with self._engine.begin() as conn:
            for c in conclusions:
                cid = _new_id("cc")
                ids.append(cid)
                conn.execute(
                    self._conclusions.insert().values(
                        compare_conclusion_id=cid, compare_run_id=compare_run_id, **c
                    )
                )
        return ids

    def list_conclusions(self, compare_run_id: str) -> list[dict]:
        with self._engine.begin() as conn:
            rows = conn.execute(
                self._conclusions.select()
                .where(self._conclusions.c.compare_run_id == compare_run_id)
                .order_by(self._conclusions.c.ordinal.asc())
            ).mappings().all()
        return [dict(r) for r in rows]

    # ============================================================
    # compare_citations
    # ============================================================
    def add_citations(self, compare_conclusion_id: str, citations: list[dict]) -> None:
        if not citations:
            return
        rows = [
            dict(c, compare_citation_id=_new_id("ccit"), compare_conclusion_id=compare_conclusion_id)
            for c in citations
        ]
        with self._engine.begin() as conn:
            conn.execute(self._citations.insert(), rows)

    def list_citations_by_conclusion(self, compare_conclusion_id: str) -> list[dict]:
        with self._engine.begin() as conn:
            rows = conn.execute(
                self._citations.select().where(
                    self._citations.c.compare_conclusion_id == compare_conclusion_id
                )
            ).mappings().all()
        return [dict(r) for r in rows]

    def list_citations_by_run(self, compare_run_id: str) -> list[dict]:
        with self._engine.begin() as conn:
            stmt = (
                self._citations.select()
                .join(
                    self._conclusions,
                    self._citations.c.compare_conclusion_id
                    == self._conclusions.c.compare_conclusion_id,
                )
                .where(self._conclusions.c.compare_run_id == compare_run_id)
            )
            rows = conn.execute(stmt).mappings().all()
        return [dict(r) for r in rows]

    # ============================================================
    # 启动恢复（应用启动时遗留 running → interrupted，不自动重跑）
    # ============================================================
    def list_running(self) -> list[dict]:
        with self._engine.begin() as conn:
            rows = conn.execute(
                self._runs.select().where(self._runs.c.status == "running")
            ).mappings().all()
        return [dict(r) for r in rows]

    def mark_interrupted_running(self) -> int:
        with self._engine.begin() as conn:
            result = conn.execute(
                self._runs.update().where(self._runs.c.status == "running").values(status="interrupted")
            )
        return result.rowcount or 0
