"""热词仓储 + Session 情绪洞察仓储（FR-COL-002）。"""
from __future__ import annotations

import time
import uuid

import sqlalchemy as sa


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


# ---------------------------------------------------------------- Hotword Repository

class SqlHotwordRepository:
    def __init__(self, engine: sa.Engine):
        self._engine = engine
        self._t = sa.table(
            "hotwords",
            sa.column("hotword_id"), sa.column("session_id"),
            sa.column("term"), sa.column("frequency"),
            sa.column("sentiment"), sa.column("rank"), sa.column("created_at"),
        )

    def bulk_insert(self, session_id: str, rows: list[dict]) -> int:
        """批量写入，返回成功条数。rows: [{term, frequency, sentiment?, rank}]"""
        if not rows:
            return 0
        now = time.time()
        values = [
            {
                "hotword_id": _new_id("hw"),
                "session_id": session_id,
                "term": r["term"],
                "frequency": r["frequency"],
                "sentiment": r.get("sentiment"),
                "rank": i + 1,
                "created_at": now,
            }
            for i, r in enumerate(rows)
        ]
        with self._engine.begin() as conn:
            conn.execute(self._t.insert(), values)
        return len(values)

    def list_by_session(self, session_id: str, limit: int = 50) -> list[dict]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                self._t.select()
                .where(self._t.c.session_id == session_id)
                .order_by(self._t.c.rank.asc())
                .limit(limit)
            ).mappings().all()
        return [dict(r) for r in rows]

    def delete_by_session(self, session_id: str) -> int:
        with self._engine.begin() as conn:
            result = conn.execute(self._t.delete().where(self._t.c.session_id == session_id))
        return result.rowcount or 0


# ---------------------------------------------------------------- SessionInsight Repository

class SqlSessionInsightRepository:
    def __init__(self, engine: sa.Engine):
        self._engine = engine
        self._t = sa.table(
            "session_insights",
            sa.column("insight_id"), sa.column("session_id"),
            sa.column("sentiment_score"), sa.column("sentiment_label"),
            sa.column("summary"), sa.column("highlights"),
            sa.column("prompt_id"), sa.column("prompt_version"),
            sa.column("model_id"), sa.column("created_at"), sa.column("error"),
        )

    def upsert(self, session_id: str, *, prompt_id: str, prompt_version: str, model_id: str,
               sentiment_score: float | None, sentiment_label: str | None,
               summary: str | None, highlights_json: str | None, error: str | None = None) -> str:
        now = time.time()
        existing = self.get_by_session(session_id)
        with self._engine.begin() as conn:
            if existing:
                conn.execute(
                    self._t.update()
                    .where(self._t.c.session_id == session_id)
                    .values(
                        sentiment_score=sentiment_score, sentiment_label=sentiment_label,
                        summary=summary, highlights=highlights_json,
                        prompt_id=prompt_id, prompt_version=prompt_version, model_id=model_id,
                        created_at=now, error=error,
                    )
                )
                return existing["insight_id"]
            else:
                conn.execute(
                    self._t.insert().values(
                        insight_id=_new_id("ins"), session_id=session_id,
                        sentiment_score=sentiment_score, sentiment_label=sentiment_label,
                        summary=summary, highlights=highlights_json,
                        prompt_id=prompt_id, prompt_version=prompt_version, model_id=model_id,
                        created_at=now, error=error,
                    )
                )
                # 重新 get 返回完整行
        row = self.get_by_session(session_id)
        return row["insight_id"] if row else ""

    def get_by_session(self, session_id: str) -> dict | None:
        with self._engine.connect() as conn:
            row = conn.execute(
                self._t.select().where(self._t.c.session_id == session_id)
            ).mappings().first()
        return dict(row) if row else None
