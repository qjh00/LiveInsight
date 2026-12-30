"""雷达快照仓储（FR-RT-001）。

职责：持久化每次滑动窗口热词/情绪快照，供实时雷达前端轮询。
设计原则：
  - BR-RT-005：雷达快照只读，不支持手动 update 单条
  - BR-RT-005：Session 删除时级联清理 delete_by_session
  - UNIQUE(session_id, window_start)：同一滑动窗口不重复落库（ON CONFLICT DO NOTHING）
"""
from __future__ import annotations

import json
import time
import uuid

import sqlalchemy as sa


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


class SqlRadarSnapshotRepository:
    def __init__(self, engine: sa.Engine):
        self._engine = engine
        self._t = sa.table(
            "radar_snapshots",
            sa.column("snapshot_id"), sa.column("session_id"),
            sa.column("window_start"), sa.column("window_end"),
            sa.column("comment_count"), sa.column("hotwords_json"),
            sa.column("sentiment_score"), sa.column("sentiment_label"),
            sa.column("sentiment_summary"), sa.column("llm_error"),
            sa.column("created_at"),
        )

    # -------------------------------------------------- create（幂等）

    def create(self, data: dict) -> str:
        """插入一条雷达快照，返回 snapshot_id。

        UNIQUE(session_id, window_start) 保证同一滑动窗口不重复插入；
        ON CONFLICT DO NOTHING 时返回已有行的 snapshot_id（查一次）。
        """
        sid = data["session_id"]
        ws = data["window_start"]

        # 先查是否已存在（幂等语义：同 window_start 只插一次）
        existing = self._find_by_window(sid, ws)
        if existing:
            return existing["snapshot_id"]

        snap_id = _new_id("rdr")
        now = time.time()

        insert_values = {
            "snapshot_id": snap_id,
            "session_id": sid,
            "window_start": ws,
            "window_end": data["window_end"],
            "comment_count": data["comment_count"],
            "hotwords_json": data["hotwords_json"],
            "sentiment_score": data.get("sentiment_score"),
            "sentiment_label": data.get("sentiment_label"),
            "sentiment_summary": data.get("sentiment_summary"),
            "llm_error": data.get("llm_error"),
            "created_at": now,
        }
        with self._engine.begin() as conn:
            conn.execute(self._t.insert().values(**insert_values))
        return snap_id

    # -------------------------------------------------- 查询

    def _find_by_window(self, session_id: str, window_start: float) -> dict | None:
        """内部工具：同 session + window_start 的快照。"""
        with self._engine.connect() as conn:
            row = conn.execute(
                self._t.select()
                .where(
                    (self._t.c.session_id == session_id)
                    & (self._t.c.window_start == window_start)
                )
                .limit(1)
            ).mappings().first()
        return dict(row) if row else None

    def get_by_id(self, snapshot_id: str) -> dict | None:
        with self._engine.connect() as conn:
            row = conn.execute(
                self._t.select().where(self._t.c.snapshot_id == snapshot_id)
            ).mappings().first()
        return dict(row) if row else None

    def get_current(self, session_id: str) -> dict | None:
        """取某 session 最新一条（按 window_end 倒序）。"""
        with self._engine.connect() as conn:
            row = conn.execute(
                self._t.select()
                .where(self._t.c.session_id == session_id)
                .order_by(self._t.c.window_end.desc())
                .limit(1)
            ).mappings().first()
        return dict(row) if row else None

    def list_by_session(self, session_id: str, *, limit: int = 50, offset: int = 0) -> list[dict]:
        """历史快照列表，按 window_end 倒序。"""
        with self._engine.connect() as conn:
            rows = conn.execute(
                self._t.select()
                .where(self._t.c.session_id == session_id)
                .order_by(self._t.c.window_end.desc())
                .limit(limit)
                .offset(offset)
            ).mappings().all()
        return [dict(r) for r in rows]

    # -------------------------------------------------- 删除

    def delete_by_session(self, session_id: str) -> int:
        """级联删除某 session 的全部雷达快照（Session 删除时调用）。"""
        with self._engine.begin() as conn:
            result = conn.execute(
                self._t.delete().where(self._t.c.session_id == session_id)
            )
        return result.rowcount or 0

    # -------------------------------------------------- 辅助：JSON 反序列化

    @staticmethod
    def parse_hotwords(row: dict | str | None) -> list[dict]:
        """从 hotwords_json 解析热词列表（供前端/Service 层使用）。

        兼容两种调用口径：
          - dict 行（来自仓储查询结果）：取 row["hotwords_json"]
          - str 原始 JSON（来自路由层直接传列值）：直接解析
        """
        if isinstance(row, str):
            raw = row
        elif isinstance(row, dict):
            raw = row.get("hotwords_json")
        else:
            return []
        if not raw:
            return []
        try:
            parsed = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return []
        return parsed if isinstance(parsed, list) else []
