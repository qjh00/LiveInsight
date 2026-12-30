"""DEV-48：录屏评论提取可视化页面 + RapidOCR 本地识别 + 预览确认接口。

端点：
  GET  /s/{session_id}/video-import           普通浏览器可打开的本地只读页面（内嵌启动令牌）
  POST /s/{session_id}/video-import/preview   上传视频并识别候选评论（不写库）
  POST /s/{session_id}/video-import/confirm   仅导入预览中人工选中的评论
"""
from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from liveinsight.api.deps import require_boot_token

router = APIRouter()

_MAX_VIDEO_SIZE = 500 * 1024 * 1024   # DEV-48：500MB
_MAX_VIDEO_SEC = 10 * 60              # DEV-48：10 分钟
_ALLOWED_EXTS = {".mp4", ".mov", ".flv", ".mkv", ".webm"}
_PREVIEW_ID_RE = re.compile(r"^pv_[0-9a-f]{12}$")
_PREVIEW_TTL_SEC = 3600


class VideoConfirmRequest(BaseModel):
    preview_id: str
    selected_indices: list[int] | None = None


def _make_ocr_adapter():
    """便于测试注入；生产默认使用本地 RapidOCR。"""
    from liveinsight.adapters.extractor.rapidocr_adapter import RapidOCRAdapter
    return RapidOCRAdapter()


def _preview_dir(request: Request) -> Path:
    path = Path(request.app.state.settings.data_dir) / "uploads" / "video_previews"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _cleanup_expired_previews(directory: Path, now: float | None = None) -> None:
    now = time.time() if now is None else now
    try:
        for p in directory.glob("pv_*.json"):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                created = float(data.get("created_at", 0))
            except Exception:
                created = 0.0
            if created <= 0 or now - created > _PREVIEW_TTL_SEC:
                p.unlink(missing_ok=True)
    except Exception:
        pass


def _preview_path(request: Request, preview_id: str) -> Path | None:
    if not isinstance(preview_id, str) or not _PREVIEW_ID_RE.fullmatch(preview_id):
        return None
    return _preview_dir(request) / f"{preview_id}.json"


def _save_preview(request: Request, payload: dict) -> None:
    directory = _preview_dir(request)
    _cleanup_expired_previews(directory)
    path = directory / f"{payload['preview_id']}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _load_preview(request: Request, preview_id: str) -> dict | None:
    path = _preview_path(request, preview_id)
    if path is None or not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        path.unlink(missing_ok=True)
        return None
    created = float(data.get("created_at", 0))
    if created <= 0 or time.time() - created > _PREVIEW_TTL_SEC:
        path.unlink(missing_ok=True)
        return None
    return data


def _delete_preview(request: Request, preview_id: str) -> None:
    path = _preview_path(request, preview_id)
    if path is not None:
        path.unlink(missing_ok=True)


def _parse_start_time(raw: object) -> float:
    """接受 epoch 秒数值或本地日期时间字符串（YYYY-MM-DDTHH:MM[:SS]）；空值取当前时间。"""
    if raw is None:
        return time.time()
    text = str(raw).strip()
    if not text:
        return time.time()
    try:
        return float(text)
    except (TypeError, ValueError):
        pass
    normalized = text.replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return time.mktime(time.strptime(normalized, fmt))
        except ValueError:
            continue
    raise ValueError(f"无法解析开始时间: {text}")


def _check_session(request: Request, session_id: str) -> bool:
    from liveinsight.adapters.db.repositories import SqlSessionRepository
    return SqlSessionRepository(request.app.state.engine).get(session_id) is not None


@router.get("/s/{session_id}/video-import", response_class=HTMLResponse)
async def video_import_page(
    session_id: str,
    request: Request,
):
    """渲染可视化录屏提取页面（与 /data 同为本地只读页面；写接口仍校验令牌）。"""
    templates = request.app.state.templates
    if templates is None:
        raise HTTPException(status_code=501, detail="模板未启用（缺少 jinja2 依赖）")
    if not _check_session(request, session_id):
        raise HTTPException(status_code=404, detail="场次不存在")
    return templates.TemplateResponse(
        request,
        "sessions/video_import.html",
        {
            "request": request,
            "session_id": session_id,
            "token": request.app.state.boot_token,
            "now_ts": int(time.time()),
            "max_size_mb": _MAX_VIDEO_SIZE // (1024 * 1024),
            "max_duration_min": _MAX_VIDEO_SEC // 60,
        },
    )


@router.post("/s/{session_id}/video-import/preview")
async def video_import_preview(
    session_id: str,
    request: Request,
    video: UploadFile = File(...),
    start_time: str = Form(default=""),
    region_x: int = Form(default=0),
    region_y: int = Form(default=0),
    region_w: int = Form(default=0),
    region_h: int = Form(default=0),
    target_fps: float = Form(default=2.0),
    _=Depends(require_boot_token),
):
    """上传并识别候选评论，返回预览（不创建批次、不写入评论）。"""
    if not _check_session(request, session_id):
        return JSONResponse(
            {"code": "SESSION_NOT_FOUND", "message": "场次不存在"}, status_code=404,
        )

    orig_name = Path(video.filename or "recording.mp4").name
    ext = Path(orig_name).suffix.lower()
    if ext not in _ALLOWED_EXTS:
        return JSONResponse(
            {"code": "VIDEO_FORMAT_INVALID",
             "message": f"不支持的格式 {ext or '(无扩展名)'}，仅支持 {', '.join(sorted(_ALLOWED_EXTS))}"},
            status_code=400,
        )

    try:
        start_ts = _parse_start_time(start_time)
    except ValueError as exc:
        return JSONResponse(
            {"code": "START_TIME_INVALID", "message": str(exc)}, status_code=400,
        )

    temp_dir = Path(request.app.state.settings.data_dir) / "uploads"
    temp_dir.mkdir(parents=True, exist_ok=True)
    temp_path = temp_dir / f"vid_{uuid.uuid4().hex[:12]}{ext}"

    try:
        # 1) 分块写入临时文件，避免把大视频一次性读入内存
        size = 0
        try:
            with temp_path.open("wb") as out:
                while True:
                    chunk = await video.read(1024 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > _MAX_VIDEO_SIZE:
                        return JSONResponse(
                            {"code": "VIDEO_TOO_LARGE",
                             "message": f"文件超过 {_MAX_VIDEO_SIZE // (1024 * 1024)}MB 上限"},
                            status_code=413,
                        )
                    out.write(chunk)
        finally:
            await video.close()

        # 2) 校验可打开与时长
        try:
            import cv2
        except ImportError:
            return JSONResponse(
                {"code": "VIDEO_IMPORT_FAILED",
                 "message": "视频处理依赖 OpenCV 未安装，请执行 pip install opencv-python"},
                status_code=503,
            )
        cap = cv2.VideoCapture(str(temp_path))
        if not cap.isOpened():
            return JSONResponse(
                {"code": "VIDEO_NOT_OPENABLE", "message": "OpenCV 无法打开视频，请检查文件是否损坏或编码是否支持"},
                status_code=400,
            )
        try:
            fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
            total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
            duration_sec = total_frames / fps if fps > 0 else 0.0
            width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
            height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        finally:
            cap.release()

        if duration_sec > _MAX_VIDEO_SEC:
            return JSONResponse(
                {"code": "VIDEO_TOO_LONG",
                 "message": f"视频时长 {duration_sec / 60:.1f} 分钟超过上限 {_MAX_VIDEO_SEC // 60} 分钟"},
                status_code=400,
            )

        # 3) 归一化区域：未提供 w/h 时按整屏识别
        if region_w <= 0 or region_h <= 0:
            region_x, region_y = 0, 0
            region_w = width or 100000
            region_h = height or 100000
        elif width > 0 and height > 0:
            from liveinsight.ports.video_extractor import Region
            r = Region(x=region_x, y=region_y, w=region_w, h=region_h).clamp(height, width)
            region_x, region_y, region_w, region_h = r.x, r.y, r.w, r.h

        target_fps = max(0.5, min(10.0, float(target_fps or 2.0)))

        # 4) 组装服务并执行预览
        from liveinsight.adapters.db.repositories import (
            SqlCommentRepository,
            SqlImportBatchRepository,
            SqlSessionRepository,
        )
        from liveinsight.adapters.extractor.frame_extractor import OpenCVFrameExtractor
        from liveinsight.adapters.extractor.region_detector import ManualRegionDetector
        from liveinsight.application.video_import import VideoImportService

        try:
            ocr = _make_ocr_adapter()
        except Exception as exc:  # noqa: BLE001
            return JSONResponse(
                {"code": "OCR_UNAVAILABLE", "message": f"本地 OCR 不可用：{exc}"},
                status_code=503,
            )

        engine = request.app.state.engine
        svc = VideoImportService(
            frame_extractor=OpenCVFrameExtractor(),
            region_detector=ManualRegionDetector(x=region_x, y=region_y, w=region_w, h=region_h),
            ocr=ocr,
            comment_repo=SqlCommentRepository(engine),
            session_repo=SqlSessionRepository(engine),
            batch_repo=SqlImportBatchRepository(engine),
        )
        try:
            preview = svc.preview_video(
                session_id=session_id,
                video_path=str(temp_path),
                video_start_time=start_ts,
                target_fps=target_fps,
            )
        except ValueError as exc:
            return JSONResponse(
                {"code": "VIDEO_IMPORT_FAILED", "message": str(exc)}, status_code=400,
            )
        except Exception as exc:  # noqa: BLE001
            return JSONResponse(
                {"code": "VIDEO_IMPORT_FAILED", "message": f"录屏识别失败：{exc}"}, status_code=400,
            )

        preview_id = f"pv_{uuid.uuid4().hex[:12]}"
        _save_preview(request, {
            "preview_id": preview_id,
            "session_id": session_id,
            "created_at": time.time(),
            "video_start_time": start_ts,
            "file_name": orig_name,
            "items": preview.items,
            "kept_count": preview.kept_count,
            "filtered_item_count": preview.filtered_item_count,
            "debug_frames": preview.debug_frames,
        })

        return {
            "code": "OK",
            "session_id": session_id,
            "preview_id": preview_id,
            "items": preview.items,
            # DEV-50：candidate_count 只数正常候选；过滤恢复项见 filtered_item_count
            "candidate_count": preview.kept_count,
            "kept_count": preview.kept_count,
            "filtered_item_count": preview.filtered_item_count,
            "total_frames": preview.total_frames,
            "ocr_success_frames": preview.ocr_success_frames,
            "ocr_empty_frames": preview.ocr_empty_frames,
            "raw_text_count": preview.raw_text_count,
            "dedup_removed": preview.dedup_removed,
            "badge_filtered_count": preview.badge_filtered_count,
            "ui_filtered_count": preview.ui_filtered_count,
            "filtered_count": preview.badge_filtered_count + preview.ui_filtered_count,
            "merged_line_count": preview.merged_line_count,
            "comment_count_before_dedup": preview.comment_count_before_dedup,
            "duration_sec": round(duration_sec, 1),
            "warnings": [
                "识别结果可能存在误差，请先核对预览并勾选需要的评论再导入；本页识别在本机 RapidOCR 完成，不上传外部识别服务。",
            ],
        }
    finally:
        temp_path.unlink(missing_ok=True)


@router.post("/s/{session_id}/video-import/confirm")
async def video_import_confirm(
    session_id: str,
    payload: VideoConfirmRequest,
    request: Request,
    _=Depends(require_boot_token),
):
    """把预览中人工选中的评论导入当前场次。"""
    if not _check_session(request, session_id):
        return JSONResponse(
            {"code": "SESSION_NOT_FOUND", "message": "场次不存在"}, status_code=404,
        )
    preview = _load_preview(request, payload.preview_id)
    if preview is None or preview.get("session_id") != session_id:
        return JSONResponse(
            {"code": "PREVIEW_NOT_FOUND",
             "message": "预览不存在、已过期或已导入，请重新提取视频"},
            status_code=404,
        )
    items = preview.get("items") or []
    indices = payload.selected_indices if payload.selected_indices is not None else list(range(len(items)))
    if not indices:
        return JSONResponse(
            {"code": "NO_COMMENTS_SELECTED", "message": "请至少勾选一条评论再确认导入"},
            status_code=400,
        )
    selected: list[dict] = []
    seen: set[int] = set()
    for idx in sorted(indices):
        if not isinstance(idx, int) or isinstance(idx, bool) or idx < 0 or idx >= len(items):
            return JSONResponse(
                {"code": "INVALID_SELECTION", "message": f"选中的评论序号无效：{idx}"},
                status_code=400,
            )
        if idx in seen:
            continue
        seen.add(idx)
        selected.append(items[idx])
    if not selected:
        return JSONResponse(
            {"code": "NO_COMMENTS_SELECTED", "message": "请至少勾选一条评论再确认导入"},
            status_code=400,
        )

    from liveinsight.adapters.db.repositories import (
        SqlCommentRepository,
        SqlImportBatchRepository,
        SqlSessionRepository,
    )
    from liveinsight.application.video_import import VideoImportService

    engine = request.app.state.engine
    svc = VideoImportService(
        frame_extractor=None,
        region_detector=None,
        ocr=None,
        comment_repo=SqlCommentRepository(engine),
        session_repo=SqlSessionRepository(engine),
        batch_repo=SqlImportBatchRepository(engine),
    )
    try:
        result = svc.confirm_preview(
            session_id=session_id,
            items=selected,
            file_name=preview.get("file_name") or "recording.mp4",
        )
    except Exception as exc:  # noqa: BLE001
        return JSONResponse(
            {"code": "VIDEO_IMPORT_FAILED", "message": f"导入失败：{exc}"},
            status_code=400,
        )
    _delete_preview(request, payload.preview_id)
    return {
        "code": "OK",
        "session_id": session_id,
        "batch_id": result.batch_id,
        "selected_count": len(selected),
        "imported_count": result.final_count,
        "dedup_removed": result.dedup_removed,
        "source_type": result.source_type,
    }
