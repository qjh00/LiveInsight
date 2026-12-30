"""分析 REST 端点（主题分析提交/查询/取消）+ P-05 页面端点。

MVP 简化：
  - execute_run 是同步阻塞调用（不真正入 asyncio 队列）
  - 进程内 worker 调度留 DEV-13 后续 / DEV-15 接进来
  - 这里只暴露 API 契约 + 页面模板 + 用 FakeModelGateway 跑测试
"""
from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from liveinsight.application.analysis import AnalysisAppService, safe_execute
from liveinsight.application.sessions import SessionNotFoundError
from liveinsight.domain.run_state import RunStatus
from liveinsight.errors import AppError


# API router（/api/v1/analyses 前缀）
router = APIRouter(prefix="/api/v1/analyses", tags=["analyses"])

# 页面 router（无前缀）
page_router = APIRouter(tags=["pages"])


# ============================================================
# Request / Response Schemas
# ============================================================

class ThemeAnalysisSubmit(BaseModel):
    session_id: str
    from_at: float | None = Field(default=None, description="时间范围起点（epoch 秒）")
    to_at: float | None = Field(default=None, description="时间范围终点（epoch 秒）")
    request_id: str | None = Field(default=None, description="客户端幂等键（可选）")


class RunView(BaseModel):
    run_id: str
    session_id: str
    run_type: str
    status: str
    started_at: float
    from_at: float | None = None
    to_at: float | None = None
    total_in_range: int | None = None
    analyzed_count: int | None = None
    chunk_count: int | None = None
    finished_at: float | None = None
    duration_ms: int | None = None
    error_kind: str | None = None
    error_stage: str | None = None
    error_detail_masked: str | None = None
    snapshot_id: str | None = None


class CancelRunRequest(BaseModel):
    pass  # 空 body 即可


# ============================================================
# 依赖注入：service getter（API 层替换为 FastAPI Depends）
# ============================================================

# MVP：service 在 router 初始化时绑定；测试可以直接 import 覆盖
_service: AnalysisAppService | None = None


def set_analysis_service(service: AnalysisAppService) -> None:
    """给 router 绑定 AnalysisAppService（应用启动时调用一次）。"""
    global _service
    _service = service


def get_analysis_service() -> AnalysisAppService:
    if _service is None:
        raise RuntimeError(
            "AnalysisAppService 未绑定。请在应用启动时调用 set_analysis_service(service)。"
        )
    return _service


def _run_to_view(run) -> RunView:
    return RunView(
        run_id=run.run_id,
        session_id=run.session_id,
        run_type=run.run_type,
        status=run.status,
        started_at=run.started_at,
        from_at=run.from_at,
        to_at=run.to_at,
        total_in_range=run.total_in_range,
        analyzed_count=run.analyzed_count,
        chunk_count=run.chunk_count,
        finished_at=run.finished_at,
        duration_ms=run.duration_ms,
        error_kind=run.error_kind,
        error_stage=run.error_stage,
        error_detail_masked=run.error_detail_masked,
        snapshot_id=run.snapshot_id,
    )


# ============================================================
# 端点
# ============================================================

@router.post("/theme", response_model=RunView, status_code=202)
def submit_theme_analysis(
    body: ThemeAnalysisSubmit,
    background_tasks: BackgroundTasks,
    service: AnalysisAppService = Depends(get_analysis_service),
):
    """提交主题分析（DEV-27 UX-01：提交即返回 QUEUED，执行转后台任务）。

    响应为提交时刻的 RunView（status=queued）；进度/终态经 GET /{run_id}
    或 /analyses/{run_id}/progress 片段轮询（§8.1.1）。
    """
    # DEV-28 REQ-28-01（P4 错误语义）：
    #   session_id 空/纯空白 → 400 INVALID_SESSION_ID
    #   session 不存在       → 404 SESSION_NOT_FOUND（服务层预校验，不再漏到外键 500）
    sid = (body.session_id or "").strip()
    if not sid:
        raise AppError(
            "INVALID_SESSION_ID", "session_id 不能为空",
            stage="validate", next_action="请提供有效 session_id",
            status_code=400,
        )
    try:
        run_id = service.submit_theme_analysis(
            session_id=sid,
            from_at=body.from_at,
            to_at=body.to_at,
            request_id=body.request_id,
        )
    except SessionNotFoundError:
        raise AppError(
            "SESSION_NOT_FOUND", "场次不存在",
            stage="query", next_action="请检查 session_id 或先创建场次",
            status_code=404,
        )
    background_tasks.add_task(safe_execute, service, run_id)
    run = service.get_run(run_id)
    return _run_to_view(run)


@router.get("/{run_id}", response_model=RunView)
def get_run(run_id: str, service: AnalysisAppService = Depends(get_analysis_service)):
    run = service.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"run 不存在：{run_id}")
    return _run_to_view(run)


@router.get("", response_model=list[RunView])
def list_runs(
    session_id: str = Query(..., description="场次 ID"),
    limit: int = Query(default=50, ge=1, le=200),
    service: AnalysisAppService = Depends(get_analysis_service),
):
    runs = service.list_runs(session_id, limit=limit)
    return [_run_to_view(r) for r in runs]


@router.post("/{run_id}/cancel", response_model=RunView)
def cancel_run(run_id: str, service: AnalysisAppService = Depends(get_analysis_service)):
    ok = service.cancel_run(run_id)
    run = service.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"run 不存在：{run_id}")
    if not ok:
        raise HTTPException(status_code=400, detail="无法取消（已终态）")
    return _run_to_view(run)


# ============================================================
# 页面端点（P-05 分析工作台）
# ============================================================

def _themes_with_evidence(request: Request, run) -> list[dict]:
    """主题卡片视图 + 证据原文（DEV-41 R-41-03：按 run 快照一次批量解析）。"""
    if not (run and run.status == RunStatus.SUCCEEDED.value):
        return []
    from liveinsight.adapters.db.repositories import (
        SqlCitationRepository, SqlConclusionRepository, SqlSnapshotRepository,
    )
    from liveinsight.api.session_view_helpers import (
        citation_evidence_item, resolve_snapshot_evidence,
    )

    engine = request.app.state.engine
    cr = SqlConclusionRepository(engine)
    citr = SqlCitationRepository(engine)
    themes: list[dict] = []
    valid_keys_all: list[str] = []
    for c in cr.list_by_run(run.run_id):
        cites = citr.list_by_conclusion(c["conclusion_id"])
        valid_keys = [ci["selection_key"] for ci in cites if ci["status"] == "valid"]
        valid_keys_all.extend(valid_keys)
        themes.append({
            "ordinal": c["ordinal"],
            "title": c["title"],
            "summary": c["summary"],
            "salience": c["salience"],
            "evidence_status": c["evidence_status"],
            "valid_keys": valid_keys,
            "invalid_keys_removed": [ci["selection_key"] for ci in cites if ci["status"] == "invalid"],
        })
    resolved = resolve_snapshot_evidence(
        SqlSnapshotRepository(engine), getattr(run, "snapshot_id", None), valid_keys_all
    )
    for t in themes:
        t["evidence"] = [
            citation_evidence_item(key, "valid", resolved) for key in t["valid_keys"]
        ]
    return themes


def _session_option(row, raw_counts: dict, *, current_not_in_filter: bool = False) -> dict:
    from liveinsight.api.routes_pages import platform_label
    from liveinsight.api.session_view_helpers import (
        format_created_date, primary_source_from_counts, primary_source_label,
    )

    primary = primary_source_from_counts(raw_counts.get(row.session_id, {}))
    return {
        "session_id": row.session_id,
        "name": row.name,
        "alias": getattr(row, "alias", None),
        "platform": row.platform,
        "platform_label": platform_label(row.platform),
        "primary_source_label": primary_source_label(primary),
        "created_date": format_created_date(row.created_at),
        "current_not_in_filter": current_not_in_filter,
    }


def _qa_panel_context(request: Request, session_id: str, run) -> dict:
    """DEV-31 T7：问答面板上下文（面板视图模型在 routes_qa，随当前场次 + 范围联动）。"""
    from liveinsight.api.routes_qa import qa_panel_context

    return qa_panel_context(
        request, session_id,
        run.from_at if run else None,
        run.to_at if run else None,
    )


@page_router.get("/analysis", response_class=HTMLResponse)
def analysis_index(
    request: Request,
    session_id: str | None = Query(default=None),
    run_id: str | None = Query(default=None),
    platform: str | None = Query(default=None),
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    data_type: str | None = Query(default=None),
    service: AnalysisAppService = Depends(get_analysis_service),
):
    """分析工作台主页面（DEV-41：统一筛选 + 真实范围/参与/来源 + 移除重命名）。"""
    templates = request.app.state.templates
    if templates is None:
        raise HTTPException(501, "Jinja2 模板未装配")

    from liveinsight.adapters.db.repositories import (
        SqlCommentRepository, SqlSessionRepository, SqlSnapshotRepository,
    )
    from liveinsight.api.routes_pages import (
        _action_items_panel_context,
        hotwords_insight_context,
        platform_label,
        render_not_found_page,
    )
    from liveinsight.api.session_view_helpers import (
        DATA_TYPES,
        PRIMARY_SOURCE_LABELS,
        SESSION_PLATFORMS,
        candidate_sessions,
        filter_sessions,
        format_range_label,
        parse_filter_params,
        primary_source_from_counts,
        primary_source_label,
        session_matches_filters,
    )

    engine = request.app.state.engine
    session_repo = SqlSessionRepository(engine)
    comment_repo = SqlCommentRepository(engine)
    all_sessions = session_repo.list(limit=500)
    parsed = parse_filter_params(platform, date_from, date_to, data_type)
    # DEV-43 R-43-02：平台/时间条件与来源计数无关，可前置收窄候选；
    # data_type 需在截断前对全部候选分类，无 data_type 时只统计最终展示的场次。
    candidates = candidate_sessions(all_sessions, parsed)
    if parsed["data_type"]:
        raw_counts = comment_repo.source_type_counts([s.session_id for s in candidates])
        primary_map = {
            sid_k: primary_source_from_counts(counts) for sid_k, counts in raw_counts.items()
        }
        matched_sessions = filter_sessions(candidates, primary_map, parsed)[:50]
    else:
        matched_sessions = candidates[:50]
        raw_counts = comment_repo.source_type_counts([s.session_id for s in matched_sessions])
        primary_map = {
            sid_k: primary_source_from_counts(counts) for sid_k, counts in raw_counts.items()
        }

    run = service.get_run(run_id) if run_id else None
    sid_in = (session_id or "").strip()
    current = None
    if sid_in:
        current = session_repo.get(sid_in)
        if current is None:
            return render_not_found_page(request)
    elif run is not None:
        # 旧书签只带 run_id：用 run 所属场次兜底
        current = session_repo.get(run.session_id)
        if current is None:
            run = None

    if current is not None and current.session_id not in raw_counts:
        extra_counts = comment_repo.source_type_counts([current.session_id])
        raw_counts.update(extra_counts)
        for k, v in extra_counts.items():
            primary_map[k] = primary_source_from_counts(v)

    current_mismatch = (
        current is not None and not session_matches_filters(current, primary_map, parsed)
    )
    if current is None:
        current = matched_sessions[0] if matched_sessions else None

    # run 与当前场次不一致时不串场展示（忽略 run）
    if run is not None:
        if current is None or run.session_id != current.session_id:
            run = None

    filter_no_match = (current is None) and bool(all_sessions)
    sid = current.session_id if current is not None else ""

    # 场次选择器选项：命中筛选的场次（当前场次不匹配时额外置顶并标注）
    session_options: list[dict] = []
    if current is not None and all(s.session_id != current.session_id for s in matched_sessions):
        session_options.append(_session_option(current, raw_counts, current_not_in_filter=True))
    for s in matched_sessions:
        session_options.append(_session_option(s, raw_counts))

    # 覆盖声明 + 主题列表（run 成功时从 Conclusions/Citations 读，并附证据原文）
    themes = _themes_with_evidence(request, run)
    declarations = ["分析已完成"] if (run and run.status == RunStatus.SUCCEEDED.value) else []

    # 范围 / 参与 / 来源（真实数据，不允许占位符 ?）
    range_label = ""
    total_in_range = 0
    source_type = None
    chunk_count = None
    if current is not None:
        csid = current.session_id
        if run is not None:
            chunk_count = run.chunk_count
            if run.snapshot_id:
                snap_range = SqlSnapshotRepository(engine).min_max_time(run.snapshot_id)
                if snap_range is None:
                    range_label = "范围不可用（快照缺失）"
                elif snap_range[0] is None or snap_range[1] is None:
                    range_label = "暂无评论"
                else:
                    range_label = format_range_label(snap_range[0], snap_range[1])
            else:
                range_label = "范围不可用（快照缺失）"
            total_in_range = run.total_in_range
            if total_in_range is None:
                total_in_range = comment_repo.count_range(csid, None, None)
        else:
            total_in_range = sum(raw_counts.get(csid, {}).values())
            min_t, max_t = comment_repo.min_max_time(csid)
            if total_in_range == 0 or min_t is None or max_t is None:
                range_label = "暂无评论"
            else:
                range_label = format_range_label(min_t, max_t)
        primary_cat = primary_map.get(csid)
        if primary_cat is None:
            primary_cat = primary_source_from_counts(raw_counts.get(csid, {}))
        source_type = primary_source_label(primary_cat)

    session_view = None
    if current is not None:
        from datetime import datetime as _dt
        try:
            created_fmt = _dt.fromtimestamp(current.created_at).strftime("%Y-%m-%d %H:%M")
        except Exception:
            created_fmt = "-"
        session_view = {
            "session_id": current.session_id,
            "name": current.name,
            "alias": getattr(current, "alias", None),
            "platform": current.platform,
            "room_id": current.room_id,
            "created_at": created_fmt,
        }

    if current is not None:
        extra = hotwords_insight_context(request, sid)
        action_ctx = _action_items_panel_context(request, sid)
        qa_ctx = _qa_panel_context(request, sid, run)
    else:
        extra = {"hotwords": [], "insight": None}
        action_ctx = {
            "session_id": "", "items": [], "total": 0, "done_count": 0,
            "in_progress_count": 0, "status_options": [],
        }
        qa_ctx = {
            "session_id": "", "from_at": "", "to_at": "", "turns": [], "error": None,
        }

    context = {
        "request": request,
        "session_id": sid,
        "session": session_view,
        "session_options": session_options,
        "range_label": range_label,
        "total_in_range": total_in_range,
        "chunk_count": chunk_count,
        "source_type": source_type,
        "gap_count": 0,
        "run": run,
        "status": run.status if run else None,
        "themes": themes,
        "declarations": declarations,
        "duration_ms": run.duration_ms if run else None,
        "error_stage": run.error_stage if run else None,
        "error_kind": run.error_kind if run else None,
        "error_detail": run.error_detail_masked if run else None,
        "chunk_no": 0,
        # DEV-41：筛选回显与状态
        "filter_platform": parsed["platform"] or "",
        "filter_date_from": parsed["date_from"],
        "filter_date_to": parsed["date_to"],
        "filter_data_type": parsed["data_type"] or "",
        "filter_error": parsed["error"],
        "filter_no_match": filter_no_match,
        "current_mismatch": current_mismatch,
        "platform_options": [
            {"value": p, "label": platform_label(p)} for p in SESSION_PLATFORMS
        ],
        "data_type_options": [
            {"value": dt, "label": PRIMARY_SOURCE_LABELS[dt]} for dt in DATA_TYPES
        ],
        # SEC-004：数据外发首次使用提示（按实际生效网关判定）
        "model_external": getattr(request.app.state, "model_external", False),
        "model_external_name": getattr(request.app.state, "model_external_name", ""),
        # 启动令牌注入页面，浏览器写请求带 X-Session-Token 闭环。
        "token": request.app.state.boot_token,
        # DEV-31 T7：多轮追问问答面板（随当前场次 + 范围联动）
        "qa_panel": qa_ctx,
        "hotwords": extra["hotwords"],
        "insight": extra["insight"],
    }
    context.update(action_ctx)
    return templates.TemplateResponse(request, "analysis/index.html", context)


@page_router.get("/analyses/{run_id}/progress", response_class=HTMLResponse)
def analysis_progress(
    run_id: str,
    request: Request,
    service: AnalysisAppService = Depends(get_analysis_service),
):
    """运行状态 HTMX 轮询片段（DEV-27 T3：真实块进度 + 阶段）。"""
    templates = request.app.state.templates
    run = service.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"run 不存在：{run_id}")
    prog = service.get_progress(run_id)
    return templates.TemplateResponse(
        request,
        "analysis/_progress.html",
        {
            "request": request,
            "status": run.status,
            "chunk_no": prog["done_chunks"],
            "chunk_count": prog["total_chunks"],
            "stage": prog["stage"],
            "hx_poll": True,
            "duration_ms": run.duration_ms,
            "error_stage": run.error_stage,
            "error_kind": run.error_kind,
            "error_detail": run.error_detail_masked,
        },
    )


@page_router.get("/analyses/{run_id}/themes", response_class=HTMLResponse)
def analysis_themes(
    run_id: str,
    request: Request,
    service: AnalysisAppService = Depends(get_analysis_service),
):
    """主题卡片列表片段。"""
    templates = request.app.state.templates
    run = service.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"run 不存在：{run_id}")

    themes = _themes_with_evidence(request, run)

    return templates.TemplateResponse(
        request,
        "analysis/_themes.html",
        {"request": request, "themes": themes},
    )
