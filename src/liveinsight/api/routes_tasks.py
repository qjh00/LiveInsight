"""任务 API（DEV-29 REQ-29-01）：POST /api/v1/tasks 提交、GET /api/v1/tasks/{task_id} 查询。

课程契约（D02）的 HTTP 形态：提交任务 → task_id + 状态；查询 → 状态 + 已有结果。
写端点受 SecurityMiddleware 写令牌校验（X-Session-Token）；GET 只读放行。
渠道字段（channel）供网关/适配器携带平台事件信息；HTTP 直连调用可省略。
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from liveinsight.application.sessions import SessionNotFoundError
from liveinsight.application.task_service import ChannelRef
from liveinsight.errors import AppError

router = APIRouter(prefix="/api/v1/tasks", tags=["tasks"])


# ============================================================
# Request / Response Schemas
# ============================================================

class ChannelInfo(BaseModel):
    platform: str = Field(min_length=1, description="渠道标识（lark/terminal/local）")
    event_id: str = Field(min_length=1, description="平台事件唯一编号（去重键）")
    chat_id: str = Field(min_length=1, description="会话标识（回复位置）")
    user_id: str = Field(min_length=1, description="发送者（平台身份，非正文自称）")
    org_id: str | None = None


class TaskSubmit(BaseModel):
    kind: Literal["theme", "qa"] = Field(description="任务类型：主题分析 / 单轮问答")
    session_id: str = Field(description="场次 ID")
    from_at: float | None = Field(default=None, description="范围起点（epoch 秒）")
    to_at: float | None = Field(default=None, description="范围终点（epoch 秒）")
    question: str | None = Field(default=None, description="qa 必填：问题（2~200 字）")
    request_id: str | None = Field(default=None, description="客户端幂等键（可选）")
    channel: ChannelInfo | None = None


class TaskAckView(BaseModel):
    task_id: str
    run_type: str
    status: str
    deduplicated: bool


# ============================================================
# 依赖注入：从 app.state 取 TaskService（app.py 注册）
# ============================================================

def get_task_service(request: Request):
    svc = getattr(request.app.state, "task_service", None)
    if svc is None:
        raise HTTPException(status_code=503, detail="TaskService 未初始化")
    return svc


def _channel_ref(info: ChannelInfo | None) -> ChannelRef | None:
    if info is None:
        return None
    return ChannelRef(
        platform=info.platform,
        event_id=info.event_id,
        chat_id=info.chat_id,
        user_id=info.user_id,
        org_id=info.org_id,
    )


# ============================================================
# 端点
# ============================================================

@router.post("", response_model=TaskAckView, status_code=202)
def submit_task(
    body: TaskSubmit,
    background_tasks: BackgroundTasks,
    svc=Depends(get_task_service),
):
    """提交任务（立即返回 task_id + queued，执行转后台）。

    幂等：同 channel 事件重复提交返回原 task_id 且 deduplicated=true，不重复执行。
    """
    sid = (body.session_id or "").strip()
    if not sid:
        raise AppError(
            "INVALID_SESSION_ID", "session_id 不能为空",
            stage="validate", next_action="请提供有效 session_id",
            status_code=400,
        )
    ch = _channel_ref(body.channel)
    try:
        if body.kind == "theme":
            ack = svc.submit_theme_task(
                session_id=sid, from_at=body.from_at, to_at=body.to_at,
                request_id=body.request_id, channel=ch,
            )
        else:
            ack = svc.submit_qa_task(
                session_id=sid, from_at=body.from_at, to_at=body.to_at,
                question=body.question, request_id=body.request_id, channel=ch,
            )
    except SessionNotFoundError:
        raise AppError(
            "SESSION_NOT_FOUND", "场次不存在",
            stage="query", next_action="请检查 session_id 或先创建场次",
            status_code=404,
        )
    except ValueError as exc:
        # 问题非法 / 渠道字段缺失 → 400（fail-closed 早拦）
        raise AppError(
            "QA_QUESTION_INVALID", str(exc),
            stage="validate", next_action="请提供 2~200 字的有效问题",
            status_code=400,
        )

    # 幂等命中（deduplicated）时执行早已安排/完成，不重复调度（防同 run 双执行）
    if not ack.deduplicated:
        background_tasks.add_task(svc.execute_task, ack.task_id, question=body.question)

    return TaskAckView(
        task_id=ack.task_id, run_type=ack.run_type,
        status=ack.status, deduplicated=ack.deduplicated,
    )


@router.get("/{task_id}")
def get_task(task_id: str, svc=Depends(get_task_service)):
    """查询任务：状态 / 错误分类 / 结果 items（含证据引用）/ 回复状态。"""
    view = svc.get_task(task_id)
    if view is None:
        raise AppError(
            "TASK_NOT_FOUND", f"任务不存在：{task_id}",
            stage="query", next_action="请核对任务号（提交响应或回执中可获取）",
            status_code=404,
        )
    return view
