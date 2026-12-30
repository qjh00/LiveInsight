"""实时雷达 API 路由（FR-RT-001）。

3 个端点：
  POST   /api/v1/radar/{session_id}/toggle         — 开关雷达（令牌 + 合规开关双重拦截）
  GET    /api/v1/radar/{session_id}/current         — 当前快照（只读放行）
  GET    /api/v1/radar/{session_id}/history         — 历史快照列表（只读放行，分页）

与 routes_collection.py 同风格：
  - 合规开关 LIVEINSIGHT_ALLOW_REAL_COLLECTION=false 时，toggle 端点返回 403
  - 雷达依赖真实采集数据（comments 表），所以 toggle 和 collection 共用合规开关
"""
from __future__ import annotations

import threading
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from liveinsight.errors import AppError


router = APIRouter(prefix="/api/v1/radar", tags=["实时雷达"])


# -------------------------------------------------- 后台轮询线程（进程内单例）

class _RadarPoller:
    """进程内后台轮询器：每秒扫 active Sessions，到刷新间隔就 poll_once。"""

    def __init__(self) -> None:
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._service: Any = None  # RadarService（app 启动后注入）
        self._collection: Any = None  # CollectionAppService（检查 collecting 状态）
        self._engine: Any = None  # SQLAlchemy Engine（SessionRepository / CommentRepository 构造）

        # 记录每个 session 上次 poll 时间：{session_id: last_poll_ts}
        self._last_poll: dict[str, float] = {}

    def configure(self, *, service: Any, collection_app: Any, engine: Any) -> None:
        self._service = service
        self._collection = collection_app
        self._engine = engine

    def start(self) -> None:
        """启动后台线程（app startup 时调用一次）。"""
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="radar-poller")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception:
                # 后台线程不应该因为异常崩溃
                pass
            # 每秒一次（间隔到了才会真的 poll）
            self._stop.wait(timeout=1.0)

    def _tick(self) -> None:
        svc = self._service
        if svc is None:
            return

        now = time.time()
        active_ids = list(svc._active.keys())

        for sid in active_ids:
            cfg = svc._active.get(sid)
            if cfg is None:
                continue

            interval = 15  # 秒（硬编码默认；settings 注入后可配置）
            window_s = cfg.get("window_seconds", 300)
            llm = cfg.get("llm_enabled", False)

            last = self._last_poll.get(sid, 0)
            if now - last < interval:
                continue

            # 检查 Session 是否 collecting
            is_collecting = self._check_collecting(sid)
            if not is_collecting:
                # 非 collecting 时自动停雷达（BR-RT-001）
                svc.stop_radar(sid)
                self._last_poll.pop(sid, None)
                continue

            # 执行 poll_once（异常捕获，不影响其他 session）
            try:
                svc.poll_once(
                    sid,
                    window_seconds=window_s,
                    llm_enabled=llm,
                    session_is_collecting=True,
                )
            except Exception:
                pass

            self._last_poll[sid] = now

    def _check_collecting(self, session_id: str) -> bool:
        """检查某 session 是否有正在 collecting 的采集实例。"""
        col = self._collection
        if col is None:
            return False
        try:
            instances = col.list_by_session(session_id)
            # 简化：只要有任何 batch 是 processing 状态就算 collecting
            for b in instances:
                status = getattr(b, "status", None) or (b.get("status") if isinstance(b, dict) else None)
                if status == "processing":
                    return True
        except Exception:
            pass
        return False


# 模块级单例：app startup 时 configure + start
poller = _RadarPoller()


# -------------------------------------------------- 端点辅助

def _svc(request: Request):
    svc = getattr(request.app.state, "radar_service", None)
    if svc is None:
        raise AppError("RADAR_SVC_UNAVAILABLE", "雷达服务未装配", status_code=503)
    return svc


def _check_gate(request: Request) -> None:
    """合规开关拦截：toggle 端点共用 collection 的合规开关。"""
    enabled = getattr(request.app.state, "collection_enabled", False)
    if not enabled:
        raise AppError(
            "RADAR_DISABLED",
            "实时雷达合规开关未开启（LIVEINSIGHT_ALLOW_REAL_COLLECTION=false）",
            status_code=403,
        )


# -------------------------------------------------- 端点

@router.post("/{session_id}/toggle")
async def toggle_radar(
    session_id: str,
    request: Request,
    window_seconds: int = Query(default=300, ge=60, le=1800, description="滑动窗口秒数（60~1800）"),
    llm_enabled: bool = Query(default=False, description="是否开启 LLM 情绪总结（默认关闭）"),
):
    """开关某 Session 的实时雷达（令牌 + 合规开关双重拦截）。

    行为：
      - 当前 inactive → active（start_radar）
      - 当前 active → inactive（stop_radar + 保留快照供查看）
    """
    _check_gate(request)
    svc = _svc(request)

    if svc.is_active(session_id):
        svc.stop_radar(session_id)
        return JSONResponse({"session_id": session_id, "active": False, "action": "stopped"})
    else:
        try:
            cfg = svc.start_radar(session_id, window_seconds=window_seconds, llm_enabled=llm_enabled)
        except ValueError as e:
            if "SESSION_NOT_FOUND" in str(e):
                raise AppError("SESSION_NOT_FOUND", str(e), status_code=404)
            raise
        return JSONResponse({
            "session_id": session_id,
            "active": True,
            "action": "started",
            "config": cfg,
        }, status_code=201)


@router.get("/{session_id}/current")
async def get_current_snapshot(session_id: str, request: Request):
    """取某 Session 最新雷达快照（只读放行）。"""
    svc = _svc(request)
    row = svc._radar.get_current(session_id)
    if row is None:
        return JSONResponse({
            "session_id": session_id,
            "active": svc.is_active(session_id),
            "current": None,
        })
    # 返回结构（带热词反序列化）
    return JSONResponse({
        "session_id": session_id,
        "active": svc.is_active(session_id),
        "current": _serialize(row),
    })


@router.get("/{session_id}/history")
async def list_history(
    session_id: str,
    request: Request,
    limit: int = Query(default=30, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    """取某 Session 雷达历史快照列表（只读放行）。"""
    svc = _svc(request)
    rows = svc._radar.list_by_session(session_id, limit=limit, offset=offset)
    return JSONResponse({
        "session_id": session_id,
        "active": svc.is_active(session_id),
        "total": len(rows),
        "snapshots": [_serialize(r) for r in rows],
    })


def _serialize(row: dict) -> dict:
    """快照行 → API 响应（反序列化 hotwords_json）。"""
    import json
    result = {
        "snapshot_id": row["snapshot_id"],
        "window_start": row["window_start"],
        "window_end": row["window_end"],
        "comment_count": row["comment_count"],
        "hotwords": SqlRadarSnapshotRepository_parse(row["hotwords_json"]),
        "sentiment_score": row.get("sentiment_score"),
        "sentiment_label": row.get("sentiment_label"),
        "sentiment_summary": row.get("sentiment_summary"),
        "llm_error": row.get("llm_error"),
        "created_at": row["created_at"],
    }
    return result


# ---------------------------------------------------------------- 导入放在模块末尾避免循环
from liveinsight.adapters.db.repositories_radar import SqlRadarSnapshotRepository as _RR  # noqa: E402

def SqlRadarSnapshotRepository_parse(raw: str) -> list[dict]:
    return _RR.parse_hotwords({"hotwords_json": raw})
