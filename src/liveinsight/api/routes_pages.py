"""HTML 页面路由（Jinja2 模板渲染）。

DEV-37 新信息架构（IA）：
  /                        → 场次与数据首页（场次列表 / 新建 / 重命名 / 上传 / 批次 / 最近评论 / 采集 / 雷达）
  /sessions/{id}           → 302 到 /?session_id={id}（旧链接兼容）
  /sessions/{id}/collector → 采集控制面板 HTMX 轮询片段
  /sessions/{id}/radar     → 实时雷达面板 HTMX 轮询片段
  /sessions/{id}/share-panel → 分享面板片段（分析工作台引用）
  /sessions/{id}/action-items-panel → 行动项面板片段（分析工作台引用）
  /collections/overview-panel → 全局活跃采集概览片段
"""
from __future__ import annotations

from datetime import datetime
import json
from types import SimpleNamespace
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from liveinsight.api.deps import require_boot_token
from liveinsight.domain.collection_target import (
    CollectionTargetError,
    normalize_room_target,
    supports_real_collection,
)
from liveinsight.api.session_view_helpers import (
    DATA_TYPES,
    PRIMARY_SOURCE_LABELS,
    SESSION_PLATFORMS,
    candidate_sessions,
    filter_sessions,
    format_created_date,
    parse_filter_params,
    primary_source_from_counts,
    primary_source_label,
)

router = APIRouter()


# ---------------- 文案/标签映射（确定性） ----------------

BATCH_SOURCE_LABELS = {
    "live_comment": "实时采集",
    "csv_upload": "上传 CSV",
    "xlsx_upload": "上传 Excel",
    "json_upload": "上传 JSON",
    "mock": "演示数据",
    "unknown": "未知",
}

BATCH_STATUS_LABELS = {
    "done": "完成",
    "failed": "失败",
    "processing": "处理中",
}

PLATFORM_LABELS = {
    "douyin": "抖音",
    "kuaishou": "快手",
    "bilibili": "B站",
    "custom": "自定义",
}


def batch_source_label(source_type: str | None) -> str:
    key = source_type or ""
    return BATCH_SOURCE_LABELS.get(key, key or "未知")


def batch_status_label(status: str | None) -> str:
    key = status or ""
    return BATCH_STATUS_LABELS.get(key, key or "-")


def platform_label(platform: str | None) -> str:
    key = platform or ""
    return PLATFORM_LABELS.get(key, key or "-")


def _fmt_ts(ts: float | None) -> str:
    """时间戳（秒）→ 人类可读字符串；None → -。"""
    if not ts:
        return "-"
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def _fmt_ts_short(ts: float | None) -> str:
    if not ts:
        return "-"
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def render_not_found_page(
    request: Request,
    error_title: str = "场次不存在",
    error_message: str = "该场次不存在或已被删除，请回到「场次与数据」重新选择。",
):
    """页面级 404（HTML，不泄露内部信息、不渲染任何场次数据）。"""
    templates: Jinja2Templates = request.app.state.templates
    if templates is None:
        raise HTTPException(501, "Jinja2 模板未装配")
    return templates.TemplateResponse(
        request,
        "partials/not_found.html",
        {
            "request": request,
            "error_title": error_title,
            "error_message": error_message,
        },
        status_code=404,
    )


def _collector_mode_of(request: Request) -> str:
    """读取采集器池当前模式（只读）：playwright / fake / unknown，不在模板硬编码。"""
    svc = getattr(request.app.state, "collection_app", None)
    pool = getattr(svc, "_pool", None) or getattr(request.app.state, "collector_pool", None)
    if pool is None:
        return "unknown"
    provider = getattr(pool, "provider", "")
    value = getattr(provider, "value", provider)
    v = str(value).lower()
    if v == "playwright":
        return "playwright"
    if v == "fake":
        return "fake"
    return "unknown"


def _collector_panel_context(request: Request, session_obj) -> dict:
    """采集卡/片段共用只读上下文（首屏与 HTMX 片段保持同一口径）。"""
    settings = request.app.state.settings
    gate_enabled = bool(getattr(settings, "allow_real_collection", False))
    mode = _collector_mode_of(request)
    mode_label = {
        "playwright": "真实采集器（Playwright）",
        "fake": "演示采集器（Fake）",
    }.get(mode, "未知")

    platform = (getattr(session_obj, "platform", "") or "") if session_obj is not None else ""
    platform_supported = supports_real_collection(platform) if session_obj is not None else False
    saved_room_url = (getattr(session_obj, "room_id", "") or "") if session_obj is not None else ""
    # DEV-43 R-43-05（D-43-3）：合规关闭态不读取/不输出全局采集地址
    global_room_url = (getattr(settings, "collector_room_url", "") or "") if gate_enabled else ""

    if saved_room_url.strip():
        raw_target, source = saved_room_url.strip(), "当前场次"
    elif global_room_url.strip():
        raw_target, source = global_room_url.strip(), "全局配置（LIVEINSIGHT_COLLECTOR_ROOM_URL）"
    else:
        raw_target, source = "", "未设置"

    target_url = ""
    target_invalid = False
    if raw_target:
        if platform_supported:
            try:
                target_url = normalize_room_target(platform, raw_target)
            except CollectionTargetError:
                target_invalid = True
        else:
            target_url = raw_target

    return {
        "gate_enabled": gate_enabled,
        "collector_mode": mode,
        "collector_mode_label": mode_label,
        "collector_is_demo": mode == "fake",
        "platform_supported": platform_supported,
        "saved_room_url": saved_room_url,
        "global_room_url": global_room_url,
        "target_room_url": target_url,
        "target_room_invalid": target_invalid,
        "target_room_source": source,
        "session_platform_label": platform_label(platform),
        "collector_room_url": global_room_url,  # 旧变量名兼容
        "session_exists": session_obj is not None,
    }


def _collector_for_session(request: Request, session_id: str) -> dict | None:
    """查这个 session 当前是否有正在采集的实例。"""
    svc = getattr(request.app.state, "collection_app", None)
    if svc is None:
        return None
    active = getattr(svc, "_active", {})
    for cid, state in active.items():
        if getattr(state, "session_id", None) == session_id:
            return {
                "collector_id": cid,
                "total_comments": getattr(state, "total_comments", 0),
                "total_gaps": getattr(state, "total_gaps", 0),
                "collector_status": getattr(state, "collector_status", "running"),
                "room_url": getattr(state, "room_id", "") or "",
                "mode": getattr(state, "mode", None) or _collector_mode_of(request),
            }
    return None


def _collection_overview_context(request: Request, session_id: str | None) -> dict:
    """当前场次采集概览上下文（DEV-45：仅当前场次，不跨其他场次）。"""
    now_fmt = _fmt_ts(datetime.now().timestamp())
    sid = (session_id or "").strip()
    if not sid:
        return {
            "overview_session_exists": False,
            "overview_active": None,
            "overview_now_fmt": now_fmt,
            "overview_missing_text": "未指定场次。",
        }

    from liveinsight.adapters.db.repositories import SqlSessionRepository

    sess = SqlSessionRepository(request.app.state.engine).get(sid)
    if sess is None:
        return {
            "overview_session_exists": False,
            "overview_active": None,
            "overview_now_fmt": now_fmt,
            "overview_missing_text": "场次不存在或已被删除。",
        }

    active_raw = _collector_for_session(request, sid)
    overview_active = None
    if active_raw:
        room = active_raw.get("room_url") or ""
        mode = active_raw.get("mode")
        if not room:
            target_label = "未设置"
        elif mode == "fake" and room == sid:
            target_label = "未设置（演示模式）"
        else:
            target_label = room
        overview_active = {
            "collector_id": active_raw.get("collector_id") or "",
            "collector_status": active_raw.get("collector_status") or "unknown",
            "total_comments": active_raw.get("total_comments", 0),
            "total_gaps": active_raw.get("total_gaps", 0),
            "target_label": target_label,
            "platform_label": platform_label(getattr(sess, "platform", "") or ""),
        }
    return {
        "overview_session_exists": True,
        "overview_active": overview_active,
        "overview_now_fmt": now_fmt,
        "overview_missing_text": "",
    }


RECENT_COMMENTS_DEFAULT_LIMIT = 15
RECENT_COMMENTS_MAX_LIMIT = 1000


def _normalize_recent_limit(raw: object) -> int:
    """DEV-47 R-47-01：归一化最近评论展示条数（默认 15，范围 15..1000）。"""
    try:
        n = int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return RECENT_COMMENTS_DEFAULT_LIMIT
    if n < RECENT_COMMENTS_DEFAULT_LIMIT:
        return RECENT_COMMENTS_DEFAULT_LIMIT
    return min(n, RECENT_COMMENTS_MAX_LIMIT)


def _next_recent_limit(total: int, shown: int, limit: int) -> int | None:
    """下一次「加载更多」的 limit；已全部展示或达到上限时返回 None。"""
    if total <= shown or limit >= RECENT_COMMENTS_MAX_LIMIT:
        return None
    next_limit = max(limit + RECENT_COMMENTS_DEFAULT_LIMIT, limit * 2)
    return min(total, RECENT_COMMENTS_MAX_LIMIT, next_limit)


def _recent_comment_views(request: Request, session_id: str, total: int, limit: int = 15) -> list[dict]:
    """「最近评论」视图：最新 N 条（倒序）+ 来源类型中文标签；/data 与片段路由共用同一口径。"""
    from liveinsight.adapters.db.repositories import SqlCommentRepository
    repo = SqlCommentRepository(request.app.state.engine)
    offset = max(0, total - limit)
    comments = repo.fetch_range(session_id, None, None, limit=limit, offset=offset)
    return [
        {
            "author_name_masked": c.get("author_name_masked") or c.get("author_name") or "匿名用户",
            "content": c.get("content", ""),
            "occurred_at": _fmt_ts(c.get("occurred_at")),
            "source_type": c.get("source_type") or "",
            "source_label": batch_source_label(c.get("source_type")),
        }
        for c in reversed(comments)
    ]


def _fetch_action_items(request: Request, session_id: str) -> list[dict]:
    """DEV-ACT-01：拉取 Session 的行动项列表（纯查询，无权限）。"""
    from liveinsight.adapters.db.repositories_action_items import SqlActionItemRepository
    repo = SqlActionItemRepository(request.app.state.engine)
    items = repo.list_by_session(session_id)
    return [
        {
            "item_id": i.item_id,
            "title": i.title,
            "note": i.note,
            "owner": i.owner,
            "status": i.status,
            "created_at": _fmt_ts(i.created_at),
            "updated_at": _fmt_ts(i.updated_at),
        }
        for i in items
    ]


def _action_items_panel_context(request: Request, session_id: str) -> dict:
    """首屏与 HTMX partial 共用同一套模板上下文。"""
    items = _fetch_action_items(request, session_id)
    return {
        "session_id": session_id,
        "items": items,
        "total": len(items),
        "done_count": sum(1 for item in items if item["status"] == "done"),
        "in_progress_count": sum(1 for item in items if item["status"] == "in_progress"),
        "status_options": [
            {"value": "pending", "label": "待处理"},
            {"value": "in_progress", "label": "进行中"},
            {"value": "done", "label": "已完成"},
        ],
    }


def hotwords_insight_context(request: Request, session_id: str) -> dict:
    """热词 TOP + 情绪洞察上下文（数据页/分析页共用同一查询口径）。"""
    from liveinsight.adapters.db.repositories_hotwords import (
        SqlHotwordRepository, SqlSessionInsightRepository,
    )

    hw_repo = SqlHotwordRepository(request.app.state.engine)
    ins_repo = SqlSessionInsightRepository(request.app.state.engine)
    hotwords = hw_repo.list_by_session(session_id, limit=12)
    insight = ins_repo.get_by_session(session_id)
    insight_dict = None
    if insight:
        highlights_raw = insight.get("highlights") or "[]"
        try:
            highlights_list = json.loads(highlights_raw) if highlights_raw else []
        except Exception:
            highlights_list = []
        insight_dict = {
            "sentiment_score": insight["sentiment_score"],
            "sentiment_label": insight["sentiment_label"],
            "summary": insight["summary"],
            "highlights": highlights_list,
            "prompt_id": insight["prompt_id"],
            "prompt_version": insight["prompt_version"],
            "model_id": insight["model_id"],
            "error": insight.get("error"),
        }
    return {"hotwords": hotwords, "insight": insight_dict}


def render_action_items_panel(request: Request, session_id: str) -> HTMLResponse:
    """渲染行动项局部 HTML；供 GET 面板和 HTMX 写操作复用。"""
    templates: Jinja2Templates = request.app.state.templates
    if templates is None:
        raise HTTPException(501, "Jinja2 模板未装配")
    return templates.TemplateResponse(
        request,
        "sessions/_action_items.html",
        {"request": request, **_action_items_panel_context(request, session_id)},
    )


# ---------------- 场次与数据首页（DEV-37 R-37-02/03/04） ----------------

def _batch_view(b) -> dict:
    return {
        "batch_id": b.batch_id,
        "batch_id_short": b.batch_id[-10:],
        "source_type": b.source_type,
        "source_label": batch_source_label(b.source_type),
        "file_name": b.file_name or "-",
        "status": b.status,
        "status_label": batch_status_label(b.status),
        "accepted_rows": b.accepted_rows,
        "dedup_rows": b.dedup_rows,
        "rejected_rows": b.rejected_rows,
        "imported_at": _fmt_ts_short(b.imported_at),
        "error_summary": b.error_summary,
    }


def _upload_banner(request: Request, session_id: str, uploaded: str | None) -> dict | None:
    """上传结果横幅（只读查询，无副作用）；批次不存在或不属于当前场次时忽略。"""
    if not uploaded:
        return None
    from liveinsight.adapters.db.repositories import SqlImportBatchRepository

    b = SqlImportBatchRepository(request.app.state.engine).get(uploaded)
    if b is None or b.session_id != session_id:
        return None
    error_code = None
    if b.error_summary and ":" in b.error_summary:
        error_code = b.error_summary.split(":", 1)[0].strip()
    return {
        "batch_id": b.batch_id,
        "batch_id_short": b.batch_id[-10:],
        "status": b.status,
        "ok": b.status == "done",
        "source_label": batch_source_label(b.source_type),
        "file_name": b.file_name or "-",
        "accepted_rows": b.accepted_rows,
        "dedup_rows": b.dedup_rows,
        "rejected_rows": b.rejected_rows,
        "error_summary": b.error_summary,
        "error_code": error_code,
    }


def _source_counts(request: Request, session_ids: list[str]) -> dict[str, dict[str, int]]:
    """批量取各场次 source_type 计数（一次分组查询）。"""
    from liveinsight.adapters.db.repositories import SqlCommentRepository

    return SqlCommentRepository(request.app.state.engine).source_type_counts(session_ids)


def _primary_map_from_counts(raw_counts: dict[str, dict[str, int]]) -> dict[str, str]:
    return {sid: primary_source_from_counts(counts) for sid, counts in raw_counts.items()}


def _session_list_rows(
    request: Request,
    sessions,
    *,
    raw_counts: dict[str, dict[str, int]] | None = None,
    batch_counts: dict[str, int] | None = None,
) -> list[dict]:
    """场次列表行（含评论数 / 批次数 / 主来源 / 创建日期，供场次管理页展示）。"""
    from liveinsight.adapters.db.repositories import SqlImportBatchRepository

    engine = request.app.state.engine
    if raw_counts is None:
        raw_counts = _source_counts(request, [s.session_id for s in sessions])
    if batch_counts is None:
        batch_counts = SqlImportBatchRepository(engine).count_by_sessions(
            [s.session_id for s in sessions]
        )
    rows: list[dict] = []
    for s in sessions:
        counts = raw_counts.get(s.session_id, {})
        primary = primary_source_from_counts(counts)
        rows.append({
            "session_id": s.session_id,
            "name": s.name,
            "alias": getattr(s, "alias", None),
            "platform": s.platform,
            "platform_label": platform_label(s.platform),
            "room_id": s.room_id,
            "comment_count": sum(counts.values()),
            "batch_count": batch_counts.get(s.session_id, 0),
            "primary_source": primary,
            "primary_source_label": primary_source_label(primary),
            "created_date": format_created_date(s.created_at),
            "updated_at": _fmt_ts_short(s.updated_at),
        })
    return rows


def resolve_session(repo, session_id: str | None, sessions: list):
    """按规格 §3.1 解析当前场次：显式 id 校验存在；缺省取最近更新；可为 None。

    返回 (current, not_found_flag)。
    """
    sid = (session_id or "").strip()
    if sid:
        current = repo.get(sid)
        return current, current is None
    return (sessions[0] if sessions else None), False


@router.get("/", response_class=HTMLResponse)
async def data_home_page(
    request: Request,
    session_id: str | None = None,
    uploaded: str | None = None,
    run_id: str | None = None,
    created: str | None = None,
    platform: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    data_type: str | None = None,
):
    """场次管理页（DEV-41：由原「场次与数据」首页拆出场次管理部分）。"""
    templates: Jinja2Templates = request.app.state.templates
    if templates is None:
        raise HTTPException(501, "Jinja2 模板未装配")

    sid = (session_id or "").strip()
    # 旧分析结果书签兼容（优先于 uploaded）：/?session_id=X&run_id=Y → /analysis?...
    if run_id:
        loc = "/analysis?"
        if sid:
            loc += f"session_id={quote(sid)}&"
        loc += f"run_id={quote(run_id)}"
        return RedirectResponse(url=loc, status_code=302)
    # 旧上传链接兼容：/?session_id=X&uploaded=Y → /data?session_id=X&uploaded=Y
    if uploaded:
        loc = "/data?"
        if sid:
            loc += f"session_id={quote(sid)}&"
        loc += f"uploaded={quote(uploaded)}"
        return RedirectResponse(url=loc, status_code=302)

    from liveinsight.adapters.db.repositories import SqlSessionRepository

    engine = request.app.state.engine
    session_repo = SqlSessionRepository(engine)
    all_sessions = session_repo.list(limit=500)
    current, missing = resolve_session(session_repo, sid, all_sessions)
    if missing:
        return render_not_found_page(request)

    parsed = parse_filter_params(platform, date_from, date_to, data_type)
    candidates = candidate_sessions(all_sessions, parsed)
    if parsed["data_type"]:
        # data_type 需在截断前对全部候选分类
        raw_counts = _source_counts(request, [s.session_id for s in candidates])
        primary_map = _primary_map_from_counts(raw_counts)
        matched = filter_sessions(candidates, primary_map, parsed)[:50]
    else:
        matched = candidates[:50]
        raw_counts = _source_counts(request, [s.session_id for s in matched])
        primary_map = _primary_map_from_counts(raw_counts)
    from liveinsight.adapters.db.repositories import SqlImportBatchRepository

    batch_counts = SqlImportBatchRepository(engine).count_by_sessions(
        [s.session_id for s in matched]
    )
    session_rows = _session_list_rows(
        request, matched, raw_counts=raw_counts, batch_counts=batch_counts
    )

    context = {
        "request": request,
        "token": request.app.state.boot_token,
        "active_tab": "manage",
        "sessions": session_rows,
        "has_any_sessions": bool(all_sessions),
        "current_session_id": current.session_id if current else "",
        "show_created_banner": (created == "1" and current is not None),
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
    }
    return templates.TemplateResponse(request, "sessions/manage.html", context)


@router.get("/data", response_class=HTMLResponse)
async def data_comments_page(
    request: Request,
    session_id: str | None = None,
    uploaded: str | None = None,
):
    """数据与评论页（DEV-41：上传 / 全局概览 / 采集 / 雷达 / 批次 / 最近评论）。"""
    templates: Jinja2Templates = request.app.state.templates
    if templates is None:
        raise HTTPException(501, "Jinja2 模板未装配")

    from liveinsight.adapters.db.repositories import (
        SqlCommentRepository, SqlImportBatchRepository, SqlSessionRepository,
    )

    engine = request.app.state.engine
    session_repo = SqlSessionRepository(engine)
    all_sessions = session_repo.list(limit=500)
    current, missing = resolve_session(session_repo, session_id, all_sessions)
    if missing:
        return render_not_found_page(request)

    settings = request.app.state.settings
    panel_ctx = _collector_panel_context(request, current)
    context = {
        "request": request,
        "token": request.app.state.boot_token,
        "active_tab": "data",
        "current_session_id": current.session_id if current else "",
        "session": None,
        "upload_banner": None,
        "total_comments": 0,
        "batch_count": 0,
        "live_batch_count": 0,
        "upload_batch_count": 0,
        "batches": [],
        "recent_comments": [],
        "collector_platform": settings.collector_platform,
        "collector_headless": settings.collector_headless,
        "active_collector": None,
        **panel_ctx,
        **_collection_overview_context(request, current.session_id if current else None),
    }

    if current is not None:
        csid = current.session_id
        comment_repo = SqlCommentRepository(engine)
        batch_repo = SqlImportBatchRepository(engine)
        total_comments = comment_repo.count_range(csid, None, None)
        batches = batch_repo.list_by_session(csid, limit=200)
        batch_views = [_batch_view(b) for b in batches]
        radar = _radar_for_session(request, csid)
        recent_limit = _normalize_recent_limit(request.query_params.get("recent_limit"))
        recent_comments = _recent_comment_views(
            request, csid, total_comments, limit=recent_limit,
        )
        context.update({
            "session": {
                "session_id": csid,
                "name": current.name,
                "alias": getattr(current, "alias", None),
                "platform": current.platform,
                "platform_label": platform_label(current.platform),
                "room_id": current.room_id,
                "created_at": _fmt_ts(current.created_at),
                "started_at": _fmt_ts(current.started_at),
            },
            "upload_banner": _upload_banner(request, csid, uploaded),
            "total_comments": total_comments,
            "batch_count": len(batch_views),
            "live_batch_count": sum(1 for b in batch_views if b["source_type"] == "live_comment"),
            "upload_batch_count": sum(1 for b in batch_views if b["source_type"].endswith("_upload")),
            "batches": batch_views,
            "recent_comments": recent_comments,
            "recent_total": total_comments,
            "recent_limit": recent_limit,
            "recent_next_limit": _next_recent_limit(
                total_comments, len(recent_comments), recent_limit,
            ),
            "recent_session_id": csid,
            "active_collector": _collector_for_session(request, csid),
            "radar_active": radar["active"],
            "radar_current": radar["current"],
            "radar_window_seconds": radar["config"].get("window_seconds", 300),
            "radar_llm_enabled": radar["config"].get("llm_enabled", False),
            "collector_status": None,
        })

    return templates.TemplateResponse(request, "sessions/data_home.html", context)


@router.get("/sessions/{session_id}/recent-comments", response_class=HTMLResponse)
async def recent_comments_fragment(session_id: str, request: Request):
    """最近评论只读 HTMX 片段（DEV-41：采集中每 2s 刷新；未知场次返回空态 200）。"""
    templates: Jinja2Templates = request.app.state.templates
    if templates is None:
        raise HTTPException(501, "Jinja2 模板未装配")

    from liveinsight.adapters.db.repositories import SqlCommentRepository

    comment_repo = SqlCommentRepository(request.app.state.engine)
    total = comment_repo.count_range(session_id, None, None)
    limit = _normalize_recent_limit(request.query_params.get("limit"))
    recent = _recent_comment_views(request, session_id, total, limit=limit) if total else []
    next_limit = _next_recent_limit(total, len(recent), limit)
    return templates.TemplateResponse(
        request,
        "sessions/_recent_comments.html",
        {
            "request": request,
            "recent_comments": recent,
            "recent_total": total,
            "recent_limit": limit,
            "recent_next_limit": next_limit,
            "recent_session_id": session_id,
        },
    )


@router.get("/sessions/{session_id}")
async def session_detail_page(session_id: str, request: Request):
    """旧场次详情路由兼容（DEV-37 R-37-09）：302 到 /?session_id={id}。"""
    from liveinsight.adapters.db.repositories import SqlSessionRepository

    session = SqlSessionRepository(request.app.state.engine).get(session_id)
    if session is None:
        return render_not_found_page(request)
    return RedirectResponse(url=f"/?session_id={quote(session_id)}", status_code=302)


@router.get("/sessions/{session_id}/collector", response_class=HTMLResponse)
async def collector_panel_fragment(session_id: str, request: Request):
    """采集控制面板 HTMX 轮询片段（首屏与片段共用 _collector_panel_context）。"""
    templates: Jinja2Templates = request.app.state.templates
    if templates is None:
        raise HTTPException(501, "Jinja2 模板未装配")

    from liveinsight.adapters.db.repositories import SqlSessionRepository

    sess = SqlSessionRepository(request.app.state.engine).get(session_id)
    template_session = sess if sess is not None else SimpleNamespace(
        session_id=session_id, platform="", room_id=None
    )
    panel_ctx = _collector_panel_context(request, sess)
    active_collector = _collector_for_session(request, session_id)

    return templates.TemplateResponse(
        request,
        "sessions/_collector_panel.html",
        {
            "request": request,
            "session": template_session,
            "active_collector": active_collector,
            **panel_ctx,
        },
    )


# ============================================================
# DEV-SHARE-01：分享面板 HTMX 片段
# ============================================================

def _render_share_panel(request: Request, session_id: str) -> HTMLResponse:
    """渲染分享面板片段（GET 片段与 HTML 写操作端点共用）。"""
    templates: Jinja2Templates = request.app.state.templates
    if templates is None:
        raise HTTPException(501, "Jinja2 模板未装配")

    from liveinsight.adapters.db.repositories import SqlSessionRepository
    repo = SqlSessionRepository(request.app.state.engine)
    s = repo.get(session_id)
    if s is None:
        # Session 已删除 → 返回面板片段但标记为"场次不存在"
        return templates.TemplateResponse(
            request,
            "sessions/_share_panel.html",
            {"request": request, "session_id": session_id, "session_deleted": True,
             "visibility": "private", "share_url": None, "has_token": False},
        )

    # 构造分享 URL（从 request 上下文拿 host）
    share_url = None
    if s.share_token:
        host = request.base_url.hostname or "127.0.0.1"
        port = request.base_url.port or 8765
        scheme = request.base_url.scheme or "http"
        share_url = f"{scheme}://{host}:{port}/s/share/{s.share_token}"

    return templates.TemplateResponse(
        request,
        "sessions/_share_panel.html",
        {
            "request": request,
            "session_id": session_id,
            "session_deleted": False,
            "visibility": getattr(s, "visibility", "private") or "private",
            "share_url": share_url,
            "share_token": getattr(s, "share_token", None),
            "has_token": s.share_token is not None,
        },
    )


def _share_panel_service(request: Request):
    from liveinsight.adapters.db.repositories import SqlSessionRepository
    from liveinsight.application.sessions import SessionAppService
    return SessionAppService(SqlSessionRepository(request.app.state.engine))


@router.get("/sessions/{session_id}/share-panel", response_class=HTMLResponse)
async def share_panel_fragment(
    session_id: str,
    request: Request,
    _auth: None = Depends(require_boot_token),  # DEV-SHARE-01 后端鉴权：HTMX 片段也需要令牌
):
    """分享控制面板 HTMX 片段——由分析工作台的分享卡片 hx-target 加载。"""
    return _render_share_panel(request, session_id)


@router.post("/sessions/{session_id}/share-panel/start", response_class=HTMLResponse)
async def share_panel_start(
    session_id: str,
    request: Request,
    _auth: None = Depends(require_boot_token),
):
    """HTML 片段端点：开启/刷新分享，返回完整分享面板片段（HTMX 按钮直接换入面板）。"""
    from liveinsight.application.sessions import SessionNotFoundError
    try:
        _share_panel_service(request).start_share(session_id)
    except SessionNotFoundError:
        pass  # 统一由 _render_share_panel 渲染「场次已删除」片段
    return _render_share_panel(request, session_id)


@router.post("/sessions/{session_id}/share-panel/stop", response_class=HTMLResponse)
async def share_panel_stop(
    session_id: str,
    request: Request,
    _auth: None = Depends(require_boot_token),
):
    """HTML 片段端点：关闭分享，返回完整分享面板片段。"""
    from liveinsight.application.sessions import SessionNotFoundError
    try:
        _share_panel_service(request).stop_share(session_id)
    except SessionNotFoundError:
        pass
    return _render_share_panel(request, session_id)


# ============================================================
# DEV-ACT-01：行动项 HTMX 片段（面板）
# ============================================================

@router.get("/sessions/{session_id}/action-items-panel", response_class=HTMLResponse)
async def action_items_panel_fragment(
    session_id: str,
    request: Request,
    _auth: None = Depends(require_boot_token),  # DEV-ACT-01 后端鉴权：HTMX 片段也需要令牌（私有数据）
):
    """行动项面板 HTMX 片段——分析工作台通过 hx-target 定期/操作后拉取刷新。"""
    return render_action_items_panel(request, session_id)


# ============================================================

def _radar_for_session(request: Request, session_id: str) -> dict:
    """查雷达服务的当前状态 + 最新快照。"""
    radar_svc = getattr(request.app.state, "radar_service", None)
    if radar_svc is None:
        return {"active": False, "current": None, "config": {}}

    active = radar_svc.is_active(session_id)
    config = radar_svc._active.get(session_id, {})
    raw = radar_svc._radar.get_current(session_id)
    current = None
    if raw:
        current = {
            "window_start": raw["window_start"],
            "window_end": raw["window_end"],
            "comment_count": raw["comment_count"],
            "truncated": False,  # RadarService 目前不回传 truncated 字段
            "hotwords": radar_svc._radar.parse_hotwords(raw["hotwords_json"]),
            "sentiment_score": raw.get("sentiment_score"),
            "sentiment_label": raw.get("sentiment_label"),
            "sentiment_summary": raw.get("sentiment_summary"),
            "llm_error": raw.get("llm_error"),
            "created_at": raw["created_at"],
        }
    return {
        "active": active,
        "current": current,
        "config": config,
    }


@router.get("/sessions/{session_id}/radar", response_class=HTMLResponse)
async def radar_panel_fragment(session_id: str, request: Request):
    """实时雷达面板 HTMX 轮询片段（每 15s 刷新一次）。"""
    templates: Jinja2Templates = request.app.state.templates
    if templates is None:
        raise HTTPException(501, "Jinja2 模板未装配")

    settings = request.app.state.settings
    radar = _radar_for_session(request, session_id)

    # 检查 collector 状态（用于面板里的提示文案）
    collector_status = None
    col_svc = getattr(request.app.state, "collection_app", None)
    if col_svc is not None:
        batches = col_svc.list_by_session(session_id)
        for b in batches:
            status = getattr(b, "status", None) or (b.get("status") if isinstance(b, dict) else None)
            if status == "processing":
                collector_status = "collecting"
                break

    return templates.TemplateResponse(
        request,
        "sessions/_radar_panel.html",
        {
            "request": request,
            "session": type("S", (), {"session_id": session_id})(),
            "gate_enabled": settings.allow_real_collection,
            "radar_active": radar["active"],
            "radar_current": radar["current"],
            "radar_window_seconds": radar["config"].get("window_seconds", 300),
            "radar_llm_enabled": radar["config"].get("llm_enabled", False),
            "collector_status": collector_status,
        },
    )


@router.get("/collections/overview-panel", response_class=HTMLResponse)
async def collections_overview_panel(request: Request, session_id: str | None = None):
    """当前场次采集概览 HTMX 片段（DEV-45：每 2s 刷新，只展示指定场次的直播间）。"""
    templates: Jinja2Templates = request.app.state.templates
    if templates is None:
        raise HTTPException(501, "Jinja2 模板未装配")

    return templates.TemplateResponse(
        request,
        "sessions/_session_collector_overview.html",
        {"request": request, **_collection_overview_context(request, session_id)},
    )
