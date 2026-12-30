"""DEV-16 报告 REST 端点。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from typing import Literal

from liveinsight.domain.run_state import RunStatus, RunErrorKind


router = APIRouter(prefix="/api/v1/reports", tags=["reports"])


class ReportFileView(BaseModel):
    report_id: str
    run_id: str
    format: str
    file_path: str
    file_sha256: str
    created_at: float
    snapshot_id: str | None = None
    data_source_type: str = "db_only"


class ReportExportRequest(BaseModel):
    force: bool = False


def get_report_service(request: Request):
    svc = getattr(request.app.state, "report_service", None)
    if svc is None:
        raise HTTPException(status_code=503, detail="report_service 未初始化")
    return svc


@router.post("/{run_id}/export", response_model=ReportFileView)
def export_report(
    run_id: str,
    format: Literal["html", "markdown", "pdf", "pptx"] = "html",
    req: ReportExportRequest | None = None,
    svc=Depends(get_report_service),
):
    try:
        record = svc.export_report(run_id, format, force=(req.force if req else False))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=500, detail=str(e))
    return record


@router.get("/{run_id}", response_model=list[ReportFileView])
def list_reports(run_id: str, svc=Depends(get_report_service)):
    return svc.list_reports(run_id)


@router.get("/{report_id}/download")
def download_report(report_id: str, svc=Depends(get_report_service)):
    report = svc.get_report(report_id)
    if report is None:
        raise HTTPException(status_code=404, detail="报告不存在")
    file_path = report.get("file_path")
    if not file_path:
        raise HTTPException(status_code=404, detail="报告文件路径缺失")
    import os
    if not os.path.isfile(file_path):
        raise HTTPException(status_code=404, detail="报告文件不存在")
    # 按格式选 content_type（PDF/PPT 是二进制格式，下载时浏览器会触发"另存为"）
    fmt = report.get("format", "html")
    _CT_MAP: dict[str, str] = {
        "html": "text/html; charset=utf-8",
        "markdown": "text/markdown; charset=utf-8",
        "pdf": "application/pdf",
        "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    }
    content_type = _CT_MAP.get(fmt, "application/octet-stream")
    filename = os.path.basename(file_path)
    return FileResponse(
        path=file_path,
        media_type=content_type,
        filename=filename,
    )


@router.delete("/{report_id}")
def delete_report(report_id: str, svc=Depends(get_report_service)):
    ok = svc.delete_report(report_id)
    if not ok:
        raise HTTPException(status_code=404, detail="报告不存在")
    return {"deleted": True, "report_id": report_id}
