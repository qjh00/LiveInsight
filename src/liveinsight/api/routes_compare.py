"""DEV-32 同房间多场对比 REST 端点 + htmx 进度片段。

与 routes_analyses 同构：
  - router       /api/v1/compare  → POST 提交（202 排队，后台执行）、GET 聚合详情
  - page_router  /compare/{id}/progress → htmx 轮询片段（读方法，免令牌）
安全：POST 由 SecurityMiddleware 统一校验 X-Session-Token（403），本层不重复实现；
      领域异常映射为 AppError（400/404），走全局统一错误响应结构。
"""
from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, FileResponse
from pydantic import BaseModel, Field

from liveinsight.application.compare import (
    CompareAppService,
    safe_execute_compare,
)
from liveinsight.domain.compare import (
    CompareNotFoundError,
    ComparePreconditionError,
    CompareValidationError,
)
from liveinsight.errors import AppError

# API router（/api/v1/compare 前缀）
router = APIRouter(prefix="/api/v1/compare", tags=["compare"])

# 页面 router（htmx 片段，无前缀）
page_router = APIRouter(tags=["pages"])


# ============================================================
# Request / Response Schemas
# ============================================================

class CompareSubmit(BaseModel):
    session_ids: list[str] = Field(
        ..., description="要对比的场次 id 或别名列表（须同房间，2-5 场）"
    )
    compare_question: str | None = Field(
        default=None, description="聚焦问题（可选；为空使用默认问题）"
    )
    request_id: str | None = Field(
        default=None, description="客户端幂等键（可选；未提供时服务端按场次集合+问题生成）"
    )


class CompareAccepted(BaseModel):
    compare_run_id: str
    status: str


# ============================================================
# 依赖注入：service getter（与 routes_analyses 同模式）
# ============================================================

_service: CompareAppService | None = None


def set_compare_service(service: CompareAppService) -> None:
    """给 router 绑定 CompareAppService（应用启动时调用一次）。"""
    global _service
    _service = service


def get_compare_service() -> CompareAppService:
    if _service is None:
        raise RuntimeError(
            "CompareAppService 未绑定。请在应用启动时调用 set_compare_service(service)。"
        )
    return _service


# CompareReportAppService 注入（同模式）
_report_service = None


def set_compare_report_service(service) -> None:
    """绑定 CompareReportAppService（应用启动时调用一次）。"""
    global _report_service
    _report_service = service


def get_compare_report_service():
    if _report_service is None:
        raise RuntimeError(
            "CompareReportAppService 未绑定。请在应用启动时调用 set_compare_report_service(service)。"
        )
    return _report_service


# ============================================================
# 端点
# ============================================================

@router.post("", response_model=CompareAccepted, status_code=202)
def submit_compare(
    body: CompareSubmit,
    background_tasks: BackgroundTasks,
    service: CompareAppService = Depends(get_compare_service),
):
    """提交同房间多场对比（DEV-32：提交即返回 queued，执行转后台任务）。

    校验失败 → 400（数量/去重/同房间/问题长度/场次存在/已有主题分析）。
    """
    try:
        compare_run_id = service.submit_compare(
            body.session_ids,
            compare_question=body.compare_question or "",
            request_id=body.request_id,
        )
    except CompareValidationError as exc:
        raise AppError(
            "COMPARE_INVALID_INPUT", str(exc),
            stage="validate",
            next_action="请检查场次数量（2-5）、是否同房间、问题长度后重试",
            status_code=400,
        )
    except ComparePreconditionError as exc:
        raise AppError(
            "COMPARE_PRECONDITION", str(exc),
            stage="validate",
            next_action="请确认场次存在且每场都已有已完成的主题分析",
            status_code=400,
        )
    background_tasks.add_task(safe_execute_compare, service, compare_run_id)
    return CompareAccepted(compare_run_id=compare_run_id, status="queued")


@router.get("/{compare_run_id}")
def get_compare(
    compare_run_id: str,
    service: CompareAppService = Depends(get_compare_service),
):
    """查询对比任务聚合结果（run + 输入场次 + 结论 + 引用 + 覆盖率）。"""
    try:
        return service.get_compare(compare_run_id)
    except CompareNotFoundError as exc:
        raise AppError(
            "COMPARE_NOT_FOUND", str(exc),
            stage="query",
            next_action="请检查 compare_run_id 是否正确",
            status_code=404,
        )


def _compare_progress_context(run: dict, *, hx_poll: bool) -> dict:
    """构造 compare/_progress.html 所需上下文（整页首屏与片段轮询共用，DEV-40 R-40-1）。"""
    return {
        "status": run.get("status"),
        "hx_poll": hx_poll,
        "duration_ms": run.get("duration_ms"),
        "error_stage": run.get("error_stage"),
        "error_kind": run.get("error_kind"),
        "error_detail": run.get("error_detail_masked"),
        "summary": run.get("summary"),
        "item_count": run.get("item_count"),
    }


@page_router.get("/compare/{compare_run_id}/progress", response_class=HTMLResponse)
def compare_progress(
    compare_run_id: str,
    request: Request,
    service: CompareAppService = Depends(get_compare_service),
):
    """对比任务状态 htmx 轮询片段（DEV-32 T8）。"""
    templates = request.app.state.templates
    try:
        data = service.get_compare(compare_run_id)
    except CompareNotFoundError:
        raise HTTPException(status_code=404, detail=f"对比任务不存在：{compare_run_id}")
    run = data["compare_run"]
    return templates.TemplateResponse(
        request,
        "compare/_progress.html",
        {"request": request, **_compare_progress_context(run, hx_poll=True)},
    )


# ============================================================
# DEV-32 T9：Web 对比页（首页 + 结果片段）
# ============================================================

def _eligible_rooms(sessions: list, run_repo) -> tuple[list[str], list]:
    """DEV-41 R-41-06：只保留“同一房间至少 2 场已完成主题分析”的房间与合格场次。"""
    eligible_ids = run_repo.sessions_with_succeeded_theme([s.session_id for s in sessions])
    eligible_sessions = [
        s for s in sessions
        if s.session_id in eligible_ids and (getattr(s, "room_id", None) or "").strip()
    ]
    counts: dict[str, int] = {}
    for s in eligible_sessions:
        counts[s.room_id] = counts.get(s.room_id, 0) + 1
    rooms: list[str] = []
    seen: set[str] = set()
    for s in eligible_sessions:
        rid = s.room_id
        if counts.get(rid, 0) >= 2 and rid not in seen:
            seen.add(rid)
            rooms.append(rid)
    return rooms, eligible_sessions


def _compare_evidence_context(request: Request, run_data: dict | None) -> dict:
    """DEV-41 R-41-03：按来源场次快照批量解析对比引用原文（每个来源场次最多 1 次查询）。"""
    if not run_data:
        return {"evidence_by_session": {}, "session_names": {}}
    from liveinsight.adapters.db.repositories import SqlSnapshotRepository
    from liveinsight.api.session_view_helpers import resolve_snapshot_evidence

    snap_by_session: dict[str, str | None] = {}
    session_names: dict[str, str] = {}
    for inp in run_data.get("inputs") or []:
        sid = inp.get("session_id")
        if not sid:
            continue
        snap_by_session[sid] = inp.get("snapshot_id")
        if inp.get("session_name"):
            session_names[sid] = inp["session_name"]
    keys_by_session: dict[str, list[str]] = {}
    for concl in run_data.get("conclusions") or []:
        for cit in concl.get("citations") or []:
            if cit.get("status") != "valid":
                continue
            sid = cit.get("source_session_id")
            key = cit.get("selection_key")
            if sid and key:
                keys_by_session.setdefault(sid, []).append(key)
    snap_repo = SqlSnapshotRepository(request.app.state.engine)
    evidence_by_session: dict[str, dict[str, dict]] = {}
    for sid, keys in keys_by_session.items():
        resolved = resolve_snapshot_evidence(snap_repo, snap_by_session.get(sid), keys)
        if resolved:
            evidence_by_session[sid] = resolved
    return {"evidence_by_session": evidence_by_session, "session_names": session_names}


@page_router.get("/compare", response_class=HTMLResponse)
def compare_index(
    request: Request,
    room_id: str | None = None,
    compare_run_id: str | None = None,
    platform: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    data_type: str | None = None,
):
    """Web 对比页首页（DEV-41：房间/场次均受“已完成主题分析”约束 + 统一筛选）。"""
    from liveinsight.adapters.db.repositories import (
        SqlCommentRepository, SqlRunRepository, SqlSessionRepository,
    )
    from liveinsight.api.routes_pages import platform_label
    from liveinsight.api.session_view_helpers import (
        DATA_TYPES,
        PRIMARY_SOURCE_LABELS,
        SESSION_PLATFORMS,
        filter_sessions,
        format_created_date,
        parse_filter_params,
        primary_source_from_counts,
        primary_source_label,
    )

    templates = request.app.state.templates
    engine = request.app.state.engine
    session_repo = SqlSessionRepository(engine)
    run_repo = SqlRunRepository(engine)
    comment_repo = SqlCommentRepository(engine)
    compare_svc = getattr(request.app.state, "compare_service", None)

    all_sessions = session_repo.list(limit=500)
    parsed = parse_filter_params(platform, date_from, date_to, data_type)
    rooms, eligible_sessions = _eligible_rooms(all_sessions, run_repo)
    explicit_room = (room_id or "").strip()
    room_ineligible = False
    if explicit_room:
        selected_room = explicit_room
        if selected_room not in rooms:
            room_ineligible = True
    else:
        selected_room = rooms[0] if rooms else ""

    session_rows: list[dict] = []
    insufficient = False
    if selected_room and not room_ineligible:
        room_sessions = [s for s in eligible_sessions if s.room_id == selected_room]
        raw_counts = comment_repo.source_type_counts([s.session_id for s in room_sessions])
        primary_map = {
            sid: primary_source_from_counts(counts) for sid, counts in raw_counts.items()
        }
        matched = filter_sessions(room_sessions, primary_map, parsed)
        insufficient = len(matched) < 2
        for s in matched:
            primary = primary_source_from_counts(raw_counts.get(s.session_id, {}))
            session_rows.append({
                "session_id": s.session_id,
                "name": s.name or s.session_id,
                "room_id": s.room_id,
                "platform": s.platform,
                "platform_label": platform_label(s.platform),
                "primary_source_label": primary_source_label(primary),
                "created_date": format_created_date(s.created_at),
            })

    run_data = None
    if compare_run_id and compare_svc:
        try:
            run_data = compare_svc.get_compare(compare_run_id)
        except CompareNotFoundError:
            run_data = None

    context = {
        "request": request,
        "rooms": rooms,
        "selected_room": selected_room,
        "room_ineligible": room_ineligible,
        "insufficient": insufficient,
        "sessions": session_rows,
        "run_data": run_data,
        "compare_run_id": compare_run_id,
        "token": request.app.state.boot_token,
        "filter_platform": parsed["platform"] or "",
        "filter_date_from": parsed["date_from"],
        "filter_date_to": parsed["date_to"],
        "filter_data_type": parsed["data_type"] or "",
        "filter_error": parsed["error"],
        "platform_options": [
            {"value": p, "label": platform_label(p)} for p in SESSION_PLATFORMS
        ],
        "data_type_options": [
            {"value": dt, "label": PRIMARY_SOURCE_LABELS[dt]} for dt in DATA_TYPES
        ],
        "model_external": getattr(request.app.state, "model_external", False),
        "model_external_name": getattr(request.app.state, "model_external_name", ""),
    }
    context.update(_compare_evidence_context(request, run_data))
    # DEV-40 R-40-1：整页带 compare_run_id 时同步补齐 _progress.html 顶层上下文，
    # 使刷新/直接打开结果页也能显示状态、耗时、摘要与结论数（hx_poll=False 不触发自动刷新）。
    if run_data:
        context.update(
            _compare_progress_context(run_data["compare_run"], hx_poll=False)
        )
    return templates.TemplateResponse(request, "compare/index.html", context)


@page_router.get("/compare/{compare_run_id}/result", response_class=HTMLResponse)
def compare_result(
    compare_run_id: str,
    request: Request,
    service: CompareAppService = Depends(get_compare_service),
):
    """对比结果片段（DEV-41：四类结论 + 证据原文 + 覆盖率）。"""
    templates = request.app.state.templates
    try:
        data = service.get_compare(compare_run_id)
    except CompareNotFoundError:
        raise HTTPException(status_code=404, detail=f"对比任务不存在：{compare_run_id}")
    return templates.TemplateResponse(
        request,
        "compare/_result.html",
        {"request": request, "data": data, **_compare_evidence_context(request, data)},
    )


@page_router.get("/compare/{compare_run_id}/download")
def compare_download(
    compare_run_id: str,
    format: str = "html",
    force: bool = False,
    report_service=Depends(get_compare_report_service),
):
    """下载对比报告（DEV-32 补充：Web 页 HTML/Markdown 导出）。

    - format=html（默认）或 markdown
    - force=False（默认）：已有文件直接返回；force=True 强制重新生成
    - 端点内部调 export_compare_report 确保文件存在 → FileResponse 带 filename 让浏览器直接下载
    """
    if format not in ("html", "markdown"):
        raise HTTPException(status_code=400, detail=f"不支持的格式：{format}（仅 html/markdown）")

    try:
        result = report_service.export_compare_report(
            compare_run_id, format, force=force,
        )
    except ValueError as exc:
        # run 不存在 / 非 succeeded
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc))

    file_path = result["file_path"]
    media_type = "text/html; charset=utf-8" if format == "html" else "text/markdown; charset=utf-8"
    import os
    filename = os.path.basename(file_path)
    return FileResponse(
        path=file_path,
        media_type=media_type,
        filename=filename,
    )
