"""Mock 数据加载应用服务（DEV-06）。

**幂等保证**：固定 room_id="room_mock_demo" + source_type="mock" 只加载一次。
重复调用 POST /api/v1/demo/load 返回同一 session_id（批次可能增加但 comments 总数不变）。
不读取旧项目数据、不调用模型、不访问网络。
"""
from __future__ import annotations

from dataclasses import dataclass

from liveinsight.adapters.mock_source import MOCK_DEMO_BASE_TIME, MOCK_ROOM_ID, mock_csv_bytes, mock_metadata


# session 命名常量（前端展示 + 幂等判断锚点）
MOCK_PLATFORM = "douyin"
MOCK_SESSION_NAME = "演示场次 · LiveInsight Mock Data"
MOCK_SOURCE_TYPE = "mock"


@dataclass
class DemoLoadResult:
    """POST /demo/load 返回体（DTO，不暴露内部结构）。"""
    session_id: str
    batch_id: str
    total_rows: int
    accepted_rows: int
    inserted_rows: int
    dedup_rows: int
    rejected_rows: int
    status: str
    already_loaded: bool  # True = 幂等命中（之前已有同 room_id 的 mock 场次）


class DemoDataService:
    """编排：session 存在性检查 → 构造/找到 session → mock_csv_bytes → 走 ImportAppService。"""

    def __init__(self, session_app, import_app) -> None:
        self._sessions = session_app
        self._imports = import_app

    def load(self) -> DemoLoadResult:
        # 1. 幂等检查：按固定 mock room_id 查 session
        existing = self._find_mock_session()
        already_loaded = existing is not None

        if existing is None:
            session = self._sessions.create(
                name=MOCK_SESSION_NAME,
                platform=MOCK_PLATFORM,
                room_id=MOCK_ROOM_ID,
                note="自动加载的 Mock 演示数据（虚构内容，不含真实个人信息）",
            )
            session_id = session.session_id
        else:
            session_id = existing.session_id

        # 2. 构造 mock CSV bytes（零磁盘/零网络）
        #    固定 base_time：保证跨批去重键确定性一致（重复加载零插入的幂等承诺）
        csv_bytes, base_time, expected_count = mock_csv_bytes(base_time=MOCK_DEMO_BASE_TIME)

        # 3. 走 DEV-05 全链路（session → batch → comments → finish）
        result = self._imports.import_csv(
            session_id=session_id,
            file_bytes=csv_bytes,
            file_name="mock_demo_comments.csv",
            source_type=MOCK_SOURCE_TYPE,
        )

        return DemoLoadResult(
            session_id=session_id,
            batch_id=result.batch_id,
            total_rows=result.total_rows,
            accepted_rows=result.accepted_rows,
            inserted_rows=result.inserted_rows,
            dedup_rows=result.dedup_rows,
            rejected_rows=result.rejected_rows,
            status=result.status,
            already_loaded=already_loaded,
        )

    def status(self) -> dict:
        """GET /demo/status 返回。"""
        existing = self._find_mock_session()
        if existing is None:
            return {"loaded": False}
        batches = self._imports.list_batches(existing.session_id, limit=20)
        return {
            "loaded": True,
            "session_id": existing.session_id,
            "session_name": existing.name,
            "room_id": existing.room_id,
            "batches": [
                {
                    "batch_id": b.batch_id,
                    "source_type": b.source_type,
                    "status": b.status,
                    "accepted_rows": b.accepted_rows,
                    "dedup_rows": b.dedup_rows,
                    "rejected_rows": b.rejected_rows,
                    "imported_at": b.imported_at,
                }
                for b in batches
            ],
        }

    # ---------- 内部 ----------

    def _find_mock_session(self):
        """按 room_id="room_mock_demo" 定位已加载的 mock session。"""
        # SessionAppService 没有 find_by_room_id 方法——DEv-02 的 SessionRepository 也没有。
        # 简化：列出所有 session，找 room_id == MOCK_ROOM_ID 的那条。
        sessions = self._sessions.list(limit=100)
        for s in sessions:
            if s.room_id == MOCK_ROOM_ID:
                return s
        return None
