"""评论浏览 REST API（DEV-07）。

端点（全部 GET 读操作，DEV-03 中间件自动放行，不需要令牌）：
  GET  /api/v1/sessions/{session_id}/comments/meta    范围元信息（count、min/max、空档、分块预览、超限）
  GET  /api/v1/sessions/{session_id}/comments        分页列表
  GET  /api/v1/sessions/{session_id}/comments/{cid}  单条详情

刻意不做：前端 Jinja2/HTMX 页面（整个项目无模板引擎）、采样策略（本任务只做超 5000 阻断）。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse

from liveinsight.domain.errors import RangeError

router = APIRouter(tags=["comments"])


# ============================================================
# 依赖注入
# ============================================================

def _get_service(request: Request) -> "CommentAppService":
    from liveinsight.application.comments import CommentAppService
    from liveinsight.adapters.db.repositories import (
        SqlCommentRepository,
        SqlSessionRepository,
    )

    engine = request.app.state.engine
    return CommentAppService(
        session_repo=SqlSessionRepository(engine),
        comment_repo=SqlCommentRepository(engine),
    )


# ============================================================
# 端点
# ============================================================

@router.get(
    "/api/v1/sessions/{session_id}/comments/meta",
    summary="查询范围元信息",
    description="返回范围内的评论总数、时间覆盖、空档、分块预览、超限状态。无参数时查整场。",
)
def comments_meta(
    session_id: str,
    from_at: float | None = Query(default=None, description="起始 epoch 秒；None 表示整场最早"),
    to_at: float | None = Query(default=None, description="结束 epoch 秒；None 表示整场最晚"),
    service=Depends(_get_service),
):
    from liveinsight.application.sessions import SessionNotFoundError

    try:
        return service.get_meta(session_id, from_at, to_at)
    except SessionNotFoundError:
        return JSONResponse(
            status_code=404,
            content={
                "code": "SESSION_NOT_FOUND",
                "message": f"场次 {session_id} 不存在",
                "stage": "validation",
                "next_action": "确认 session_id 或先创建场次",
            },
        )
    except RangeError as e:
        return JSONResponse(
            status_code=400,
            content={
                "code": e.code,
                "message": str(e),
                "stage": "validation",
                "next_action": "from_at 必须小于 to_at",
            },
        )


@router.get(
    "/api/v1/sessions/{session_id}/comments",
    summary="分页查询评论列表",
    description="返回范围内的评论列表（时间升序）。page_size 上限 500。",
)
def comments_list(
    session_id: str,
    from_at: float | None = Query(default=None),
    to_at: float | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=200, ge=1, le=500),
    service=Depends(_get_service),
):
    from liveinsight.application.sessions import SessionNotFoundError

    try:
        return service.list_comments(session_id, from_at, to_at, page, page_size)
    except SessionNotFoundError:
        return JSONResponse(
            status_code=404,
            content={
                "code": "SESSION_NOT_FOUND",
                "message": f"场次 {session_id} 不存在",
                "stage": "validation",
                "next_action": "确认 session_id 或先创建场次",
            },
        )
    except RangeError as e:
        return JSONResponse(
            status_code=400,
            content={
                "code": e.code,
                "message": str(e),
                "stage": "validation",
                "next_action": "检查分页参数和时间范围",
            },
        )


@router.get(
    "/api/v1/sessions/{session_id}/comments/{comment_id}",
    summary="查询单条评论详情",
    description="返回完整评论文本、脱敏昵称、时间等。session 不存在 → 404；comment 不存在 → 404。",
)
def comments_detail(
    session_id: str,
    comment_id: str,
    service=Depends(_get_service),
):
    from liveinsight.application.comments import CommentNotFoundError, SessionNotFoundError

    try:
        return service.get_detail(session_id, comment_id)
    except SessionNotFoundError:
        return JSONResponse(
            status_code=404,
            content={
                "code": "SESSION_NOT_FOUND",
                "message": f"场次 {session_id} 不存在",
                "stage": "validation",
                "next_action": "确认 session_id 或先创建场次",
            },
        )
    except CommentNotFoundError:
        return JSONResponse(
            status_code=404,
            content={
                "code": "COMMENT_NOT_FOUND",
                "message": f"评论 {comment_id} 不存在或不属于该场次",
                "stage": "validation",
                "next_action": "确认 comment_id",
            },
        )

