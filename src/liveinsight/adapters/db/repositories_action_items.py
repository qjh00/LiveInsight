"""DEV-ACT-01：行动项仓储（独立文件，避免把一切塞进 repositories.py）。

模式和 SqlSessionRepository 完全一致：Engine 注入 + sa.table 声明 + 纯方法。
"""
from __future__ import annotations

import time
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Engine

from liveinsight.domain.models import ActionItem


def _row_to_action_item(row: Any) -> ActionItem:
    return ActionItem(
        item_id=row["item_id"],
        session_id=row["session_id"],
        title=row["title"],
        status=row["status"],
        note=row["note"],
        owner=row["owner"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


class SqlActionItemRepository:
    """SQLite 行动项仓储。"""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._t = sa.table(
            "action_items",
            sa.column("item_id"), sa.column("session_id"),
            sa.column("title"), sa.column("note"), sa.column("owner"),
            sa.column("status"),
            sa.column("created_at"), sa.column("updated_at"),
        )

    # ---- 写 ----

    def create(self, item: ActionItem) -> str:
        now = time.time()
        with self._engine.begin() as conn:
            conn.execute(
                self._t.insert().values(
                    item_id=item.item_id,
                    session_id=item.session_id,
                    title=item.title,
                    note=item.note,
                    owner=item.owner,
                    status=item.status,
                    created_at=now,
                    updated_at=now,
                )
            )
        return item.item_id

    def update(self, item_id: str, patch: dict) -> ActionItem:
        """更新行动项。patch 只允许 title/note/owner/status 四个字段。"""
        allowed = {"title", "note", "owner", "status"}
        values = {k: v for k, v in patch.items() if k in allowed}
        values["updated_at"] = time.time()
        with self._engine.begin() as conn:
            result = conn.execute(
                self._t.update().where(self._t.c.item_id == item_id).values(**values)
            )
            if result.rowcount == 0:
                raise KeyError(f"action item not found: {item_id}")
        return self.get(item_id)  # type: ignore[return-value]  # 刚写完必定存在

    def delete(self, item_id: str) -> int:
        with self._engine.begin() as conn:
            result = conn.execute(self._t.delete().where(self._t.c.item_id == item_id))
        return result.rowcount or 0

    # ---- 读 ----

    def get(self, item_id: str) -> ActionItem | None:
        with self._engine.connect() as conn:
            row = conn.execute(
                self._t.select().where(self._t.c.item_id == item_id)
            ).mappings().first()
        return _row_to_action_item(row) if row else None

    def list_by_session(self, session_id: str) -> list[ActionItem]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                self._t.select()
                .where(self._t.c.session_id == session_id)
                .order_by(self._t.c.created_at.desc())
            ).mappings().all()
        return [_row_to_action_item(r) for r in rows]
