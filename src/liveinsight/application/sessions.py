"""场次应用服务（Application Layer，架构 AM-02）。

只做"校验 → 调用仓储 → 返回"的编排，不做 SQL、不做 HTTP、不做语义判断。
依赖 ports.SessionRepository（DEV-02 已实现 SqlSessionRepository），不直接引用适配器类。
"""
from __future__ import annotations

import secrets
import time
import uuid
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from liveinsight.domain.models import Session
from liveinsight.domain.session_rules import (
    SessionValidationError,
    normalize_alias,
    validate_alias,
    validate_create_input,
    validate_update_input,
)


class SessionNotFoundError(Exception):
    """仓储层返回 None 或 update 抛 KeyError 时抛出；路由层映射为 HTTP 404。"""


class SessionHasChildrenError(Exception):
    """删除时发现场次仍有子记录（评论/批次/运行），当前不级联删；路由层映射为 HTTP 409。"""

    def __init__(self, counts: dict):
        self.counts = counts  # {"comments": n, "runs": n, ...}
        super().__init__(f"场次仍有子记录: {counts}")


class SessionAliasTakenError(Exception):
    """别名已被其他场次占用（REQ-30-01）；路由层映射为 HTTP 409 SESSION_ALIAS_TAKEN。"""

    def __init__(self, alias: str):
        self.alias = alias
        super().__init__(f"别名已被占用: {alias}")


# 为了避免循环 import（ports/__init__.py 引 SessionRepository，ports/repositories.py 再定义），
# 这里本地声明一个精简 Protocol；和 ports.SessionRepository 保持兼容即可。
@runtime_checkable
class _SessionPort(Protocol):
    def create(self, session: Session) -> str: ...
    def get(self, session_id: str) -> Session | None: ...
    def get_by_alias(self, alias: str) -> Session | None: ...
    def get_by_share_token(self, share_token: str) -> Session | None: ...
    def list(self, limit: int = 50) -> list[Session]: ...
    def find_by_room_id(self, room_id: str, limit: int = 50) -> list[Session]: ...
    def update(self, session_id: str, patch: dict) -> Session: ...
    def start_share(self, session_id: str, share_token: str) -> None: ...
    def stop_share(self, session_id: str) -> None: ...
    def delete(self, session_id: str) -> int: ...


# DEV-SHARE-01：分享状态值对象（DTO）
@dataclass(frozen=True)
class SessionShareInfo:
    session_id: str
    visibility: str           # private / shared
    has_token: bool            # True = 当前有有效分享令牌
    owner_name: str | None


def _generate_share_token() -> str:
    """密码学安全的 24 字节 base64url 令牌（~32 字符，熵 128 bit）。"""
    return secrets.token_urlsafe(24)


class SessionAppService:
    def __init__(self, repo: _SessionPort) -> None:
        self._repo = repo

    # ---------- CRUD ----------

    def create(
        self,
        name: str,
        platform: str,
        *,
        room_id: str | None = None,
        started_at: float | None = None,
        ended_at: float | None = None,
        note: str | None = None,
        alias: str | None = None,
    ) -> Session:
        validate_create_input(
            name=name,
            platform=platform,
            room_id=room_id,
            started_at=started_at,
            ended_at=ended_at,
        )
        norm_alias = validate_alias(alias)
        self._check_alias_free(norm_alias, owner_id=None)
        now = time.time()
        session = Session(
            session_id=_new_id("ses"),
            name=(name or "").strip(),
            platform=(platform or "").strip().lower(),
            room_id=room_id.strip() if room_id else None,
            started_at=started_at,
            ended_at=ended_at,
            note=note,
            created_at=now,
            updated_at=now,
            alias=norm_alias,
        )
        try:
            self._repo.create(session)
        except Exception as exc:  # noqa: BLE001 - 仓储层并发撞唯一约束时转业务错误
            taken = self._alias_taken(norm_alias, exc)
            if taken is not None:
                raise taken from exc
            raise
        return session

    def get(self, session_id: str) -> Session | None:
        """不存在返回 None——让路由层决定是 404 还是别的。"""
        return self._repo.get(session_id)

    def list(self, limit: int = 50, room_id: str | None = None) -> list[Session]:
        if room_id:
            return self._repo.find_by_room_id(room_id, limit=limit)
        return self._repo.list(limit=limit)

    def update(self, session_id: str, patch: dict) -> Session:
        validate_update_input(patch)
        # 只允许白名单字段（领域层不碰 SQL，但仓储层自己也有过滤；双保险）
        ALLOWED = {"name", "note", "room_id", "platform", "started_at", "ended_at"}
        # DEV-43 R-43-06（D-43-4）：PATCH room_id="" 视为显式清空 → 写入 NULL；
        # null/缺省仍被 v is not None 过滤，保持“不修改”。
        clear_room = "room_id" in patch and patch.get("room_id") == ""
        sanitized = {k: v for k, v in patch.items() if k in ALLOWED and v is not None}
        if clear_room:
            sanitized["room_id"] = None
        norm_alias = _UNSET
        if "alias" in patch:
            norm_alias = validate_alias(patch["alias"])
            self._check_alias_free(norm_alias, owner_id=session_id)
            sanitized["alias"] = norm_alias  # None = 清空别名
        try:
            return self._repo.update(session_id, sanitized)
        except KeyError:
            raise SessionNotFoundError(session_id) from None
        except Exception as exc:  # noqa: BLE001 - 仓储层并发撞唯一约束时转业务错误
            if norm_alias is not _UNSET:
                taken = self._alias_taken(norm_alias, exc)
                if taken is not None:
                    raise taken from exc
            raise

    def delete(self, session_id: str) -> int:
        """删除场次。若仍有子记录则抛 SessionHasChildrenError（当前不级联删，留 DEV-18）。"""
        existing = self._repo.get(session_id)
        if existing is None:
            raise SessionNotFoundError(session_id)
        # 仓储层 delete 在有外键子记录时会抛 IntegrityError；我们 try 捕获并转为业务错误
        try:
            return self._repo.delete(session_id)
        except Exception as exc:  # noqa: BLE001 - 仓储层可能抛 IntegrityError / 也可能静默返回 0
            # 简化处理：统一归为"有子记录"；具体 count 等 DEV-18 级联删除时再查
            if "FOREIGN KEY" in str(exc) or "IntegrityError" in exc.__class__.__name__:
                raise SessionHasChildrenError({"comments": "unknown"}) from exc
            raise


    # ---------- 分享（DEV-SHARE-01 最小化分享）----------

    def start_share(self, session_id: str) -> str:
        """生成/刷新分享令牌；返回新 token。对不存在的 Session 抛 SessionNotFoundError。

        同一场次同一时间只一个有效 token——刷新直接覆盖旧 token（旧 token 立即失效）。
        令牌由 secrets.token_urlsafe(24) 生成（128 bit 熵，暴力枚举不现实）。
        """
        existing = self._repo.get(session_id)
        if existing is None:
            raise SessionNotFoundError(session_id)
        # 最多重试 3 次（极端概率），撞唯一索引说明随机源不够好，直接抛
        for _ in range(3):
            token = _generate_share_token()
            try:
                self._repo.start_share(session_id, token)
                return token
            except Exception as exc:  # noqa: BLE001 - 撞唯一索引
                if "UNIQUE" not in str(exc) and "IntegrityError" not in exc.__class__.__name__:
                    raise
        raise RuntimeError("生成分享令牌失败：多次撞唯一索引")

    def stop_share(self, session_id: str) -> None:
        """关闭分享：清空 share_token + visibility=private。"""
        existing = self._repo.get(session_id)
        if existing is None:
            raise SessionNotFoundError(session_id)
        self._repo.stop_share(session_id)

    def get_share_status(self, session_id: str) -> SessionShareInfo:
        """查询当前分享状态。"""
        existing = self._repo.get(session_id)
        if existing is None:
            raise SessionNotFoundError(session_id)
        return SessionShareInfo(
            session_id=existing.session_id,
            visibility=existing.visibility or "private",
            has_token=existing.share_token is not None,
            owner_name=existing.owner_name,
        )

    def get_by_share_token(self, share_token: str) -> Session | None:
        """通过分享令牌查 Session；令牌无效/被关闭/不存在返回 None。

        统一返回 None 的好处：调用方可以做"不区分 Session 不存在 vs 未分享"的安全拦截，
        避免攻击者通过错误信息枚举 Session 存在性（BR-002 安全边界）。
        """
        if not share_token:
            return None
        s = self._repo.get_by_share_token(share_token)
        if s is None:
            return None
        # 双保险：token 命中但 visibility 必须是 shared（防旧库脏数据）
        if s.visibility != "shared":
            return None
        return s


    # ---------- 别名（REQ-30-01）----------

    def _check_alias_free(self, alias: str | None, owner_id: str | None) -> None:
        """别名唯一性预检；占用方是自己（改名回自己）不算冲突。并发场景由唯一索引兜底。"""
        if alias is None:
            return
        existing = self._repo.get_by_alias(alias)
        if existing is not None and existing.session_id != owner_id:
            raise SessionAliasTakenError(alias)

    @staticmethod
    def _alias_taken(alias: str | None, exc: Exception) -> SessionAliasTakenError | None:
        """把仓储层唯一约束冲突（含并发）翻译成业务错误；其他异常返回 None（继续抛原异常）。"""
        if alias is None:
            return None
        if "UNIQUE" in str(exc) or "IntegrityError" in exc.__class__.__name__:
            return SessionAliasTakenError(alias)
        return None


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


_UNSET = object()  # update() 中区分"未提供 alias"与"alias=None（清空）"


def resolve_session_ref(repo: _SessionPort, token: str) -> Session | None:
    """场次引用解析（REQ-30-01 §三.4 统一口径）：别名与场次编号等价。

    先按 session_id 精确查（编号优先，无歧义），未命中再按别名（归一化：strip + 小写）查；
    都未命中返回 None，由调用方决定 404 / IM 回执。
    """
    t = (token or "").strip()
    if not t:
        return None
    s = repo.get(t)
    if s is not None:
        return s
    alias = normalize_alias(t)
    if alias is None:
        return None
    return repo.get_by_alias(alias)
