"""DEV-17 运行记录 REST 端点。

列表/详情/诊断信息/重试/HTML 页面。
"""
from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from liveinsight.application.analysis import safe_execute


router = APIRouter(prefix="/api/v1/runs", tags=["runs"])


class RunListView(BaseModel):
    run_id: str
    session_id: str
    run_type: str
    status: str
    started_at: float
    finished_at: float | None = None
    duration_ms: int | None = None
    chunk_count: int | None = None
    analyzed_count: int | None = None
    total_in_range: int | None = None
    prompt_id: str | None = None
    prompt_version: str | None = None
    model_id: str | None = None
    error_kind: str | None = None
    error_stage: str | None = None
    snapshot_id: str | None = None
    truncated: int = 0
    sampling_policy: str | None = None


class RunListResponse(BaseModel):
    items: list[RunListView]
    total: int
    limit: int
    offset: int
    run_type: str | None = None
    status: str | None = None
    session_id: str | None = None


class RunDetailResponse(BaseModel):
    run: RunListView
    chunks: list[dict]
    snapshot: dict | None = None
    reports: list[dict]


class RetryResponse(BaseModel):
    new_run_id: str
    old_run_id: str


def get_run_record_service(request: Request):
    svc = getattr(request.app.state, "run_record_service", None)
    if svc is None:
        raise HTTPException(status_code=503, detail="run_record_service 未初始化")
    return svc


# ================================================================
# 1. 列表
# ================================================================

@router.get("", response_model=RunListResponse)
def list_runs(
    session_id: str | None = Query(None, description="场次 ID，不填则返回全量"),
    run_type: str | None = Query(None, description="theme / qa 等"),
    status: str | None = Query(None, description="queued / running / succeeded / failed ..."),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    svc=Depends(get_run_record_service),
):
    return svc.list_runs(
        session_id=session_id, run_type=run_type, status=status,
        limit=limit, offset=offset,
    )


# ================================================================
# 2. 详情（聚合 5 表）
# ================================================================

@router.get("/{run_id}", response_model=RunDetailResponse)
def get_run_detail(run_id: str, svc=Depends(get_run_record_service)):
    detail = svc.get_run_detail(run_id)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"run 不存在：{run_id}")
    return detail


# ================================================================
# 3. 脱敏诊断信息（可复制 JSON）
# ================================================================

@router.get("/{run_id}/diagnostic")
def get_diagnostic(run_id: str, svc=Depends(get_run_record_service)):
    try:
        return svc.build_diagnostic_info(run_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


# ================================================================
# 4. 重试 = 新 run_id
# ================================================================

@router.post("/{run_id}/retry", response_model=RetryResponse)
def retry_run(
    run_id: str,
    background_tasks: BackgroundTasks,
    request: Request,
    svc=Depends(get_run_record_service),
):
    try:
        result = svc.retry_analysis(run_id)
        # 优先从应用装配取执行服务；测试/独立最小应用可回退到 RunRecordService 的依赖。
        analysis_app = getattr(request.app.state, "analysis_service", None)
        if analysis_app is None:
            analysis_app = getattr(svc, "_analysis_app", None)
        if analysis_app is not None:
            background_tasks.add_task(safe_execute, analysis_app, result["new_run_id"])
        return result
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except NotImplementedError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e))


# ================================================================
# 5. HTML 详情页（Jinja2 渲染）
# ================================================================

@router.get("/{run_id}/page")
def run_detail_page(run_id: str, request: Request, svc=Depends(get_run_record_service)):
    detail = svc.get_run_detail(run_id)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"run 不存在：{run_id}")

    templates = request.app.state.templates
    return templates.TemplateResponse(
        request,
        "runs/detail.html",
        {"request": request, "detail": detail},
    )
