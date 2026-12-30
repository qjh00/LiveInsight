"""DEV-34 RAG 历史结论检索 REST 端点。

两个端点：
  GET /api/v1/rag/retrieve  → 手动触发历史结论检索（同房间限定）
  GET /api/v1/rag/status/{session_id}  → 查看某场次的历史上下文检索状态

安全：GET 端点自动放行（SecurityMiddleware 只拦 POST/PUT/PATCH/DELETE）。
检索是纯本地操作，零模型调用，不产生 API 开销。
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel


router = APIRouter(tags=["rag"])


# 模块级服务引用（由 app.py 装配后注入）
_service = None


def set_rag_service(svc) -> None:
    """应用工厂注入服务实例。"""
    global _service
    _service = svc


def _get_svc(request: Request):
    svc = _service or getattr(request.app.state, "rag_service", None)
    if svc is None:
        raise HTTPException(status_code=503, detail="rag_service 未初始化")
    return svc


# ============================================================
# DTO
# ============================================================

class RAGItemDTO(BaseModel):
    """单条检索结果（响应 DTO）。"""
    session_id: str
    room_id: str
    theme_label: str
    summary: str
    evidence_count: int
    run_id: str
    bm25_score: float
    jaccard_score: float


class RAGRetrieveResponse(BaseModel):
    """检索响应。"""
    items: list[RAGItemDTO]
    total_history_sessions: int
    retrieval_latency_ms: float
    query_used: str


class RAGStatusResponse(BaseModel):
    """状态响应（简单版，仅返回该房间是否有历史分析）。"""
    session_id: str
    has_history: bool
    history_count: int


# ============================================================
# 端点
# ============================================================

@router.get("/api/v1/rag/retrieve", response_model=RAGRetrieveResponse)
def rag_retrieve(
    session_id: str = Query(..., description="当前场次 ID"),
    query: str | None = Query(None, description="查询文本（空时自动提取）"),
    request: Request = None,
):
    """手动触发历史结论检索（同房间限定）。"""
    svc = _get_svc(request)
    try:
        ctx = svc.retrieve(current_session_id=session_id, query=query)
    except Exception as e:
        if "不存在" in str(e):
            raise HTTPException(status_code=404, detail=str(e))
        raise HTTPException(status_code=500, detail=str(e))

    items_dto = [
        RAGItemDTO(
            session_id=i.session_id,
            room_id=i.room_id,
            theme_label=i.theme_label,
            summary=i.summary,
            evidence_count=i.evidence_count,
            run_id=i.run_id,
            bm25_score=i.bm25_score,
            jaccard_score=i.jaccard_score,
        )
        for i in ctx.items
    ]

    return RAGRetrieveResponse(
        items=items_dto,
        total_history_sessions=ctx.total_history_sessions,
        retrieval_latency_ms=ctx.retrieval_latency_ms,
        query_used=query or "",
    )
