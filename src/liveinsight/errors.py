"""统一错误响应结构与异常处理器。

错误三要素（与架构 §12.5 对齐）：发生了什么（message）、可能原因（stage）、下一步（next_action）。
任何未知异常都返回安全结构，不泄露堆栈、密钥或请求头。
"""
from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel


class ErrorBody(BaseModel):
    code: str
    message: str
    stage: str | None = None
    run_id: str | None = None
    next_action: str | None = None


class AppError(Exception):
    """应用级可预期错误，携带统一错误码与可读信息。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        stage: str | None = None,
        run_id: str | None = None,
        next_action: str | None = None,
        status_code: int = 400,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.stage = stage
        self.run_id = run_id
        self.next_action = next_action
        self.status_code = status_code


def _error_body(exc: AppError) -> dict:
    return ErrorBody(
        code=exc.code,
        message=exc.message,
        stage=exc.stage,
        run_id=exc.run_id,
        next_action=exc.next_action,
    ).model_dump()


def register_exception_handlers(app: FastAPI) -> None:
    """注册全局异常处理器到 FastAPI 应用。"""

    @app.exception_handler(AppError)
    async def _handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=_error_body(exc))

    @app.exception_handler(Exception)
    async def _handle_unhandled(request: Request, exc: Exception) -> JSONResponse:
        # 不回显原始异常消息，避免泄露堆栈、密钥或用户数据
        return JSONResponse(
            status_code=500,
            content=ErrorBody(
                code="INTERNAL_ERROR",
                message="服务内部错误",
                stage="unknown",
                next_action="请查看服务端日志排查，或稍后重试",
            ).model_dump(),
        )
