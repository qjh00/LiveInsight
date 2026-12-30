"""DEV-18 数据删除 REST 端点。

preview_delete → 返回将删计数（不真删）
execute_delete → 真删（需 confirm=true）
list_audits    → 审计记录列表
get_audit      → 审计详情
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from typing import Literal


router = APIRouter(prefix="/api/v1/data", tags=["data"])


def get_data_service(request: Request):
    svc = getattr(request.app.state, "data_management_service", None)
    if svc is None:
        raise HTTPException(status_code=503, detail="data_management_service 未初始化")
    return svc


# ================================================================
# 1. 预执行（preview → 返回将删哪些表的多少行 + 报告文件路径）
# ================================================================

@router.post("/preview")
def preview_delete(
    scope: Literal["session", "all"] = Query(..., description="删除范围：session=单场，all=所有场"),
    session_id: str | None = Query(None, description="scope=session 时必填"),
    svc=Depends(get_data_service),
):
    try:
        return svc.preview_delete(scope=scope, session_id=session_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


# ================================================================
# 2. 真删（两阶段：先 DB 后文件，必须 confirm=true）
# ================================================================

@router.post("/delete")
def execute_delete(
    scope: Literal["session", "all"] = Query(...),
    confirm: bool = Query(False, description="必须显式传 confirm=true 才真删"),
    session_id: str | None = Query(None),
    svc=Depends(get_data_service),
):
    try:
        return svc.execute_delete(scope=scope, session_id=session_id, confirm=confirm)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


# ================================================================
# 3. 审计列表
# ================================================================

@router.get("/audits")
def list_audits(limit: int = Query(20, ge=1, le=200), svc=Depends(get_data_service)):
    return svc.list_audits(limit=limit)


# ================================================================
# 4. 审计详情
# ================================================================

@router.get("/audits/{delete_id}")
def get_audit(delete_id: str, svc=Depends(get_data_service)):
    audit = svc.get_audit(delete_id)
    if audit is None:
        raise HTTPException(status_code=404, detail=f"审计记录不存在：{delete_id}")
    return audit
