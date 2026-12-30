"""快照仓储适配器（SQLite 实现，SQLAlchemy Core）。

快照**不可变**：无 update 方法；delete_by_session 只随场次删除级联执行（BR-007）。
create 写 snapshot 元信息 + 同一事务内写 snapshot_comments（事务保护）。
"""
from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Engine

from liveinsight.domain.models import Snapshot, SnapshotComment
from liveinsight.adapters.db.models import snapshots as _snap_table
from liveinsight.adapters.db.models import snapshot_comments as _snap_cmt_table


class SqlSnapshotRepository:
    """实现 ports.SnapshotRepository Protocol。"""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    # ------------------------------------------------------------
    # 写入（仅 create；应用层不暴露 update）
    # ------------------------------------------------------------

    def create(self, snapshot: Snapshot, comments: list[SnapshotComment]) -> str:
        """创建快照 + 快照评论，同一事务内写入。"""
        with self._engine.begin() as conn:
            conn.execute(
                _snap_table.insert().values(
                    snapshot_id=snapshot.snapshot_id,
                    session_id=snapshot.session_id,
                    run_id=snapshot.run_id,
                    from_at=snapshot.from_at,
                    to_at=snapshot.to_at,
                    total_in_range=snapshot.total_in_range,
                    analyzed_count=snapshot.analyzed_count,
                    truncated=snapshot.truncated,
                    sampling_policy=snapshot.sampling_policy,
                    coverage_json=snapshot.coverage_json,
                    payload_sha256=snapshot.payload_sha256,
                    created_at=snapshot.created_at,
                )
            )
            if comments:
                conn.execute(
                    _snap_cmt_table.insert(),
                    [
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
                    ],
                )
        return snapshot.snapshot_id

    # ------------------------------------------------------------
    # 只读查询
    # ------------------------------------------------------------

    def get(self, snapshot_id: str) -> Snapshot | None:
        with self._engine.connect() as conn:
            row = conn.execute(
                _snap_table.select().where(_snap_table.c.snapshot_id == snapshot_id)
            ).mappings().first()
        if row is None:
            return None
        return self._row_to_snapshot(row)

    def resolve(
        self, snapshot_id: str, selection_keys: list[str]
    ) -> dict[str, SnapshotComment]:
        """按 selection_key 列表查快照评论；返回 dict[selection_key, SnapshotComment]。"""
        if not selection_keys:
            return {}
        with self._engine.connect() as conn:
            rows = conn.execute(
                _snap_cmt_table.select().where(
                    sa.and_(
                        _snap_cmt_table.c.snapshot_id == snapshot_id,
                        _snap_cmt_table.c.selection_key.in_(selection_keys),
                    )
                )
            ).mappings().all()
        return {r["selection_key"]: self._row_to_snapshot_comment(r) for r in rows}

    def get_comments(self, snapshot_id: str) -> list[SnapshotComment]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                _snap_cmt_table.select()
                .where(_snap_cmt_table.c.snapshot_id == snapshot_id)
                .order_by(_snap_cmt_table.c.selection_key)
            ).mappings().all()
        return [self._row_to_snapshot_comment(r) for r in rows]

    def get_comments_dicts(self, snapshot_id: str) -> list[dict]:
        """返回 dict 列表（应用层计算 payload_sha256 需要）。"""
        with self._engine.connect() as conn:
            rows = conn.execute(
                _snap_cmt_table.select()
                .where(_snap_cmt_table.c.snapshot_id == snapshot_id)
                .order_by(_snap_cmt_table.c.selection_key)
            ).mappings().all()
        return [dict(r) for r in rows]

    def list_by_session(self, session_id: str) -> list[Snapshot]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                _snap_table.select()
                .where(_snap_table.c.session_id == session_id)
                .order_by(_snap_table.c.created_at)
            ).mappings().all()
        return [self._row_to_snapshot(r) for r in rows]

    def select_keys(self, snapshot_id: str) -> list[str]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                sa.select(_snap_cmt_table.c.selection_key)
                .where(_snap_cmt_table.c.snapshot_id == snapshot_id)
                .order_by(_snap_cmt_table.c.selection_key)
            ).all()
        return [r[0] for r in rows]

    def exists_by_run(self, run_id: str) -> bool:
        """检查某 run_id 是否已有快照（用于 freeze 幂等）。"""
        with self._engine.connect() as conn:
            row = conn.execute(
                _snap_table.select().where(_snap_table.c.run_id == run_id)
            ).mappings().first()
        return row is not None

    # ------------------------------------------------------------
    # 删除（只随场次级联执行）
    # ------------------------------------------------------------

    def delete_by_session(self, session_id: str) -> int:
        with self._engine.begin() as conn:
            # 先删 snapshot_comments
            snap_ids = [
                r[0]
                for r in conn.execute(
                    sa.select(_snap_table.c.snapshot_id).where(
                        _snap_table.c.session_id == session_id
                    )
                ).all()
            ]
            if snap_ids:
                conn.execute(
                    _snap_cmt_table.delete().where(
                        _snap_cmt_table.c.snapshot_id.in_(snap_ids)
                    )
                )
            result = conn.execute(
                _snap_table.delete().where(_snap_table.c.session_id == session_id)
            )
        return result.rowcount or 0

    # ------------------------------------------------------------
    # 内部转换
    # ------------------------------------------------------------

    @staticmethod
    def _row_to_snapshot(row: Any) -> Snapshot:
        return Snapshot(
            snapshot_id=row["snapshot_id"],
            session_id=row["session_id"],
            run_id=row["run_id"],
            from_at=row["from_at"],
            to_at=row["to_at"],
            total_in_range=row["total_in_range"],
            analyzed_count=row["analyzed_count"],
            truncated=row["truncated"],
            sampling_policy=row["sampling_policy"],
            coverage_json=row["coverage_json"],
            payload_sha256=row["payload_sha256"],
            created_at=row["created_at"],
        )

    @staticmethod
    def _row_to_snapshot_comment(row: Any) -> SnapshotComment:
        return SnapshotComment(
            snapshot_id=row["snapshot_id"],
            selection_key=row["selection_key"],
            author_name_masked=row["author_name_masked"],
            content=row["content"],
            occurred_at=row["occurred_at"],
            comment_id=row.get("comment_id"),
            message_id=row.get("message_id"),
        )
