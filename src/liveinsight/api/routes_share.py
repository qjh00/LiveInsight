"""DEV-SHARE-01 分享只读页面路由。

与 routes_pages.py 分离：分享页面不需要启动令牌（靠 share_token 鉴权），
但必须保证只读——不暴露任何写按钮，不展示启动令牌，不允许跨域写请求。

安全边界：
- 无效 token → 统一 404 SHARE_NOT_FOUND（不区分"Session 不存在"vs"未分享"）
- 分享页面所有数据查询复用现有只读仓储，不做任何写操作
"""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from liveinsight.errors import AppError

router = APIRouter()


def _fmt_ts(ts: float | None) -> str:
    if not ts:
        return "-"
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def _get_app_deps(request: Request):
    """延迟构造分享页面所需的仓储/应用服务实例（避免循环 import）。"""
    from liveinsight.adapters.db.repositories import (
        SqlCommentRepository,
        SqlSessionRepository,
        SqlSnapshotRepository,
    )
    from liveinsight.adapters.db.run_chunk_repository import SqlRunChunkRepository
    from liveinsight.adapters.db.repositories import (
        SqlConclusionRepository,
        SqlCitationRepository,
        SqlRunRepository,
    )
    from liveinsight.adapters.db.repositories_hotwords import (
        SqlHotwordRepository,
        SqlSessionInsightRepository,
    )
    from liveinsight.application.sessions import SessionAppService

    engine = request.app.state.engine
    return {
        "session_svc": SessionAppService(SqlSessionRepository(engine)),
        "comment_repo": SqlCommentRepository(engine),
        "run_repo": SqlRunRepository(engine),
        "snapshot_repo": SqlSnapshotRepository(engine),
        "conclusion_repo": SqlConclusionRepository(engine),
        "citation_repo": SqlCitationRepository(engine),
        "hotword_repo": SqlHotwordRepository(engine),
        "insight_repo": SqlSessionInsightRepository(engine),
    }


@router.get("/s/share/{share_token}", response_class=HTMLResponse)
async def share_session_page(share_token: str, request: Request):
    """DEV-SHARE-01：只读分享页面——通过 token 鉴权，展示 Session + 评论 + 已有分析。"""
    templates: Jinja2Templates = request.app.state.templates
    if templates is None:
        raise HTTPException(501, "Jinja2 模板未装配")

    deps = _get_app_deps(request)
    svc = deps["session_svc"]

    # 1. 通过 token 查 Session（无效 token 统一 404）
    session = svc.get_by_share_token(share_token)
    if session is None:
        raise AppError(
            "SHARE_NOT_FOUND",
            "分享链接无效或已关闭",
            stage="auth",
            next_action="请联系分享者获取新的分享链接",
            status_code=404,
        )

    # 2. 只读数据查询
    comment_repo = deps["comment_repo"]
    run_repo = deps["run_repo"]
    conclusion_repo = deps["conclusion_repo"]
    citation_repo = deps["citation_repo"]
    snapshot_repo = deps["snapshot_repo"]
    hotword_repo = deps["hotword_repo"]
    insight_repo = deps["insight_repo"]

    session_id = session.session_id
    total_comments = comment_repo.count_range(session_id, None, None)

    # 已有成功运行（主题分析 + QA）
    runs = run_repo.list_by_session(session_id, limit=20)
    analysis_runs = [r for r in runs if r.status == "succeeded" and r.run_type in ("theme_analysis", "qa")]

    # 评论预览（最新 20 条）
    comments_preview = comment_repo.fetch_range(session_id, None, None, limit=20)
    comment_list = [
        {
            "author_name_masked": c.get("author_name_masked") or c.get("author_name") or "匿名用户",
            "content": c.get("content", ""),
            "occurred_at": _fmt_ts(c.get("occurred_at")),
        }
        for c in reversed(comments_preview)
    ]

    # 热词 TOP + 情绪洞察
    hotwords = hotword_repo.list_by_session(session_id, limit=12)
    insight = insight_repo.get_by_session(session_id)
    insight_dict = None
    if insight:
        highlights_raw = insight.get("highlights") or "[]"
        try:
            import json as _json
            highlights_list = _json.loads(highlights_raw) if highlights_raw else []
        except Exception:
            highlights_list = []
        insight_dict = {
            "sentiment_score": insight["sentiment_score"],
            "sentiment_label": insight["sentiment_label"],
            "summary": insight["summary"],
            "highlights": highlights_list,
        }

    # 已有分析的主题/证据汇总（取最新一次 theme_analysis run）
    analysis_sections = []
    for run in analysis_runs:
        conclusions = conclusion_repo.list_by_run(run.run_id)  # list[dict]
        citations = citation_repo.list_by_run(run.run_id)      # list[dict]
        # 构建 conclusion_id → citations 映射
        from collections import defaultdict
        cits_map: dict[str, list] = defaultdict(list)
        for c in citations:
            cits_map[c["conclusion_id"]].append(c)
        conclusions_data = []
        for c in conclusions:
            c_cits = cits_map.get(c["conclusion_id"], [])
            # 取每条 citation 的证据详情
            evidence_details = []
            for cit in c_cits:
                snap = snapshot_repo.get(cit["snapshot_id"])
                if snap is None:
                    continue
                snap_comments = snapshot_repo.list_comments(cit["snapshot_id"])
                sc = next((s for s in snap_comments if s.selection_key == cit["selection_key"]), None)
                if sc:
                    evidence_details.append({
                        "selection_key": cit["selection_key"],
                        "content": sc.content,
                        "author_name_masked": sc.author_name_masked,
                        "occurred_at": _fmt_ts(sc.occurred_at),
                        "status": cit["status"],
                    })
            conclusions_data.append({
                "conclusion_id": c["conclusion_id"],
                "type": c["type"],
                "title": c["title"],
                "summary": c["summary"],
                "evidence_status": c["evidence_status"],
                "evidence": evidence_details,
            })
        analysis_sections.append({
            "run_id": run.run_id,
            "run_type": run.run_type,
            "run_type_label": "问答" if run.run_type == "qa" else "主题分析",
            # DEV-46 R-46-02：QA 运行必须把提问原文一并带上，避免只看到答案
            "question": (getattr(run, "question", None) or "").strip(),
            "started_at": _fmt_ts(run.started_at),
            "from_at": _fmt_ts(run.from_at),
            "to_at": _fmt_ts(run.to_at),
            "total_in_range": run.total_in_range,
            "conclusions": conclusions_data,
        })

    session_dict = {
        "session_id": session.session_id,
        "name": session.name,
        "platform": session.platform,
        "room_id": session.room_id,
        "owner_name": session.owner_name or "-",
        "created_at": _fmt_ts(session.created_at),
        "started_at": _fmt_ts(session.started_at),
    }

    return templates.TemplateResponse(
        request,
        "share/index.html",
        {
            "request": request,
            "token": None,  # 关键：分享页面不暴露启动令牌
            "session": session_dict,
            "total_comments": total_comments,
            "comments": comment_list,
            "hotwords": hotwords,
            "insight": insight_dict,
            "analysis_sections": analysis_sections,
        },
    )
