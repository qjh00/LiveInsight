"""API Key 应用服务（DEV-35 ENT-T1d）。

编排：调用 domain 纯函数 + repository CRUD。
不直接操作数据库，不内联哈希逻辑（调用 api_key_rules）。

验证流程（恒定时间 + 快速定位双保险）：
  1. 明文输入 → compute lookup_hash = SHA-256(plaintext)
  2. 用 lookup_hash 查表 → 拿到 (salt, salted_hash, is_active, expires_at)
  3. check is_active / expires_at
  4. verify_api_key(plaintext, salted_hash, salt) → hmac.compare_digest
"""
from __future__ import annotations

import time
import uuid

from liveinsight.domain.api_key_rules import (
    derive_prefix,
    generate_api_key,
    generate_key_id,
    hash_api_key,
    verify_api_key,
)

_MAX_ACTIVE_KEYS = 5  # BR-ENT-007


class ApiKeyAppService:
    def __init__(self, *, key_repo: Any, audit_repo: Any) -> None:
        self._repo = key_repo
        self._audit = audit_repo

    # ---------- 创建 ----------

    def create_api_key(
        self,
        name: str,
        *,
        expires_at: float | None = None,
        rate_limit_override: int | None = None,
    ) -> dict:
        """创建新 API Key，返回包含一次性明文的 dict。

        业务规则 BR-ENT-007：有效 key 不超过 5 个。
        """
        active_count = self._repo.count_active()
        if active_count >= _MAX_ACTIVE_KEYS:
            raise ValueError(
                f"有效 API Key 已达上限 {_MAX_ACTIVE_KEYS}，请先禁用或删除旧 Key"
            )

        plaintext = generate_api_key()
        lookup_hash, salt, salted_hash = hash_api_key(plaintext)
        key_id = generate_key_id()
        key_prefix = derive_prefix(plaintext)
        now = time.time()

        self._repo.create(
            key_id=key_id,
            name=name,
            key_hash=lookup_hash,
            key_salt=salt,
            key_salted_hash=salted_hash,
            key_prefix=key_prefix,
            created_at=now,
            expires_at=expires_at,
            rate_limit_override=rate_limit_override,
        )

        return {
            "key_id": key_id,
            "name": name,
            "api_key": plaintext,   # 一次性返回明文，后续再也拿不到
            "key_prefix": key_prefix,
            "expires_at": expires_at,
            "created_at": now,
        }

    # ---------- 验证 ----------

    def verify_api_key(self, plaintext: str) -> dict | None:
        """验证明文 API Key，返回 key 元数据；失败返回 None。

        成功时自动 touch last_used_at。
        """
        # 1. 快速定位：用不带 salt 的 hash 查表（唯一索引）
        lookup_hash, _, _ = hash_api_key(plaintext)
        stored = self._repo.get_by_lookup_hash(lookup_hash)
        if not stored:
            return None

        # 2. 业务状态检查
        if stored.get("is_active", 0) != 1:
            return None
        expires_at = stored.get("expires_at")
        if expires_at is not None and time.time() >= expires_at:
            return None

        # 3. 恒定时间验证（双保险，防 hash 碰撞可能性虽然极低）
        if not verify_api_key(plaintext, stored["key_salted_hash"], stored["key_salt"]):
            return None

        # 4. touch last_used_at
        self._repo.touch_last_used(stored["key_id"], time.time())

        # 5. 擦除敏感字段后返回
        safe = dict(stored)
        safe.pop("key_hash", None)
        safe.pop("key_salt", None)
        safe.pop("key_salted_hash", None)
        return safe

    # ---------- 列表 / 禁用 ----------

    def list_api_keys(self) -> list[dict]:
        """列出所有 API Key（隐藏所有 hash/salt 字段）。"""
        rows = self._repo.list_all()
        for r in rows:
            r.pop("key_hash", None)
            r.pop("key_salt", None)
            r.pop("key_salted_hash", None)
        return rows

    def disable_api_key(self, key_id: str) -> None:
        """禁用 API Key（不存在则静默忽略）。"""
        existing = self._repo.get_by_key_id(key_id)
        if not existing:
            return
        self._repo.disable(key_id)

    # ---------- 审计 ----------

    def log_audit(
        self,
        *,
        api_key_id: str,
        method: str,
        path: str,
        status_code: int,
        duration_ms: int,
        model_id: str | None = None,
        error_code: str | None = None,
    ) -> None:
        """写入一条 API 调用审计记录。"""
        self._audit.create(
            audit_id=f"au_{uuid.uuid4().hex[:12]}",
            api_key_id=api_key_id,
            method=method,
            path=path,
            status_code=status_code,
            duration_ms=duration_ms,
            model_id=model_id,
            error_code=error_code,
            created_at=time.time(),
        )
