"""API Key + Audit Logs 仓储实现（DEV-35 ENT-T1c）。

风格：SQLAlchemy Core + engine.begin() 事务 + sa.table 延迟定义。
与 repositories.py 风格一致，避免 models.py 元数据导入循环。

表 api_keys 存储三个 hash 相关字段：
  - key_hash        = SHA-256(plaintext)          —— 唯一索引，用于快速查表定位
  - key_salt        = 随机 16 字节 hex             —— 防彩虹表
  - key_salted_hash = SHA-256(salt + plaintext)   —— hmac.compare_digest 恒定时间验证
"""
from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.engine import Engine


class SqlApiKeyRepository:
    """api_keys 表仓储。"""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._t = sa.table(
            "api_keys",
            sa.column("key_id"), sa.column("name"),
            sa.column("key_hash"), sa.column("key_salt"), sa.column("key_salted_hash"),
            sa.column("key_prefix"),
            sa.column("is_active"), sa.column("expires_at"),
            sa.column("rate_limit_override"),
            sa.column("created_at"), sa.column("last_used_at"),
        )

    def create(
        self,
        *,
        key_id: str,
        name: str,
        key_hash: str,
        key_salt: str,
        key_salted_hash: str,
        key_prefix: str,
        created_at: float,
        is_active: int = 1,
        expires_at: float | None = None,
        rate_limit_override: int | None = None,
    ) -> None:
        with self._engine.begin() as conn:
            conn.execute(
                self._t.insert().values(
                    key_id=key_id, name=name,
                    key_hash=key_hash, key_salt=key_salt, key_salted_hash=key_salted_hash,
                    key_prefix=key_prefix,
                    is_active=is_active, expires_at=expires_at,
                    rate_limit_override=rate_limit_override,
                    created_at=created_at, last_used_at=None,
                )
            )

    def get_by_key_id(self, key_id: str) -> dict | None:
        with self._engine.connect() as conn:
            row = conn.execute(
                self._t.select().where(self._t.c.key_id == key_id)
            ).mappings().first()
            return dict(row) if row else None

    def get_by_lookup_hash(self, key_hash: str) -> dict | None:
        """用 lookup_hash (= SHA-256(plaintext)) 快速定位。"""
        with self._engine.connect() as conn:
            row = conn.execute(
                self._t.select().where(self._t.c.key_hash == key_hash)
            ).mappings().first()
            return dict(row) if row else None

    def list_all(self) -> list[dict]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                self._t.select().order_by(self._t.c.created_at.desc())
            ).mappings().all()
            return [dict(r) for r in rows]

    def list_active(self) -> list[dict]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                self._t.select()
                .where(self._t.c.is_active == 1)
                .order_by(self._t.c.created_at.desc())
            ).mappings().all()
            return [dict(r) for r in rows]

    def count_active(self) -> int:
        with self._engine.connect() as conn:
            row = conn.execute(
                sa.select(sa.func.count()).select_from(self._t).where(self._t.c.is_active == 1)
            ).fetchone()
            return row[0] if row else 0

    def disable(self, key_id: str) -> None:
        with self._engine.begin() as conn:
            conn.execute(
                self._t.update().where(self._t.c.key_id == key_id).values(is_active=0)
            )

    def touch_last_used(self, key_id: str, ts: float) -> None:
        with self._engine.begin() as conn:
            conn.execute(
                self._t.update().where(self._t.c.key_id == key_id).values(last_used_at=ts)
            )


class SqlApiAuditLogRepository:
    """api_audit_logs 表仓储。"""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._t = sa.table(
            "api_audit_logs",
            sa.column("audit_id"), sa.column("api_key_id"), sa.column("method"),
            sa.column("path"), sa.column("status_code"), sa.column("duration_ms"),
            sa.column("model_id"), sa.column("error_code"), sa.column("created_at"),
        )

    def create(
        self,
        *,
        audit_id: str,
        api_key_id: str,
        method: str,
        path: str,
        status_code: int,
        duration_ms: int,
        created_at: float,
        model_id: str | None = None,
        error_code: str | None = None,
    ) -> None:
        with self._engine.begin() as conn:
            conn.execute(
                self._t.insert().values(
                    audit_id=audit_id, api_key_id=api_key_id, method=method,
                    path=path, status_code=status_code, duration_ms=duration_ms,
                    model_id=model_id, error_code=error_code, created_at=created_at,
                )
            )

    def list_by_key(self, api_key_id: str, *, limit: int = 50) -> list[dict]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                self._t.select()
                .where(self._t.c.api_key_id == api_key_id)
                .order_by(self._t.c.created_at.desc())
                .limit(limit)
            ).mappings().all()
            return [dict(r) for r in rows]

    def list_by_range(self, *, from_at: float | None, to_at: float | None) -> list[dict]:
        stmt = self._t.select().order_by(self._t.c.created_at)
        if from_at is not None:
            stmt = stmt.where(self._t.c.created_at >= from_at)
        if to_at is not None:
            stmt = stmt.where(self._t.c.created_at < to_at)
        with self._engine.connect() as conn:
            rows = conn.execute(stmt).mappings().all()
            return [dict(r) for r in rows]
