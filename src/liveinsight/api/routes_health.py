"""健康检查路由：返回应用、数据库、模型配置三部分可读状态，不泄露密钥。"""
from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel

from liveinsight import __version__

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    status: str
    app: dict
    model: dict
    database: dict
    checks: list


@router.get("/health", response_model=HealthResponse)
def health(request: Request) -> dict:
    settings = request.app.state.settings
    checks = request.app.state.startup_checks

    model_configured = settings.model_is_configured()
    db_ok = any(c.name == "database" and c.ok for c in checks)
    # 缺模型配置可启动，但整体标记为 degraded（降级），明确提示模型未配置
    overall = "ok" if model_configured else "degraded"

    return {
        "status": overall,
        "app": {"version": __version__, "env": settings.env},
        "model": {
            "configured": model_configured,
            "provider": settings.model_provider,
            "model": settings.model_name,
        },
        "database": {"status": "ok" if db_ok else "unavailable"},
        "checks": [
            {"name": c.name, "ok": c.ok, "detail": c.detail} for c in checks
        ],
    }
