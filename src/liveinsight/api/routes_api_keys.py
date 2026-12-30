"""API Key 管理 REST API（DEV-35 ENT-T1）。

端点（全部在 /api/internal/api-keys 下，受启动令牌保护）：
  POST   /api/internal/api-keys          创建新 API Key（返回一次性明文）
  GET    /api/internal/api-keys          列出所有 Key（隐藏 hash/salt）
  DELETE /api/internal/api-keys/{kid}    禁用 Key

对外业务 API（/api/v1/*）由 APIKeyMiddleware 统一鉴权，
不在本文件里重复实现。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from liveinsight.api.deps import require_boot_token
from liveinsight.errors import AppError

router = APIRouter(
    prefix="/api/internal/api-keys",
    tags=["api-keys"],
    dependencies=[Depends(require_boot_token)],  # 全部端点必须带启动令牌
)


# ---------- 请求模型 ----------


class ApiKeyCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=60, description="便于识别的备注名")
    expires_at: float | None = Field(default=None, description="epoch 秒；不传=永不过期")


# ---------- 响应模型 ----------


class ApiKeyResponse(BaseModel):
    key_id: str
    name: str
    api_key: str | None = None  # 仅 create 时返回明文
    key_prefix: str
    is_active: int
    expires_at: float | None = None
    created_at: float
    last_used_at: float | None = None


# ---------- 路由 ----------


@router.post("", response_model=ApiKeyResponse)
def create_api_key(req: ApiKeyCreateRequest, request=None):
    """创建新 API Key。

    成功后只返回一次明文 api_key，请立即保存——此后再也拿不到明文。
    """
    svc = _get_svc(request)
    try:
        result = svc.create_api_key(req.name, expires_at=req.expires_at)
    except ValueError as e:
        raise AppError(
            "API_KEY_LIMIT",
            str(e),
            status_code=400,
            next_action="请先禁用或删除旧 API Key 再创建新 Key",
        ) from e

    # 取完整元数据（verify 会 touch last_used_at？不，这里是新建，不存在）
    full = svc.list_api_keys()
    for row in full:
        if row["key_id"] == result["key_id"]:
            result.update(row)
            break
    return result


@router.get("", response_model=list[ApiKeyResponse])
def list_api_keys(request=None):
    """列出所有 API Key（安全字段已擦除）。"""
    svc = _get_svc(request)
    return svc.list_api_keys()


@router.delete("/{key_id}")
def disable_api_key(key_id: str, request=None):
    """禁用 API Key（不存在则静默成功）。"""
    svc = _get_svc(request)
    svc.disable_api_key(key_id)
    return {"key_id": key_id, "is_active": 0}


# ---------- 服务注入（延迟，等 app.py 装配完） ----------


_api_key_service = None


def set_api_key_service(svc) -> None:
    global _api_key_service
    _api_key_service = svc


def get_api_key_service():
    """APIKeyMiddleware 用的全局 getter（延迟获取）。"""
    return _api_key_service


def _get_svc(request):
    """路由层从 request.app.state 取服务（备选方案）。"""
    if _api_key_service is not None:
        return _api_key_service
    # fallback：从 app.state 取
    if request is not None and hasattr(request, "app"):
        app = request.app
        svc = getattr(app.state, "api_key_service", None)
        if svc is not None:
            return svc
    raise RuntimeError("ApiKeyAppService 未装配——请在 app.py create_app 里调用 set_api_key_service")
