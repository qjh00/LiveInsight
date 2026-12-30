"""DEV-ACT-01：行动项 API 路由。

四个端点：
  POST   /api/v1/sessions/{session_id}/action-items  创建（POST → 自动受中间件令牌保护）
  GET    /api/v1/sessions/{session_id}/action-items  列表（GET → 白名单，无需令牌）
  PATCH  /api/v1/action-items/{item_id}              编辑（PATCH → 中间件令牌保护）
  DELETE /api/v1/action-items/{item_id}              删除（DELETE → 中间件令牌保护）

Session 存在性校验 → 应用层 ActionItemAppService 负责。
"""
from __future__ import annotations

import json
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field, ValidationError

from liveinsight.adapters.db.repositories_action_items import SqlActionItemRepository
from liveinsight.application.action_items import (
    ActionItemAppService,
    ActionItemNotFoundError,
    ActionItemValidationError,
    SessionNotFoundError,
)
from liveinsight.errors import AppError
from liveinsight.adapters.security.token import tokens_equal
from fastapi import Request

router = APIRouter()


# --- Pydantic Request/Response Models ---

StatusEnum = Literal["pending", "in_progress", "done"]


class CreateActionItemRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=200, description="标题")
    note: Optional[str] = Field(None, max_length=500, description="备注")
    owner: Optional[str] = Field(None, max_length=50, description="负责人")
    status: StatusEnum = Field(default="pending", description="状态")


class UpdateActionItemRequest(BaseModel):
    title: Optional[str] = Field(None, min_length=1, max_length=200)
    note: Optional[str] = Field(None, max_length=500)
    owner: Optional[str] = Field(None, max_length=50)
    status: Optional[StatusEnum] = None


class ActionItemResponse(BaseModel):
    item_id: str
    session_id: str
    title: str
    status: str
    note: Optional[str] = None
    owner: Optional[str] = None
    created_at: float
    updated_at: float


# --- Service Dependency ---

def _get_service(request: Request) -> ActionItemAppService:
    from liveinsight.adapters.db.repositories import SqlSessionRepository
    engine = request.app.state.engine
    return ActionItemAppService(
        repo=SqlActionItemRepository(engine),
        session_checker=SqlSessionRepository(engine),
    )


async def _parse_body(request: Request, model):
    """同时接受 JSON 和 HTMX 表单，并沿用 FastAPI 的 422 错误结构。"""
    content_type = request.headers.get("content-type", "")
    if "application/json" in content_type:
        try:
            raw = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise RequestValidationError([{
                "type": "json_invalid",
                "loc": ("body", 0),
                "msg": "JSON decode error",
                "input": {},
                "ctx": {"error": str(exc)},
            }]) from exc
    else:
        form = await request.form()
        raw = dict(form) if form else {}
    try:
        return model.model_validate(raw)
    except ValidationError as exc:
        raise RequestValidationError(exc.errors()) from exc


def _wants_html_panel(request: Request) -> bool:
    return request.headers.get("HX-Request", "").lower() == "true"


def _panel_response(request: Request, session_id: str):
    # 延迟导入避免 API 路由与页面路由在模块加载时循环依赖。
    from liveinsight.api.routes_pages import render_action_items_panel
    return render_action_items_panel(request, session_id)


# --- 端点 ---

@router.post(
    "/api/v1/sessions/{session_id}/action-items",
    response_model=ActionItemResponse,
    status_code=201,
)
async def create_action_item(
    session_id: str,
    request: Request,
    service: ActionItemAppService = Depends(_get_service),
):
    """创建行动项；普通请求返回 JSON，HTMX 请求返回更新后的面板。"""
    body = await _parse_body(request, CreateActionItemRequest)
    try:
        item = service.create(
            session_id=session_id,
            title=body.title,
            note=body.note,
            owner=body.owner,
            status=body.status,
        )
    except SessionNotFoundError:
        raise AppError("SESSION_NOT_FOUND", "场次不存在", status_code=404)
    except ActionItemValidationError as exc:
        raise AppError(exc.code, str(exc), status_code=400)
    if _wants_html_panel(request):
        panel = _panel_response(request, session_id)
        panel.status_code = 201
        return panel
    return _to_response(item)


@router.get(
    "/api/v1/sessions/{session_id}/action-items",
    response_model=List[ActionItemResponse],
)
def list_action_items(
    session_id: str,
    service: ActionItemAppService = Depends(_get_service),
):
    """列表（读端点，GET 白名单，无需令牌）。"""
    try:
        items = service.list_by_session(session_id)
    except SessionNotFoundError:
        raise AppError("SESSION_NOT_FOUND", "场次不存在", status_code=404)
    return [_to_response(i) for i in items]


@router.patch(
    "/api/v1/action-items/{item_id}",
    response_model=ActionItemResponse,
)
async def update_action_item(
    item_id: str,
    request: Request,
    service: ActionItemAppService = Depends(_get_service),
):
    """编辑行动项（写端点，需启动令牌）。

    同时接受 JSON body 和 form data（HTMX hx-vals 默认发 form data）。
    """
    # 同时接受 JSON 和 HTMX hx-vals form data
    body = await _parse_body(request, UpdateActionItemRequest)
    patch_data = body.model_dump(exclude_unset=True)

    # 区分"显式清空 note/owner"和"不改 note/owner"
    update_kwargs: dict = {}
    if "title" in patch_data:
        update_kwargs["title"] = patch_data["title"]
    if "status" in patch_data:
        update_kwargs["status"] = patch_data["status"]
    if "note" in patch_data:
        update_kwargs["note"] = patch_data["note"] if patch_data["note"] else None
    if "owner" in patch_data:
        update_kwargs["owner"] = patch_data["owner"] if patch_data["owner"] else None

    try:
        item = service.update(item_id, **update_kwargs)
    except ActionItemNotFoundError:
        raise AppError("ACTION_ITEM_NOT_FOUND", "行动项不存在", status_code=404)
    except ActionItemValidationError as exc:
        raise AppError(exc.code, str(exc), status_code=400)
    if _wants_html_panel(request):
        return _panel_response(request, item.session_id)
    return _to_response(item)


@router.delete(
    "/api/v1/action-items/{item_id}",
    response_model=dict,
)
def delete_action_item(
    item_id: str,
    request: Request,
    service: ActionItemAppService = Depends(_get_service),
):
    """删除行动项；HTMX 请求返回该场次更新后的面板。"""
    try:
        deleted = service.delete(item_id)
    except ActionItemNotFoundError:
        raise AppError("ACTION_ITEM_NOT_FOUND", "行动项不存在", status_code=404)
    if _wants_html_panel(request):
        return _panel_response(request, deleted.session_id)
    return {"ok": True, "item_id": item_id}


# --- 辅助 ---

def _to_response(item) -> ActionItemResponse:
    return ActionItemResponse(
        item_id=item.item_id,
        session_id=item.session_id,
        title=item.title,
        status=item.status,
        note=item.note,
        owner=item.owner,
        created_at=item.created_at,
        updated_at=item.updated_at,
    )
