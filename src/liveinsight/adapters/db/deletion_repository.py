"""DEV-18 删除审计仓储。

deletion_audits 表：delete_id PK / scope / session_id / counts_json / status
                   artifact_paths_left / requested_at / finished_at / error_detail_masked
"""
from __future__ import annotations

import json
import uuid

import sqlalchemy as sa
from sqlalchemy import Engine

from liveinsight.adapters.db.models import deletion_audits as _t


class SqlDeletionAuditRepository:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def create(self, audit: dict) -> str:
        """创建审计记录。audit dict 接业务层传入。"""
        row = dict(audit)
        if "delete_id" not in row:
            row["delete_id"] = uuid.uuid4().hex
        if isinstance(row.get("counts_json"), (dict, list)):
            row["counts_json"] = json.dumps(row["counts_json"], ensure_ascii=False)
        if isinstance(row.get("artifact_paths_left"), list):
            row["artifact_paths_left"] = json.dumps(row["artifact_paths_left"], ensure_ascii=False)
        with self._engine.begin() as conn:
            conn.execute(_t.insert().values(**row))
        return row["delete_id"]

    def get(self, delete_id: str) -> dict | None:
        with self._engine.connect() as conn:
            row = conn.execute(
                _t.select().where(_t.c.delete_id == delete_id)
            ).mappings().first()
        if not row:
            return None
        d = dict(row)
        if d.get("counts_json"):
            try:
                d["counts_json"] = json.loads(d["counts_json"])
            except (TypeError, json.JSONDecodeError):
                pass
        if d.get("artifact_paths_left"):
            try:
                d["artifact_paths_left"] = json.loads(d["artifact_paths_left"])
            except (TypeError, json.JSONDecodeError):
                pass
        return d

    def list_recent(self, limit: int = 20) -> list[dict]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                _t.select().order_by(_t.c.requested_at.desc()).limit(limit)
            ).mappings().all()
        result = []
        for r in rows:
            d = dict(r)
            if d.get("counts_json"):
                try:
                    d["counts_json"] = json.loads(d["counts_json"])
                except (TypeError, json.JSONDecodeError):
                    pass
            if d.get("artifact_paths_left"):
                try:
                    d["artifact_paths_left"] = json.loads(d["artifact_paths_left"])
                except (TypeError, json.JSONDecodeError):
                    pass
            result.append(d)
        return result

    def update_status(
        self,
        delete_id: str,
        status: str,
        patch: dict | None = None,
    ) -> None:
        values: dict[str, object] = {"status": status}
        if patch:
            for k, v in patch.items():
                if k in ("finished_at", "error_detail_masked", "artifact_paths_left"):
                    if k == "artifact_paths_left" and isinstance(v, list):
                        v = json.dumps(v, ensure_ascii=False)
                    values[k] = v
        with self._engine.begin() as conn:
            conn.execute(
                _t.update().where(_t.c.delete_id == delete_id).values(**values)
            )

    def list_all_raw(self) -> list[dict]:
        """scope=all 时备份现有审计记录用。"""
        with self._engine.connect() as conn:
            rows = conn.execute(_t.select().order_by(_t.c.requested_at)).mappings().all()
        return [dict(r) for r in rows]
