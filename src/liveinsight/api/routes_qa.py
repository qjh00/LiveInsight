"""QA 问答 REST 端点（DEV-15；DEV-31 多轮追问增加线程字段）。

POST /api/v1/qa/ask  — 提交问答（立即返回提交时刻状态，执行转后台）
GET  /api/v1/qa/{run_id} — 查询 run 状态/结果（与提交响应同构）

DEV-31：响应携带 thread_id / turn_no / context_turns_used / thread_continued，
线程归属由服务端判定；线程超 10 轮 → HTTP 400 提示开新线程。
"""
from __future__ import annotations

import time

from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from liveinsight.application.analysis import safe_execute
from liveinsight.application.comments import SessionNoThemeAnalysisError
from liveinsight.application.sessions import SessionNotFoundError
from liveinsight.domain.qa_rules import CONTEXT_WINDOW_TURNS, ThreadDepthError
from liveinsight.domain.run_state import RunErrorKind, RunStatus


router = APIRouter(prefix="/api/v1/qa", tags=["qa"])

# 页面 router（DEV-31 T7：Web 问答面板，无前缀）
page_router = APIRouter(tags=["pages"])


# ============================================================
# 请求 / 响应 DTO
# ============================================================

class QAAskRequest(BaseModel):
    session_id: str = Field(..., min_length=1, description="场次 ID")
    from_at: float | None = Field(default=None, description="范围起始时间戳（秒）")
    to_at: float | None = Field(default=None, description="范围结束时间戳（秒）")
    question: str = Field(..., min_length=1, max_length=200, description="用户问题")
    request_id: str | None = Field(default=None, description="幂等键")


class QACitationView(BaseModel):
    citation_id: str
    selection_key: str
    status: str  # "valid" / "invalid"
    reason: str | None = None


class QAAnswerView(BaseModel):
    conclusion_id: str
    summary: str
    confidence: str | None = None
    evidence_status: str  # "valid" / "insufficient" / "conflicted"
    citations: list[QACitationView] = []


class QAAskResponse(BaseModel):
    run_id: str
    session_id: str
    status: str  # RunStatus
    answers: list[QAAnswerView] = []
    error: dict | None = None
    snapshot_id: str | None = None
    total_in_range: int | None = None
    analyzed_count: int | None = None
    duration_ms: int | None = None
    # DEV-31 多轮追问：线程归属四字段（提交与查询响应同构）
    thread_id: str | None = None
    turn_no: int | None = None
    context_turns_used: int = 0
    thread_continued: bool = False


# ============================================================
# 依赖注入
# ============================================================

def get_qa_service(request: Request):
    """从 app.state 拿 QAAppService（由 app.py 注册）。"""
    svc = getattr(request.app.state, "qa_service", None)
    if svc is None:
        raise HTTPException(status_code=503, detail="QA service 未初始化")
    return svc


# ============================================================
# POST /qa/ask
# ============================================================

@router.post("/ask", response_model=QAAskResponse)
def ask(
    req: QAAskRequest,
    background_tasks: BackgroundTasks,
    qa_svc=Depends(get_qa_service),
):
    """提交单轮问答（DEV-27 UX-01：提交即返回，执行转后台任务）。

    响应为提交时刻状态（queued，answers 为空）；完成后经 GET /api/v1/qa/{run_id} 查询结果。
    """
    # 1. 提交 run（先校验问题 + 幂等）
    try:
        run_id = qa_svc.submit_qa(
            session_id=req.session_id,
            from_at=req.from_at,
            to_at=req.to_at,
            question=req.question,
            request_id=req.request_id,
        )
    except ThreadDepthError as e:
        # 线程超 10 轮（DEV-31 §四）：拒绝提交，HTTP 400 提示开新线程
        raise HTTPException(status_code=400, detail=str(e))
    except SessionNotFoundError as e:
        # BUG-2 DEV-33：session 不存在 → 404
        raise HTTPException(status_code=404, detail=str(e))
    except SessionNoThemeAnalysisError as e:
        # BUG-2 DEV-33：无前置主题分析 → 400
        # 注意：HTTP header 值必须是 latin-1 可编码（RFC 7230），不能放中文；
        # 详情放在 body（detail=str(e) 已含中文），header 只放 ASCII 指引。
        raise HTTPException(
            status_code=400,
            detail=str(e),
            headers={"X-Next-Action": "Run theme analysis first: POST /api/v1/analyses/theme"},
        )
    except ValueError as e:
        # 问题非法 → 400
        return QAAskResponse(
            run_id="",
            session_id=req.session_id,
            status=RunStatus.FAILED.value,
            error={
                "kind": RunErrorKind.QA_QUESTION_EMPTY.value,
                "stage": "validate",
                "detail": str(e),
            },
        )

    # 2. 后台执行（safe_execute 兜底：未捕获异常也落 FAILED，§8.1.6）
    background_tasks.add_task(safe_execute, qa_svc, run_id, question=req.question)

    # 3. 立即返回提交时刻状态
    return _build_response(qa_svc, run_id)


@router.get("/{run_id}", response_model=QAAskResponse)
def get_qa_run(run_id: str, qa_svc=Depends(get_qa_service)):
    """查询问答 run 状态/结果（DEV-27 T3：后台执行后由前端轮询）。"""
    run = qa_svc.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"run 不存在：{run_id}")
    return _build_response(qa_svc, run_id)


def _build_response(qa_svc, run_id: str) -> QAAskResponse:
    """从 run 装配 QAAskResponse（提交响应与查询响应同构）。"""
    run = qa_svc.get_run(run_id)
    answers = _build_answers_from_run(qa_svc, run_id)

    error = None
    if run.status in {RunStatus.FAILED.value, RunStatus.EMPTY.value, RunStatus.INTERRUPTED.value}:
        error = {
            "kind": run.error_kind,
            "stage": getattr(run, "error_stage", None),
            "detail": getattr(run, "error_detail_masked", None),
        }

    thread_fields = _thread_fields(qa_svc, run)

    return QAAskResponse(
        run_id=run.run_id,
        session_id=run.session_id,
        status=run.status,
        answers=answers,
        error=error,
        snapshot_id=run.snapshot_id,
        total_in_range=getattr(run, "total_in_range", None),
        analyzed_count=getattr(run, "analyzed_count", None),
        duration_ms=run.duration_ms,
        **thread_fields,
    )


def _thread_fields(qa_svc, run) -> dict:
    """DEV-31 T6：线程归属四字段（提交与查询响应同构）。

    - thread_continued：本轮是否延续既有线程（turn_no ≥ 2，与 decide_thread().continued 等价）
    - context_turns_used：提交时线程内 succeeded（成功）轮次数，上下文窗口
      （3 轮）封顶——追问实际带上的上下文轮数（规则 3）
    """
    thread_id = getattr(run, "thread_id", None)
    turn_no = getattr(run, "turn_no", None)
    used = 0
    if thread_id and turn_no:
        prior_succeeded = [
            r for r in qa_svc._run_repo.list_by_thread(thread_id)
            if (r.turn_no or 0) < turn_no and r.status == RunStatus.SUCCEEDED.value
        ]
        used = min(len(prior_succeeded), CONTEXT_WINDOW_TURNS)
    return {
        "thread_id": thread_id,
        "turn_no": turn_no,
        "context_turns_used": used,
        "thread_continued": bool((turn_no or 1) >= 2),
    }


def _build_answers_from_run(qa_svc, run_id: str) -> list[QAAnswerView]:
    """从 run_id 拉 conclusions + citations，组装成 QAAnswerView。"""
    conc_repo = qa_svc._conc_repo
    cit_repo = qa_svc._cit_repo

    conclusions = conc_repo.list_by_run(run_id)
    answers: list[QAAnswerView] = []

    # 按 ordinal 排序
    conclusions.sort(key=lambda c: c.ordinal if hasattr(c, "ordinal") else 0)

    for conc in conclusions:
        conc_id = getattr(conc, "conclusion_id", conc.get("conclusion_id"))
        citations = cit_repo.list_by_conclusion(conc_id)
        cit_views = []
        for c in citations:
            cit_views.append(QACitationView(
                citation_id=getattr(c, "citation_id", c.get("citation_id")),
                selection_key=getattr(c, "selection_key", c.get("selection_key")),
                status=getattr(c, "status", c.get("status")),
                reason=getattr(c, "reason", c.get("reason")),
            ))
        answers.append(QAAnswerView(
            conclusion_id=conc_id,
            summary=getattr(conc, "summary", conc.get("summary", "")),
            confidence=getattr(conc, "salience", conc.get("salience")),
            evidence_status=getattr(conc, "evidence_status", conc.get("evidence_status", "unchecked")),
            citations=cit_views,
        ))

    return answers


# ============================================================
# DEV-31 T7：Web 问答面板（提问 / 轮询 / 引用展示 / 追问历史）
#
# 页面端点只做"服务端渲染碎片"：所有用户文本经 Jinja2 autoescape（自动转义）
# 输出，模板禁用 |safe（§四 XSS 边界）；业务提交与 JSON API 共用
# QAAppService.submit_qa + safe_execute（多端一致，规则 10）。
# ============================================================

_QA_STATUS_LABELS = {
    "queued": "排队中…",
    "running": "分析中…",
    "succeeded": "完成",
    "empty": "范围内没有评论",
    "failed": "失败",
    "cancelled": "已取消",
    "interrupted": "已中断",
}

_EVIDENCE_LABELS = {
    "valid": "证据充分",
    "insufficient": "证据不足",
    "conflicted": "证据有冲突",
    "unchecked": "证据未校验",
}


def qa_turn_view(request: Request, run, *, task: dict | None = None, resolved: dict | None = None) -> dict:
    """单轮视图模型（服务端渲染用）：问题 + 状态 + 回答/证据引用 + 线程标注。

    回答与引用取自 TaskService.get_task（只读持久化结果，不调模型）；
    线程标注含快照缺失降级判据，与 IM 口径同源（任务视图 thread 块）。

    DEV-41 R-41-03：`resolved` 可由面板批量预解析传入（多轮一次查询）；
    单轮调用未传时自行按 run 快照解析一次（只读、不调模型、不改 API DTO）。
    """
    if task is None:
        task = request.app.state.task_service.get_task(run.run_id) or {}
    thread = task.get("thread") or {}
    turn_no = run.turn_no or 1

    items = (task.get("result") or {}).get("items") or []
    if resolved is None:
        from liveinsight.adapters.db.repositories import SqlSnapshotRepository
        from liveinsight.api.session_view_helpers import resolve_snapshot_evidence

        valid_keys: list[str] = []
        for item in items:
            for cit in item.get("citations") or []:
                if cit.get("status") == "valid" and cit.get("selection_key"):
                    valid_keys.append(cit["selection_key"])
        resolved = resolve_snapshot_evidence(
            SqlSnapshotRepository(request.app.state.engine),
            getattr(run, "snapshot_id", None),
            valid_keys,
        )
    from liveinsight.api.session_view_helpers import citation_evidence_item

    answers = []
    for item in items:
        status = item.get("evidence_status") or "unchecked"
        citations = [
            citation_evidence_item(cit.get("selection_key"), cit.get("status"), resolved)
            for cit in (item.get("citations") or [])
        ]
        answers.append({
            "summary": item.get("summary") or "",
            "evidence_status": status,
            "evidence_label": _EVIDENCE_LABELS.get(status, status),
            "citations": citations,
        })

    return {
        "run_id": run.run_id,
        "turn_no": turn_no,
        "question": run.question or "（历史轮次未记录问题原文）",
        "status": run.status,
        "status_label": _QA_STATUS_LABELS.get(run.status, run.status),
        "thread_continued": bool(thread.get("thread_continued", turn_no >= 2)),
        "snapshot_degraded": bool(thread.get("snapshot_degraded")),
        "answers": answers,
        "error": task.get("error") or None,
    }


def qa_panel_context(
    request: Request,
    session_id: str,
    from_at: float | None,
    to_at: float | None,
    error: str | None = None,
) -> dict:
    """面板上下文：当前场次 + 范围的问答线程历史（按轮次升序）+ 提交错误提示。"""
    qa_svc = request.app.state.qa_service
    turns: list[dict] = []
    prior = qa_svc._run_repo.find_latest_qa_in_scope(session_id, from_at, to_at)
    if prior is not None and prior.thread_id:
        runs = sorted(
            qa_svc._run_repo.list_by_thread(prior.thread_id),
            key=lambda r: r.turn_no or 0,
        )
        # DEV-41：多轮证据原文一次批量解析（每页最多 1 次额外查询）
        task_service = request.app.state.task_service
        pair_tasks = [(r, task_service.get_task(r.run_id) or {}) for r in runs]
        keys_by_snapshot: dict[str, list[str]] = {}
        for r, task in pair_tasks:
            snap_id = getattr(r, "snapshot_id", None)
            if not snap_id:
                continue
            for item in (task.get("result") or {}).get("items") or []:
                for cit in item.get("citations") or []:
                    if cit.get("status") == "valid" and cit.get("selection_key"):
                        keys_by_snapshot.setdefault(snap_id, []).append(cit["selection_key"])
        resolved_by_snapshot: dict[str, dict] = {}
        if keys_by_snapshot:
            from liveinsight.adapters.db.repositories import SqlSnapshotRepository
            from liveinsight.api.session_view_helpers import resolve_snapshot_evidence_many

            resolved_by_snapshot = resolve_snapshot_evidence_many(
                SqlSnapshotRepository(request.app.state.engine), keys_by_snapshot
            )
        turns = [
            qa_turn_view(
                request, r, task=task,
                resolved=resolved_by_snapshot.get(getattr(r, "snapshot_id", None), {}),
            )
            for r, task in pair_tasks
        ]
    return {
        "session_id": session_id,
        "from_at": "" if from_at is None else repr(float(from_at)),
        "to_at": "" if to_at is None else repr(float(to_at)),
        "turns": turns,
        "error": error,
    }


@page_router.post("/qa/ask", response_class=HTMLResponse)
def qa_panel_submit(
    request: Request,
    background_tasks: BackgroundTasks,
    question: str = Form(...),
    session_id: str = Form(...),
    from_at: str = Form(default=""),
    to_at: str = Form(default=""),
):
    """面板提问提交：校验 + 幂等 + 线程归属后转后台执行，返回整面板碎片。

    异常文案（§四）：问题非法 → 面板内提示；线程超 10 轮 → "线程已达 10 轮
    上限，请开新线程"；均不创建运行记录之外的副作用。
    """
    templates = request.app.state.templates
    qa_svc = request.app.state.qa_service

    from_ts = to_ts = None
    error = None
    try:
        from_ts = float(from_at) if from_at.strip() else None
        to_ts = float(to_at) if to_at.strip() else None
    except ValueError:
        error = "时间范围参数非法，请刷新页面后重试。"

    if error is None:
        try:
            run_id = qa_svc.submit_qa(
                session_id=session_id,
                from_at=from_ts,
                to_at=to_ts,
                question=question,
            )
            # 与 JSON API 同轨：提交即返回，执行转后台（safe_execute 兜底）
            background_tasks.add_task(safe_execute, qa_svc, run_id, question=question)
        except ThreadDepthError as e:
            error = str(e)
        except SessionNotFoundError as e:
            # DEV-40 R-40-2：与 JSON API 一致，未知场次返回面板内可见错误而非未处理 500
            error = str(e)
        except SessionNoThemeAnalysisError as e:
            # DEV-40 R-40-2：未完成主题分析/空评论场次 → 面板内可见错误，不创建运行
            error = str(e)
        except ValueError as e:
            error = str(e)

    return templates.TemplateResponse(
        request,
        "analysis/_qa_panel.html",
        {
            "request": request,
            "qa_panel": qa_panel_context(
                request, session_id, from_ts, to_ts, error=error
            ),
        },
    )


@page_router.get("/qa/runs/{run_id}", response_class=HTMLResponse)
def qa_run_fragment(run_id: str, request: Request):
    """单轮卡片轮询片段：未终态由前端每 2 秒刷新本卡片，终态自然停止轮询。"""
    templates = request.app.state.templates
    run = request.app.state.qa_service.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"run 不存在：{run_id}")
    return templates.TemplateResponse(
        request,
        "analysis/_qa_turn.html",
        {"request": request, "turn": qa_turn_view(request, run)},
    )
