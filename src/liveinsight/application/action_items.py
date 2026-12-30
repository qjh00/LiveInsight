"""DEV-ACT-01：行动项应用服务（Application Layer）。

只做"校验 → 调用仓储 → 返回"的编排，不做 SQL、不做 HTTP。
"""
from __future__ import annotations

import uuid
from typing import Protocol, runtime_checkable

from liveinsight.domain.action_item_rules import (
    ActionItemValidationError,
    validate_note,
    validate_owner,
    validate_status,
    validate_title,
)
from liveinsight.domain.models import ActionItem


# --- 业务异常 ---

class SessionNotFoundError(Exception):
    pass


class ActionItemNotFoundError(Exception):
    pass


# --- 仓储 Protocol ---

@runtime_checkable
class _ActionItemPort(Protocol):
    def create(self, item: ActionItem) -> str: ...
    def get(self, item_id: str) -> ActionItem | None: ...
    def update(self, item_id: str, patch: dict) -> ActionItem: ...
    def delete(self, item_id: str) -> int: ...
    def list_by_session(self, session_id: str) -> list[ActionItem]: ...


@runtime_checkable
class _SessionExistsPort(Protocol):
    """用于校验 Session 是否存在（避免创建孤儿行动项）。"""
    def get(self, session_id: str) -> object | None: ...


# --- 应用服务 ---

class ActionItemAppService:
    def __init__(
        self,
        repo: _ActionItemPort,
        session_checker: _SessionExistsPort,
    ) -> None:
        self._repo = repo
        self._session_checker = session_checker

    # ---- 写 ----

    def create(
        self,
        session_id: str,
        title: str,
        *,
        note: str | None = None,
        owner: str | None = None,
        status: str = "pending",
    ) -> ActionItem:
        # 1. Session 存在性
        if self._session_checker.get(session_id) is None:
            raise SessionNotFoundError(session_id)

        # 2. 领域层校验（抛 ActionItemValidationError）
        clean_title = validate_title(title)
        clean_note = validate_note(note)
        clean_owner = validate_owner(owner)
        clean_status = validate_status(status)

        # 3. 构造对象 + 仓储写入
        item = ActionItem(
            item_id=f"act_{uuid.uuid4().hex[:12]}",
            session_id=session_id,
            title=clean_title,
            status=clean_status,
            note=clean_note,
            owner=clean_owner,
        )
        self._repo.create(item)
        return self._repo.get(item.item_id)  # type: ignore[return-value]

    def update(
        self,
        item_id: str,
        *,
        title: str | None = None,
        note: str | object = ...,   # Ellipsis 表示"不改"；None 表示"清空"
        owner: str | object = ...,
        status: str | None = None,
    ) -> ActionItem:
        existing = self._repo.get(item_id)
        if existing is None:
            raise ActionItemNotFoundError(item_id)

        patch: dict = {}

        if title is not None:
            patch["title"] = validate_title(title)

        if note is not ...:
            patch["note"] = validate_note(note if isinstance(note, str) else None)

        if owner is not ...:
            patch["owner"] = validate_owner(owner if isinstance(owner, str) else None)

        if status is not None:
            patch["status"] = validate_status(status)

        if not patch:
            return existing

        return self._repo.update(item_id, patch)

    def delete(self, item_id: str) -> ActionItem:
        existing = self._repo.get(item_id)
        if existing is None:
            raise ActionItemNotFoundError(item_id)
        self._repo.delete(item_id)
        return existing

    # ---- 读 ----

    def list_by_session(self, session_id: str) -> list[ActionItem]:
        if self._session_checker.get(session_id) is None:
            raise SessionNotFoundError(session_id)
        return self._repo.list_by_session(session_id)
