"""多格式导入 REST API（CSV/XLSX/JSON 自动分派 + 预览 + 正式导入）。

端点：
  POST   /api/v1/sessions/{id}/imports          上传多格式（自动分派，写，需令牌）
  POST   /api/v1/sessions/{id}/imports/preview  只读预览（解析不入库）
  GET    /api/v1/sessions/{id}/imports          列出批次（读，无令牌）
  GET    /api/v1/imports/{batch_id}             批次明细（读，无令牌）
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, HTTPException, Path, Query, Request, UploadFile

from liveinsight.application.imports import (
    ImportAppService,
    ImportResult,
    PreviewResult,
)
from liveinsight.application.sessions import SessionNotFoundError
from liveinsight.errors import AppError

router = APIRouter(tags=["imports"])


# ---------------- 依赖注入 ----------------

def _get_service(request: Request) -> ImportAppService:
    from liveinsight.adapters.db.repositories import (
        SqlCommentRepository,
        SqlImportBatchRepository,
        SqlImportRejectionRepository,
        SqlSessionRepository,
    )
    engine = request.app.state.engine
    return ImportAppService(
        session_repo=SqlSessionRepository(engine),
        batch_repo=SqlImportBatchRepository(engine),
        comment_repo=SqlCommentRepository(engine),
        rejection_repo=SqlImportRejectionRepository(engine),
    )


# ---------------- 响应模型 ----------------

from pydantic import BaseModel


class BatchResponse(BaseModel):
    batch_id: str
    session_id: str
    source_type: str
    file_name: str | None = None
    total_rows: int = 0
    accepted_rows: int = 0
    rejected_rows: int = 0
    dedup_rows: int = 0
    status: str
    error_summary: str | None = None
    imported_at: float


class ImportResponse(BaseModel):
    """POST /imports 返回。"""
    batch_id: str
    session_id: str
    source_type: str
    file_name: str | None = None
    total_rows: int
    accepted_rows: int
    inserted_rows: int
    dedup_rows: int
    rejected_rows: int
    status: str
    error_summary: str | None = None


# ---------------- 端点 ----------------

@router.post(
    "/api/v1/sessions/{session_id}/imports",
    response_model=ImportResponse,
    status_code=201,
    summary="上传评论（支持 CSV/XLSX/JSON 自动分派）",
    description=(
        "自动识别扩展名（.csv / .xlsx / .json）或 content-type 分派解析器。"
        "必需字段：room_id, content, recv_at（JSON/Excel 键名同 CSV）。"
        "文件 ≤ 10 MB，≤ 50,000 行。"
    ),
)
async def import_any(
    session_id: str = Path(...),
    file: UploadFile = File(...),
    service: ImportAppService = Depends(_get_service),
):
    file_bytes = await file.read()
    try:
        result = service.import_any(
            session_id=session_id,
            file_bytes=file_bytes,
            file_name=file.filename,
            content_type=file.content_type,
        )
    except SessionNotFoundError:
        raise AppError(
            "SESSION_NOT_FOUND", "场次不存在",
            stage="query", next_action="请检查 session_id 或先创建场次",
            status_code=404,
        )
    return ImportResponse(
        batch_id=result.batch_id, session_id=result.session_id,
        source_type=result.source_type, file_name=result.file_name,
        total_rows=result.total_rows, accepted_rows=result.accepted_rows,
        inserted_rows=result.inserted_rows, dedup_rows=result.dedup_rows,
        rejected_rows=result.rejected_rows, status=result.status,
        error_summary=result.error_summary,
    )


@router.post(
    "/api/v1/sessions/{session_id}/imports/preview",
    response_model=dict,
    status_code=200,
    summary="只读预览（解析不入库、无副作用）",
    description=(
        "先预览再导入：返回总行数、时间跨度、错误码/详情。"
        "不落库、不建批次、不消耗存储。"
    ),
)
async def import_preview(
    session_id: str = Path(...),
    file: UploadFile = File(...),
    service: ImportAppService = Depends(_get_service),
):
    # session 存在性校验（虽然 preview 不落库，但还是校验一下防滥用）
    if service._session.get(session_id) is None:
        raise AppError("SESSION_NOT_FOUND", "场次不存在", status_code=404, stage="query")
    file_bytes = await file.read()
    result: PreviewResult = service.parse_preview(
        file_bytes=file_bytes,
        file_name=file.filename,
        content_type=file.content_type,
    )
    return {
        "file_name": result.file_name,
        "source_type": result.source_type,
        "source_file_ext": result.source_file_ext,
        "total_rows": result.total_rows,
        "accepted_rows": result.accepted_rows,
        "rejected_rows": result.rejected_rows,
        "min_occurred_at": result.min_occurred_at,
        "max_occurred_at": result.max_occurred_at,
        "error_code": result.error_code,
        "error_detail": result.error_detail,
    }


@router.get("/api/v1/sessions/{session_id}/imports", response_model=list[BatchResponse])
def list_batches(
    session_id: str = Path(...),
    limit: int = Query(default=50, ge=1, le=200),
    service: ImportAppService = Depends(_get_service),
):
    try:
        batches = service.list_batches(session_id, limit=limit)
    except SessionNotFoundError:
        raise AppError("SESSION_NOT_FOUND", "场次不存在", status_code=404, stage="query")
    return [
        BatchResponse(
            batch_id=b.batch_id, session_id=b.session_id,
            source_type=b.source_type, file_name=b.file_name,
            total_rows=b.total_rows, accepted_rows=b.accepted_rows,
            rejected_rows=b.rejected_rows, dedup_rows=b.dedup_rows,
            status=b.status, error_summary=b.error_summary,
            imported_at=b.imported_at,
        )
        for b in batches
    ]


@router.get("/api/v1/imports/{batch_id}", response_model=dict)
def get_batch(
    batch_id: str = Path(...),
    include_rejections: bool = Query(default=True),
    service: ImportAppService = Depends(_get_service),
):
    b = service.get_batch(batch_id)
    if b is None:
        raise AppError("BATCH_NOT_FOUND", "导入批次不存在", status_code=404, stage="query")
    payload: dict = {
        "batch_id": b.batch_id,
        "session_id": b.session_id,
        "source_type": b.source_type,
        "file_name": b.file_name,
        "total_rows": b.total_rows,
        "accepted_rows": b.accepted_rows,
        "rejected_rows": b.rejected_rows,
        "dedup_rows": b.dedup_rows,
        "status": b.status,
        "error_summary": b.error_summary,
        "imported_at": b.imported_at,
    }
    if include_rejections and b.rejected_rows > 0:
        payload["rejections"] = service.get_rejections(batch_id)
    return payload
