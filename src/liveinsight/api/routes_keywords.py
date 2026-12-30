"""T3: 关键词与轻量趋势 REST 端点（纯 GET，令牌放行）。

两个端点：
  GET /api/v1/keywords/{session_id}  → Top N 关键词 + coverage + 关联词
  GET /api/v1/trends/{session_id}    → 指定关键词的时间趋势（自动/手动分桶）

安全：GET 端点自动放行（SecurityMiddleware 只拦 POST/PUT/PATCH/DELETE）。
参数校验：Pydantic 自动做类型校验；业务边界（top_n ≤ 50 等）在应用层截断。
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request

from liveinsight.application.keywords import (
    KeywordsAppService,
    KeywordsResponse,
    TrendsResponse,
)
from liveinsight.application.sessions import resolve_session_ref


router = APIRouter(tags=["keywords"])


# 模块级服务引用（由 app.py 装配后通过 set_keywords_service 注入）
_service: KeywordsAppService | None = None


def set_keywords_service(svc: KeywordsAppService) -> None:
    """应用工厂注入服务实例（与其他路由模块同构）。"""
    global _service
    _service = svc


def _get_svc(request: Request) -> KeywordsAppService:
    svc = _service or getattr(request.app.state, "keywords_service", None)
    if svc is None:
        raise HTTPException(status_code=503, detail="keywords_service 未初始化")
    return svc


# ============================================================
# 关键词
# ============================================================

@router.get("/api/v1/keywords/{session_id}", response_model=KeywordsResponse)
def get_keywords(
    session_id: str,
    from_at: float | None = Query(None, description="起始时间（epoch 秒）"),
    to_at: float | None = Query(None, description="结束时间（epoch 秒，左闭右开）"),
    top_n: int = Query(20, ge=1, description="返回上限（应用层截断到 50）"),
    request: Request = None,
):
    """获取场次在指定时间范围内的 Top N 关键词。"""
    svc = _get_svc(request)

    # alias → 真实 session_id（可选：resolve_session_ref 不存在则直接透传）
    real_sid = _resolve_sid(session_id, request)

    try:
        return svc.get_keywords(
            session_id=real_sid, from_at=from_at, to_at=to_at, top_n=top_n,
        )
    except ValueError as e:
        if "场次不存在" in str(e):
            raise HTTPException(status_code=404, detail=str(e))
        raise


# ============================================================
# 趋势
# ============================================================

@router.get("/api/v1/trends/{session_id}", response_model=TrendsResponse)
def get_trends(
    session_id: str,
    from_at: float | None = Query(None, description="起始时间（epoch 秒）"),
    to_at: float | None = Query(None, description="结束时间（epoch 秒，左闭右开）"),
    keywords: str | None = Query(None, description="逗号分隔的关键词列表（最多 5 个）"),
    bucket_size: int | None = Query(None, ge=60, le=3600,
                                     description="分桶粒度（秒，60-3600，None 自动计算）"),
    request: Request = None,
):
    """获取指定关键词在时间范围内的分桶趋势。"""
    svc = _get_svc(request)
    real_sid = _resolve_sid(session_id, request)

    # 逗号分隔 → 列表
    kw_list: list[str] = []
    if keywords:
        kw_list = [k.strip() for k in keywords.split(",") if k.strip()]

    try:
        return svc.get_trends(
            session_id=real_sid,
            from_at=from_at,
            to_at=to_at,
            keywords=kw_list,
            bucket_size=bucket_size,
        )
    except ValueError as e:
        if "场次不存在" in str(e):
            raise HTTPException(status_code=404, detail=str(e))
        raise


# ============================================================
# 辅助：alias 解析（可选，不存在则原样返回）
# ============================================================

def _resolve_sid(session_id: str, request: Request) -> str:
    """尝试 alias → 真实 session_id 解析。

    resolve_session_ref 需要 session_repo，我们从 app.state 拿 session_service。
    如果 session_service 不存在（理论上不应发生），直接透传 session_id。
    """
    try:
        from liveinsight.adapters.db.repositories import SqlSessionRepository
        engine = getattr(request.app.state, "engine", None)
        if engine is None:
            return session_id
        session_repo = SqlSessionRepository(engine)
        # 先按真实 ID 查，查不到再按 alias 查
        sess = session_repo.get(session_id)
        if sess is not None:
            return sess.session_id
        # alias 查询
        sess = session_repo.get_by_alias(session_id)
        if sess is not None:
            return sess.session_id
    except Exception:
        pass
    return session_id
