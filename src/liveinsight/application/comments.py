"""评论浏览应用服务（Application Layer）。

编排：查 session → 算 min/max → count_range → batch_boundaries → 空档/分块/超限 → 组装 response。
本层不做 HTTP、不做 SQL；仓储依赖通过 Port Protocol 注入。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Protocol, runtime_checkable

# DEBT-09 统一：SessionNotFoundError 集中在 sessions.py 定义，
# 本模块只 import 复用（之前 comments.py / imports.py / sessions.py 三处各有一个同名不同类）
from liveinsight.application.sessions import SessionNotFoundError  # noqa: F401

from liveinsight.domain.coverage import (
    BatchBoundary,
    compute_gaps,
    chunk_preview,
    evaluate_over_limit,
)
from liveinsight.domain.errors import RangeError
from liveinsight.domain.ranges import validate_range


# ============================================================
# Port Protocols（本地声明，避免循环 import）
# ============================================================

@runtime_checkable
class _SessionPort(Protocol):
    def get(self, session_id: str) -> object | None: ...


@runtime_checkable
class _CommentPort(Protocol):
    def fetch_range(
        self, session_id: str, from_at: float | None, to_at: float | None,
        limit: int = 5000, offset: int = 0,
    ) -> list[dict]: ...
    def count_range(
        self, session_id: str, from_at: float | None, to_at: float | None
    ) -> int: ...
    def min_max_time(self, session_id: str) -> tuple[float | None, float | None]: ...
    def batch_boundaries_by_range(
        self, session_id: str, from_at: float | None, to_at: float | None
    ) -> list[dict]: ...
    def get_by_id(self, session_id: str, comment_id: str) -> dict | None: ...


# ============================================================
# 错误
# ============================================================
# SessionNotFoundError 已统一从 sessions.py import（见文件顶部）

class SessionNoThemeAnalysisError(Exception):
    """BUG-2 DEV-33：QA 提交时 session 无已完成主题分析 → 路由层映射为 HTTP 400。"""


class CommentNotFoundError(Exception):
    """路由层映射为 HTTP 404。"""


# ============================================================
# 应用服务
# ============================================================

@dataclass
class _MetaRange:
    from_at: float | None
    to_at: float | None
    is_full_session: bool


@dataclass
class _ChunkPreviewOut:
    target_chunk_size: int
    estimated_chunks: int
    within_limit: bool
    over_chunk_max: bool


@dataclass
class _OverLimitOut:
    blocked: bool
    max_allowed: int
    reason: str | None
    suggestion: str | None


@dataclass
class _GapOut:
    from_at: float
    to_at: float
    gap_seconds: float
    kind: str


@dataclass
class _BatchInfoOut:
    batch_id: str
    source_type: str
    from_at: float
    to_at: float
    accepted_rows: int


@dataclass
class _CoverageOut:
    batch_count: int
    batches: list[_BatchInfoOut]
    gaps: list[_GapOut]
    gap_count: int
    gap_total_seconds: float
    no_gap_detected: bool


@dataclass
class CommentMeta:
    session_id: str
    session_exists: bool
    range: _MetaRange
    count: int
    total_session: int
    chunk_preview: _ChunkPreviewOut
    over_limit: _OverLimitOut
    coverage: _CoverageOut
    source_types: list[str]


@dataclass
class _ListItem:
    comment_id: str
    occurred_at: float
    occurred_at_iso: str
    author_name_masked: str
    content_preview: str
    batch_id: str | None
    source_type: str | None


@dataclass
class CommentList:
    page: int
    page_size: int
    total: int
    total_pages: int
    items: list[_ListItem]


@dataclass
class CommentDetail:
    comment_id: str
    session_id: str
    occurred_at: float
    occurred_at_iso: str
    author_name_masked: str
    author_id: str | None
    content: str
    message_id: str | None
    batch_id: str | None
    source_type: str | None
    pii_flags: list[str]


class CommentAppService:
    def __init__(self, session_repo: _SessionPort, comment_repo: _CommentPort) -> None:
        self._session = session_repo
        self._comment = comment_repo

    # ----------------------------------------------------------
    # Meta：范围元信息
    # ----------------------------------------------------------

    def get_meta(
        self,
        session_id: str,
        from_at: float | None,
        to_at: float | None,
    ) -> CommentMeta:
        # 1. session 存在性
        if self._session.get(session_id) is None:
            raise SessionNotFoundError(session_id)

        # 2. 范围合法性校验（from_at ≥ to_at → RangeError）
        validate_range(from_at, to_at)

        # 3. 整场 min/max
        session_min, session_max = self._comment.min_max_time(session_id)
        total_session = self._comment.count_range(session_id, None, None)

        # 4. 计算实际范围
        is_full_session = (from_at is None and to_at is None)
        if is_full_session:
            actual_from = session_min
            actual_to = session_max
        else:
            # 用户指定了部分范围，但还是用 session 的边界做 clamp
            actual_from = from_at if from_at is not None else session_min
            actual_to = to_at if to_at is not None else session_max

        # 5. 范围内计数
        count = self._comment.count_range(session_id, from_at, to_at)

        # 6. 批次边界（用于空档计算）
        batch_rows = self._comment.batch_boundaries_by_range(session_id, from_at, to_at)
        batches = [
            BatchBoundary(
                batch_id=r["batch_id"],
                source_type=r["source_type"],
                from_at=r["from_at"],
                to_at=r["to_at"],
                accepted_rows=r["accepted_rows"],
            )
            for r in batch_rows
        ]

        # 7. 空档计算（BR-026）
        gap_infos = compute_gaps(batches)
        gaps_out = [
            _GapOut(
                from_at=g.from_at, to_at=g.to_at,
                gap_seconds=g.gap_seconds, kind=g.kind,
            )
            for g in gap_infos
        ]
        gap_total = sum(g.gap_seconds for g in gap_infos)

        # 8. 分块预览 + 超限（BR-022）
        cp = chunk_preview(count)
        ol = evaluate_over_limit(count)

        # 9. 来源类型
        source_types = sorted({b.source_type for b in batches})

        return CommentMeta(
            session_id=session_id,
            session_exists=True,
            range=_MetaRange(
                from_at=actual_from,
                to_at=actual_to,
                is_full_session=is_full_session,
            ),
            count=count,
            total_session=total_session,
            chunk_preview=_ChunkPreviewOut(
                target_chunk_size=cp.target_chunk_size,
                estimated_chunks=cp.estimated_chunks,
                within_limit=cp.within_limit,
                over_chunk_max=cp.over_chunk_max,
            ),
            over_limit=_OverLimitOut(
                blocked=ol.blocked,
                max_allowed=ol.max_allowed,
                reason=ol.reason,
                suggestion=ol.suggestion,
            ),
            coverage=_CoverageOut(
                batch_count=len(batches),
                batches=[
                    _BatchInfoOut(
                        batch_id=b.batch_id,
                        source_type=b.source_type,
                        from_at=b.from_at,
                        to_at=b.to_at,
                        accepted_rows=b.accepted_rows,
                    )
                    for b in batches
                ],
                gaps=gaps_out,
                gap_count=len(gap_infos),
                gap_total_seconds=gap_total,
                no_gap_detected=(len(gap_infos) == 0),
            ),
            source_types=source_types,
        )

    # ----------------------------------------------------------
    # List：分页列表
    # ----------------------------------------------------------

    def list_comments(
        self,
        session_id: str,
        from_at: float | None,
        to_at: float | None,
        page: int,
        page_size: int,
    ) -> CommentList:
        # session 存在
        if self._session.get(session_id) is None:
            raise SessionNotFoundError(session_id)

        # 范围合法
        validate_range(from_at, to_at)

        # 分页参数校验
        if page < 1 or page_size < 1 or page_size > 500:
            raise RangeError(
                "分页参数非法：page ≥ 1 且 page_size ∈ [1, 500]",
                code="PAGINATION_INVALID",
            )

        # 总数
        total = self._comment.count_range(session_id, from_at, to_at)

        # 分页数据
        offset = (page - 1) * page_size
        rows = self._comment.fetch_range(
            session_id, from_at, to_at, limit=page_size, offset=offset,
        )

        def _iso(ts: float | None) -> str | None:
            if ts is None:
                return None
            return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        def _preview(text: str, max_len: int = 200) -> str:
            if len(text) <= max_len:
                return text
            return text[:max_len] + "…"

        items = [
            _ListItem(
                comment_id=r["comment_id"],
                occurred_at=r["occurred_at"],
                occurred_at_iso=_iso(r["occurred_at"]),
                author_name_masked=r.get("author_name_masked") or "",
                content_preview=_preview(r.get("content") or ""),
                batch_id=r.get("batch_id"),
                source_type=r.get("source_type"),
            )
            for r in rows
        ]

        import math
        total_pages = max(1, math.ceil(total / page_size)) if total > 0 else 0

        return CommentList(
            page=page,
            page_size=page_size,
            total=total,
            total_pages=total_pages,
            items=items,
        )

    # ----------------------------------------------------------
    # Detail：单条详情
    # ----------------------------------------------------------

    def get_detail(self, session_id: str, comment_id: str) -> CommentDetail:
        # session 存在
        if self._session.get(session_id) is None:
            raise SessionNotFoundError(session_id)

        row = self._comment.get_by_id(session_id, comment_id)
        if row is None:
            raise CommentNotFoundError(comment_id)

        def _iso(ts: float | None) -> str | None:
            if ts is None:
                return None
            return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        return CommentDetail(
            comment_id=row["comment_id"],
            session_id=row["session_id"],
            occurred_at=row["occurred_at"],
            occurred_at_iso=_iso(row["occurred_at"]),
            author_name_masked=row.get("author_name_masked") or "",
            author_id=row.get("author_id"),
            content=row.get("content") or "",
            message_id=row.get("message_id"),
            batch_id=row.get("batch_id"),
            source_type=row.get("source_type"),
            pii_flags=(row.get("pii_flags") or "").split(",") if row.get("pii_flags") else [],
        )
