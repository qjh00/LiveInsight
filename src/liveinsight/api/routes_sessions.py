"""场次管理 REST API（DEV-04）。

端点：
  POST   /api/v1/sessions          创建场次（写操作，需要令牌）
  GET    /api/v1/sessions           列出场次（读，无令牌）
  GET    /api/v1/sessions/{id}      查看单个场次（读，无令牌）
  PATCH  /api/v1/sessions/{id}      编辑场次（写，需要令牌）
  DELETE /api/v1/sessions/{id}      删除场次（破坏性写，需要令牌）

所有错误响应遵循 DEV-01 统一错误结构（code/message/stage/run_id/next_action）。
跨场/不存在统一返回 404，不返回 403——防止通过错误信息枚举场次存在性（SEC-004）。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from liveinsight.application.sessions import (
    SessionAliasTakenError,
    SessionAppService,
    SessionHasChildrenError,
    SessionNotFoundError,
    SessionShareInfo,
)
from liveinsight.api.deps import require_boot_token
from liveinsight.domain.collection_target import (
    CollectionTargetError,
    normalize_room_if_address_like,
)
from liveinsight.domain.session_rules import SessionValidationError
from liveinsight.errors import AppError

router = APIRouter(prefix="/api/v1/sessions", tags=["sessions"])


# ---------------- 请求模型 ----------------

class SessionCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    platform: str = Field(default="douyin")
    room_id: str | None = None
    started_at: float | None = None
    ended_at: float | None = None
    note: str | None = None
    alias: str | None = Field(default=None, description="好记别名（可空；IM 命令可用别名引用场次）")


class SessionUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    platform: str | None = None
    room_id: str | None = None
    started_at: float | None = None
    ended_at: float | None = None
    note: str | None = None
    alias: str | None = Field(default=None, description="改名传新别名；传 null 清空别名")


# ---------------- 响应模型 ----------------

class SessionResponse(BaseModel):
    session_id: str
    name: str
    platform: str
    room_id: str | None = None
    started_at: float | None = None
    ended_at: float | None = None
    note: str | None = None
    alias: str | None = None
    created_at: float
    updated_at: float


def _to_response(s) -> SessionResponse:
    return SessionResponse(
        session_id=s.session_id, name=s.name, platform=s.platform,
        room_id=s.room_id, started_at=s.started_at, ended_at=s.ended_at,
        note=s.note, alias=s.alias, created_at=s.created_at, updated_at=s.updated_at,
    )


# ---------------- 依赖注入 ----------------

def _get_service(request: Request) -> SessionAppService:
    """从 app.state.engine 构造 SessionAppService。

    延迟导入避免循环；适配层 SqlSessionRepository 由 DEV-02 实现。
    """
    from liveinsight.adapters.db.repositories import SqlSessionRepository

    engine = request.app.state.engine
    return SessionAppService(SqlSessionRepository(engine))


# ---------------- 端点 ----------------

@router.post("", response_model=SessionResponse, status_code=201)
def create_session(body: SessionCreate, service: SessionAppService = Depends(_get_service)):
    try:
        s = service.create(
            name=body.name, platform=body.platform,
            room_id=body.room_id, started_at=body.started_at,
            ended_at=body.ended_at, note=body.note, alias=body.alias,
        )
    except SessionValidationError as e:
        raise AppError(
            e.error_code, e.detail,
            stage="validation",
            next_action="请修改输入后重试",
            status_code=400,
        )
    except SessionAliasTakenError as e:
        raise AppError(
            "SESSION_ALIAS_TAKEN", f"别名已被占用：{e.alias}",
            stage="validation",
            next_action="请换一个别名",
            status_code=409,
        )
    return _to_response(s)


@router.get("", response_model=list[SessionResponse])
def list_sessions(
    limit: int = Query(default=50, ge=1, le=500),
    room_id: str | None = Query(default=None, description="按房间过滤（DEV-32 对比页选场用）"),
    service: SessionAppService = Depends(_get_service),
):
    return [_to_response(s) for s in service.list(limit=limit, room_id=room_id)]


@router.get("/{session_id}", response_model=SessionResponse)
def get_session(session_id: str, service: SessionAppService = Depends(_get_service)):
    s = service.get(session_id)
    if s is None:
        raise AppError(
            "SESSION_NOT_FOUND",
            "场次不存在",
            stage="query",
            next_action="请检查 session_id 或先创建场次",
            status_code=404,
        )
    return _to_response(s)


@router.patch("/{session_id}", response_model=SessionResponse)
def update_session(
    session_id: str,
    body: SessionUpdate,
    service: SessionAppService = Depends(_get_service),
):
    # 只把 body 里显式 set 的字段传下去
    patch = body.model_dump(exclude_unset=True)
    # 空 patch 直接返回原 session（避免空更新触发 REPLACE 语义困惑）
    if not patch:
        existing = service.get(session_id)
        if existing is None:
            raise AppError("SESSION_NOT_FOUND", "场次不存在", status_code=404, stage="query", next_action="请检查 session_id")
        return _to_response(existing)
    # DEV-42 D-42-1：仅“地址形态”的 room_id 按场次平台校验/规范化；普通房间标签原样
    # 非空但只有空白字符（如 "   "）同样拒绝（A-42-17）；空串 "" 跳过此处校验，
    # 交由应用服务按 DEV-43 D-43-4 视为显式清空并写入 NULL（响应 room_id=null）。
    if "room_id" in patch and isinstance(patch["room_id"], str) and patch["room_id"] != "":
        existing = service.get(session_id)
        if existing is not None:
            try:
                patch["room_id"] = normalize_room_if_address_like(existing.platform, patch["room_id"])
            except CollectionTargetError as e:
                raise AppError(
                    e.code,
                    e.message,
                    stage="validation",
                    next_action="请填写官方直播域名地址或纯数字房间号",
                    status_code=400,
                )
    try:
        updated = service.update(session_id, patch)
    except SessionValidationError as e:
        raise AppError(e.error_code, e.detail, stage="validation", next_action="请修改输入后重试", status_code=400)
    except SessionAliasTakenError as e:
        raise AppError(
            "SESSION_ALIAS_TAKEN", f"别名已被占用：{e.alias}",
            stage="validation", next_action="请换一个别名", status_code=409,
        )
    except SessionNotFoundError:
        raise AppError("SESSION_NOT_FOUND", "场次不存在", stage="query", next_action="请检查 session_id", status_code=404)
    return _to_response(updated)


@router.delete("/{session_id}", response_model=dict)
def delete_session(session_id: str, service: SessionAppService = Depends(_get_service)):
    try:
        deleted = service.delete(session_id)
    except SessionNotFoundError:
        raise AppError("SESSION_NOT_FOUND", "场次不存在", stage="query", next_action="请检查 session_id", status_code=404)
    except SessionHasChildrenError as e:
        raise AppError(
            "SESSION_HAS_CHILDREN",
            "场次仍有评论/导入批次/运行等子记录，当前不支持级联删除",
            stage="delete",
            next_action="请先清理子数据或等待 DEV-18 级联删除功能",
            status_code=409,
        )
    return {"ok": True, "deleted": deleted, "session_id": session_id}


# ---------------- DEV-SHARE-01 分享端点 ----------------

class ShareStartResponse(BaseModel):
    session_id: str
    share_token: str
    visibility: str
    # 完整分享 URL（方便前端直接复制粘贴；host:port 由请求上下文构造）
    share_url: str


class ShareStatusResponse(BaseModel):
    session_id: str
    visibility: str
    has_token: bool
    owner_name: str | None = None


@router.post("/{session_id}/share/start", response_model=ShareStartResponse)
def start_share(
    session_id: str,
    request: Request,
    _auth: None = Depends(require_boot_token),  # DEV-SHARE-01 后端鉴权：双保险（中间件已拦截 POST）
    service: SessionAppService = Depends(_get_service),
):
    """DEV-SHARE-01：生成/刷新分享令牌（写端点，必须有启动令牌）。"""
    try:
        token = service.start_share(session_id)
    except SessionNotFoundError:
        raise AppError("SESSION_NOT_FOUND", "场次不存在", stage="query", next_action="请检查 session_id", status_code=404)
    # 构造完整分享 URL
    host = request.base_url.hostname or "127.0.0.1"
    port = request.base_url.port or 8765
    scheme = request.base_url.scheme or "http"
    share_url = f"{scheme}://{host}:{port}/s/share/{token}"
    return ShareStartResponse(
        session_id=session_id,
        share_token=token,
        visibility="shared",
        share_url=share_url,
    )


@router.post("/{session_id}/share/stop", response_model=dict)
def stop_share(
    session_id: str,
    _auth: None = Depends(require_boot_token),  # DEV-SHARE-01 后端鉴权：双保险
    service: SessionAppService = Depends(_get_service),
):
    """DEV-SHARE-01：关闭分享（必须有启动令牌）。"""
    try:
        service.stop_share(session_id)
    except SessionNotFoundError:
        raise AppError("SESSION_NOT_FOUND", "场次不存在", stage="query", next_action="请检查 session_id", status_code=404)
    return {"ok": True, "session_id": session_id, "visibility": "private"}


@router.get("/{session_id}/share/status", response_model=ShareStatusResponse)
def get_share_status(
    session_id: str,
    _auth: None = Depends(require_boot_token),  # DEV-SHARE-01 后端鉴权：分享状态不应无条件暴露
    service: SessionAppService = Depends(_get_service),
):
    """DEV-SHARE-01：查询分享状态（必须有启动令牌——防止枚举 Session 是否在分享）。"""
    try:
        info = service.get_share_status(session_id)
    except SessionNotFoundError:
        raise AppError("SESSION_NOT_FOUND", "场次不存在", stage="query", next_action="请检查 session_id", status_code=404)
    return ShareStatusResponse(
        session_id=info.session_id,
        visibility=info.visibility,
        has_token=info.has_token,
        owner_name=info.owner_name,
    )
