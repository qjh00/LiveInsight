"""真实采集路由层（FR-COL-001 合规占位版）。

4 个端点：
  POST   /api/v1/collections/{session_id}/start                    —— 启动采集（令牌 + 合规开关双重拦截）
  POST   /api/v1/collections/{session_id}/{collector_id}/stop      —— 停止采集（令牌 + 合规开关双重拦截）
  GET    /api/v1/collections/{session_id}                          —— 该场次的采集历史（批次+空档汇总）
  GET    /api/v1/collections/{collector_id}                         —— 单个采集实例详情（实时状态+空档明细）

所有端点共享 CollectionAppService 实例（通过 app.state 注入）。
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from liveinsight.domain.collection_target import CollectionTargetError
from liveinsight.errors import AppError


router = APIRouter(prefix="/api/v1/collections", tags=["真实采集"])

# ================================================================== 全局概览（新增）

@router.get("/overview")
async def get_collections_overview(request: Request):
    """全局采集概览（跨所有 Session）：活跃采集列表 + Pool 状态。只读放行。

    前端「采集中直播间概览」面板数据源。
    """
    svc = _svc(request)
    pool_info = svc.pool_overview()
    active_list = svc.list_active_collections()
    return {
        "pool": pool_info,
        "collections": active_list,
    }


@router.get("/pool")
async def get_pool_status(request: Request):
    """Pool 级别状态（极简版：活跃数 / 上限 / 合规开关 / provider）。只读放行。"""
    svc = _svc(request)
    return svc.pool_overview()


# ================================================================== 单采集实例

def _svc(request: Request):
    """从 app.state 获取 CollectionAppService 实例。"""
    svc = request.app.state.collection_app
    if svc is None:
        raise AppError("COLLECTION_SVC_UNAVAILABLE", "采集服务未装配", status_code=503)
    return svc


def _check_gate(request: Request) -> None:
    """合规开关拦截：关闭时所有写端点返回 403 COLLECTION_DISABLED。"""
    enabled = getattr(request.app.state, "collection_enabled", False)
    if not enabled:
        raise AppError(
            "COLLECTION_DISABLED",
            "真实采集合规开关未开启（LIVEINSIGHT_ALLOW_REAL_COLLECTION=false）",
            status_code=403,
        )


async def _extract_room_url(request: Request) -> str | None:
    """读取可选 room_url：非空表单字段优先，其次非空查询参数（空串视为未填）。"""
    ctype = (request.headers.get("content-type") or "").lower()
    if ctype.startswith("application/x-www-form-urlencoded") or ctype.startswith("multipart/form-data"):
        form = await request.form()
        val = form.get("room_url")
        if isinstance(val, str) and val != "":
            return val
    q = request.query_params.get("room_url")
    if isinstance(q, str) and q != "":
        return q
    return None


@router.post("/{session_id}/start")
async def start_collection(session_id: str, request: Request):
    """启动采集（真实/演示由采集器池模式决定）。合规开关 + 令牌双重拦截。"""
    _check_gate(request)
    svc = _svc(request)
    room_url = await _extract_room_url(request)
    try:
        handle = svc.start_collection(session_id, room_url=room_url)
    except PermissionError:
        raise AppError("COLLECTION_DISABLED", "合规开关未开启", status_code=403)
    except CollectionTargetError as e:
        raise AppError(
            e.code,
            e.message,
            stage="validation",
            next_action="请修正直播间地址或改用上传评论文件",
            status_code=400,
        )
    except ValueError as e:
        if "SESSION_NOT_FOUND" in str(e):
            raise AppError("SESSION_NOT_FOUND", str(e), status_code=404)
        raise
    except RuntimeError as e:
        if "COLLECTION_START_FAILED" in str(e):
            raise AppError(
                "COLLECTION_START_FAILED",
                "启动采集前保存场次地址失败，请稍后重试",
                stage="collection",
                next_action="请稍后重试",
                status_code=500,
            )
        raise
    return JSONResponse(
        content={
            "collector_id": handle.collector_id,
            "batch_id": handle.batch_id,
            "session_id": session_id,
        },
        status_code=201,
    )


@router.post("/{session_id}/{collector_id}/stop")
async def stop_collection(session_id: str, collector_id: str, request: Request):
    """停止指定采集实例 + 自动触发热词/情绪分析（可配置开关）。

    分析失败不影响 stop 主流程——错误信息塞进 response 里 `insight` 字段。
    """
    _check_gate(request)
    svc = _svc(request)
    summary = svc.stop_collection(collector_id)

    # 自动分析（默认开启；用 settings 可关闭）
    settings = request.app.state.settings
    auto_analyze = getattr(settings, "auto_analyze_on_collect_stop", True)
    summary["insight"] = {"skipped": not auto_analyze}

    if auto_analyze:
        sent_svc = getattr(request.app.state, "sentiment_app", None)
        if sent_svc is not None:
            try:
                insight = sent_svc.analyze_session(session_id)
                summary["insight"] = {
                    "hotword_count": len(insight["hotwords"]),
                    "has_sentiment": insight["insight"] is not None,
                    "errors": insight["errors"],
                }
            except Exception as e:
                summary["insight"] = {"errors": [f"top_level: {e}"]}

    return summary


@router.get("/{collector_id}")
async def get_collector_status(collector_id: str, request: Request):
    """查询单个采集实例状态（FakeCollector 状态 + 批次信息 + 空档摘要）。只读放行。"""
    svc = _svc(request)
    return svc.status_collection(collector_id)


@router.get("/session/{session_id}")
async def list_session_collections(session_id: str, request: Request):
    """查询该场次的所有采集批次（ImportBatch source_type=live_comment）。只读放行。"""
    svc = _svc(request)
    batches = svc.list_by_session(session_id)
    gaps = svc.list_gaps_by_session(session_id)
    return {
        "session_id": session_id,
        "batches": [
            {
                "batch_id": b.batch_id,
                "status": b.status,
                "accepted_rows": b.accepted_rows,
                "dedup_rows": b.dedup_rows,
                "imported_at": b.imported_at,
            }
            for b in batches
        ],
        "total_gaps": len(gaps),
        "open_gaps": sum(1 for g in gaps if g["ended_at"] is None),
    }
