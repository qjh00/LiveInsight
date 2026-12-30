"""Mock 演示数据加载 REST API（DEV-06）。

端点：
  POST   /api/v1/demo/load         一键加载演示数据（幂等，重复调用返回同一 session）
  GET    /api/v1/demo/status       查询当前 mock 场次状态（是否已加载 + 批次数 + 统计）

所有 mock 数据是硬编码的虚构值（src/liveinsight/adapters/mock_source.py），
不含真实个人信息，零磁盘读取、零网络访问。批次/评论 source_type 统一标注 "mock"。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request

router = APIRouter(tags=["demo"])


# ---------------- 依赖注入 ----------------

def _get_service(request: Request) -> "DemoDataService":
    from liveinsight.application.demo_data import DemoDataService
    from liveinsight.application.imports import ImportAppService
    from liveinsight.application.sessions import SessionAppService
    from liveinsight.adapters.db.repositories import (
        SqlCommentRepository,
        SqlImportBatchRepository,
        SqlImportRejectionRepository,
        SqlSessionRepository,
    )

    engine = request.app.state.engine
    return DemoDataService(
        session_app=SessionAppService(SqlSessionRepository(engine)),
        import_app=ImportAppService(
            session_repo=SqlSessionRepository(engine),
            batch_repo=SqlImportBatchRepository(engine),
            comment_repo=SqlCommentRepository(engine),
            rejection_repo=SqlImportRejectionRepository(engine),
        ),
    )


# ---------------- 端点 ----------------

@router.post(
    "/api/v1/demo/load",
    status_code=201,
    summary="一键加载 Mock 演示数据",
    description=(
        "从项目内置的虚构评论集加载一个演示场次。幂等：重复调用返回同一 session_id，"
        "重复导入会跨批 dedup（OR IGNORE），不产生新评论。批次和评论统一标注 source_type=mock。"
    ),
)
def load_demo(service=Depends(_get_service)):
    result = service.load()
    return {
        "ok": True,
        "session_id": result.session_id,
        "batch_id": result.batch_id,
        "already_loaded": result.already_loaded,
        "source_type": "mock",
        "total_rows": result.total_rows,
        "accepted_rows": result.accepted_rows,
        "inserted_rows": result.inserted_rows,
        "dedup_rows": result.dedup_rows,
        "rejected_rows": result.rejected_rows,
        "status": result.status,
    }


@router.get(
    "/api/v1/demo/status",
    summary="查询 Mock 场次状态",
    description="返回当前 mock 场次是否已加载，以及各批次的统计信息。读操作，不需要令牌。",
)
def demo_status(service=Depends(_get_service)):
    return service.status()
