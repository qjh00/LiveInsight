"""CollectionAppService：真实采集骨架的应用层编排。

FR-COL-001 合规占位版，当前只有 FakeCollector 实现。

职责：
- 合规开关检查（allow_real_collection）
- start_collection：创建 ImportBatch + 启动 FakeCollector
- stop_collection：停止采集 + 关闭空档 + finish 批次
- 状态查询 + 空档查询
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable

from liveinsight.domain.collection_target import (
    CollectionTargetError,
    MSG_PLATFORM_UNSUPPORTED,
    looks_like_room_address,
    normalize_room_target,
    resolve_room_target,
    supports_real_collection,
)
from liveinsight.domain.models import ImportBatch, InsertStats
from liveinsight.ports.live_collector import (
    CollectorStatus,
    GapType,
    LiveCollector,
    RecordingGap,
)
from liveinsight.adapters.collector.pool import CollectorPool


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


@dataclass
class CollectionHandle:
    """start_collection 返回值：collector_id + batch_id。"""

    collector_id: str
    batch_id: str


@dataclass
class CollectionState:
    """内存中维护的活跃采集实例运行时状态（线程安全）。"""

    collector_id: str
    session_id: str
    room_id: str
    batch_id: str
    platform: str  # collector 来自哪个 platform（bilibili/douyin/kuaishou）
    started_at: float
    total_comments: int = 0
    total_inserted: int = 0
    total_dedup: int = 0
    mode: str = "fake"  # 运行时采集器模式：playwright / fake（只读展示）


class CollectionAppService:
    """采集编排服务。

    依赖注入（全部通过构造函数注入，不全局单例）：
    - session_repo：SqlSessionRepository（查 session 存在性）
    - batch_repo：SqlImportBatchRepository（批次生命周期管理）
    - comment_repo：SqlCommentRepository（评论入库，复用现有去重链路）
    - gap_repo：SqlRecordingGapRepository（空档记录）
    - collector：LiveCollector 实现（当前 FakeCollector）
    - allow_real_collection：合规开关（启动时从 settings 读入）
    """

    def __init__(
        self,
        *,
        session_repo: Any,
        batch_repo: Any,
        comment_repo: Any,
        gap_repo: Any,
        pool: CollectorPool,
        allow_real_collection: bool = False,
        default_room_url: str = "",
    ) -> None:
        self._session = session_repo
        self._batch = batch_repo
        self._comment = comment_repo
        self._gap = gap_repo
        self._pool = pool
        self._allow = allow_real_collection
        self._default_room_url = default_room_url or ""
        self._active: dict[str, CollectionState] = {}  # collector_id → state
        self._cid_platform: dict[str, str] = {}  # collector_id → platform（独立映射，stop 后仍能定位）
        self._lock = __import__("threading").Lock()

    @property
    def collector_mode(self) -> str:
        """当前采集器池模式（只读）：playwright（真实）或 fake（演示）。"""
        provider = getattr(self._pool, "provider", "")
        value = getattr(provider, "value", provider)
        return "playwright" if str(value).lower() == "playwright" else "fake"

    def _collector_for(self, platform: str) -> LiveCollector:
        """按 platform 从 pool 取对应 collector（供 stop/status 调用）。"""
        return self._pool.get(platform)

    # ================================================================== 公开 API

    def start_collection(
        self,
        session_id: str,
        room_id: str | None = None,
        room_url: str | None = None,
    ) -> CollectionHandle:
        """启动采集 + 自动维护 Session 生命周期。

        完整链路：
          合规开关 → session 存在 → 平台/模式判定 → 解析地址（本次输入 > 场次已保存 > 全局默认）
          → 显式地址落库 + Session.started_at → 创建 ImportBatch → 启动 collector → 返回 handle
        """
        # 合规开关（403 不变）
        if not self._allow:
            raise PermissionError("COLLECTION_DISABLED: 真实采集合规开关未开启")

        # session 存在性（404 不变）
        session = self._session.get(session_id)
        if session is None:
            raise ValueError(f"SESSION_NOT_FOUND: {session_id}")

        mode = self.collector_mode
        # 本次显式输入：room_url 优先（空串视为未填），兼容旧 room_id 参数
        explicit = room_url if (room_url is not None and room_url != "") else room_id
        has_explicit = explicit is not None and str(explicit) != ""
        has_session_room = session.room_id is not None and str(session.room_id) != ""
        has_global = self._default_room_url is not None and str(self._default_room_url) != ""

        if not supports_real_collection(session.platform):
            platform_norm = (session.platform or "").strip().lower()
            if (
                mode == "playwright"
                or has_explicit
                or has_session_room
                or has_global
                or platform_norm == "custom"
            ):
                raise CollectionTargetError(
                    "COLLECTOR_PLATFORM_UNSUPPORTED", MSG_PLATFORM_UNSUPPORTED
                )
            # 旧兼容：演示模式、无任何地址、旧测试 platform="web" → 旧回退不导航真实地址
            effective_url, source = session_id, "demo_fallback"
        elif mode == "playwright" or has_explicit:
            effective_url, source = resolve_room_target(
                session.platform, explicit, session.room_id, self._default_room_url
            )
            if effective_url is None:
                raise CollectionTargetError(
                    "ROOM_URL_REQUIRED", "请填写当前场次的直播间地址或房间号后再开始采集"
                )
        else:
            # 演示模式（Fake）：显式输入已在上支严格校验；场次普通标签兼容旧演示
            if has_session_room and str(session.room_id).strip() and not looks_like_room_address(session.room_id):
                effective_url, source = str(session.room_id).strip(), "session"
            else:
                effective_url, source = resolve_room_target(
                    session.platform, None, session.room_id, self._default_room_url
                )
                if effective_url is None:
                    effective_url, source = session_id, "demo_fallback"

        now = time.time()
        needs_update: dict = {}
        # 仅显式输入才回写场次地址（避免全局兜底/演示兜底污染多场对比分组）
        if source == "explicit" and session.room_id != effective_url:
            needs_update["room_id"] = effective_url
        if session.started_at is None:
            needs_update["started_at"] = now
        if needs_update:
            try:
                self._session.update(session_id, needs_update)
            except Exception as exc:
                raise RuntimeError("COLLECTION_START_FAILED") from exc

        # 创建 ImportBatch（status=processing）
        batch = ImportBatch(
            batch_id=_new_id("imp"),
            session_id=session_id,
            source_type="live_comment",
            status="processing",
            imported_at=now,
            total_rows=0,
            accepted_rows=0,
            rejected_rows=0,
            dedup_rows=0,
            file_name=f"collect_{effective_url}",
            file_sha256="live_collect",
        )
        batch_id = self._batch.create(batch)

        # 先注册 state 到 _active（避免 collector 线程先于主线程执行导致 _on_comment 找不到 state）
        collector_id = _new_id("col")
        platform = (session.platform or "bilibili").lower()  # Session.platform 决定用哪个 collector
        state = CollectionState(
            collector_id=collector_id,
            session_id=session_id,
            room_id=effective_url,
            batch_id=batch_id,
            platform=platform,
            started_at=now,
            mode=mode,
        )
        with self._lock:
            self._active[collector_id] = state
            self._cid_platform[collector_id] = platform  # 独立映射，stop 后仍保留（直到显式清理）

        # 从 pool 取对应 platform 的 collector 实例 + 并发检查 + 启动
        collector = self._pool.get(platform)
        try:
            self._pool.start_collect(
                collector,
                effective_url,
                on_comment=lambda ev: self._on_comment(collector_id, session_id, batch_id, ev),
                on_gap=lambda gap: self._on_gap(session_id, collector_id, gap),
                collector_id=collector_id,
            )
        except Exception:
            # 启动失败：清理已注册的 state + 已创建的 ImportBatch
            with self._lock:
                self._active.pop(collector_id, None)
            try:
                self._batch.finish(batch_id, InsertStats(), status="failed", error_summary="collector_start_failed")
            except Exception:
                pass
            raise

        return CollectionHandle(collector_id=collector_id, batch_id=batch_id)

    def stop_collection(self, collector_id: str) -> dict:
        """停止采集 + flush + finish 批次 + 自动维护 Session 生命周期。"""
        if not self._allow:
            raise PermissionError("COLLECTION_DISABLED")

        with self._lock:
            state = self._active.pop(collector_id, None)
        if state is None:
            return {"collector_id": collector_id, "status": "already_stopped"}

        # 从 pool 取对应 collector 再 stop
        collector = self._collector_for(state.platform)
        collector.stop(collector_id)

        # 关闭所有仍在空档中的 gap
        now = time.time()
        open_gaps = self._gap.open_gaps_by_collector(collector_id)
        for g in open_gaps:
            self._gap.close_gap(g["gap_id"], now)

        # finish ImportBatch
        self._batch.finish(
            state.batch_id,
            InsertStats(
                accepted=state.total_comments,
                inserted=state.total_inserted,
                dedup=state.total_dedup,
            ),
            status="done",
            error_summary=None,
            rejected_rows=0,
        )

        # 自动维护 Session.ended_at（采集停止 → Session 结束）
        try:
            session = self._session.get(state.session_id)
            if session is not None and session.ended_at is None:
                self._session.update(state.session_id, {"ended_at": now})
        except Exception:
            pass

        return {
            "collector_id": collector_id,
            "batch_id": state.batch_id,
            "accepted_rows": state.total_comments,
            "inserted_rows": state.total_inserted,
            "dedup_rows": state.total_dedup,
            "status": "done",
        }

    def status_collection(self, collector_id: str) -> dict:
        """查询采集实例状态：collector 状态 + 批次状态 + 空档摘要。

        即使 state 已从 _active 移除（stop 后），仍能从 collector 查状态——
        通过 _cid_platform 映射定位 platform（独立于 pool._instances 生命周期）。
        """
        state = self._active.get(collector_id)

        # 优先从 state 拿 platform；否则从 _cid_platform 映射拿
        platform = state.platform if state else self._cid_platform.get(collector_id)
        if platform is None:
            return {"collector_id": collector_id, "collector_status": "unknown", "status": "not_found"}

        collector = self._collector_for(platform)
        fc_status = collector.status(collector_id)

        result: dict = {
            "collector_id": collector_id,
            "collector_status": fc_status.value if hasattr(fc_status, "value") else str(fc_status),
            "total_gaps": 0,
            "open_gaps": 0,
        }

        # 批次状态需要 state（stop 后已 pop，跳过）
        if state:
            batch = self._batch.get(state.batch_id)
            if batch:
                inserted = batch.accepted_rows - batch.dedup_rows
                result["batch_id"] = batch.batch_id
                result["status"] = batch.status
                result["accepted_rows"] = batch.accepted_rows
                result["inserted_rows"] = inserted
                result["dedup_rows"] = batch.dedup_rows
            result["session_id"] = state.session_id

        gaps = self._gap.list_by_collector(collector_id)
        result["total_gaps"] = len(gaps)
        result["open_gaps"] = sum(1 for g in gaps if g["ended_at"] is None)
        return result

    def _find_platform_for(self, collector_id: str) -> str | None:
        """当 state 已 pop 时，遍历 pool 所有 collector 找包含该 collector_id 的那个。"""
        for platform in ("bilibili", "douyin", "kuaishou"):
            try:
                c = self._pool.get(platform)
                if hasattr(c, "_instances") and collector_id in c._instances:
                    return platform
            except Exception:
                continue
        return None

    # ================================================================== 内部回调

    def _on_comment(self, collector_id: str, session_id: str, batch_id: str, event: Any) -> None:
        """FakeCollector 产出评论时的回调：直接调 CommentRepository 入库。"""
        with self._lock:
            state = self._active.get(collector_id)
        if state is None:
            return  # stop_collection 已 pop 掉或尚未注册，正常跳过

        try:
            stats = self._comment.insert_batch(session_id, batch_id, [event])
        except Exception:
            return  # 入库失败不崩采集线程

        # 更新 state（持有 lock）
        with self._lock:
            state.total_comments += stats.accepted
            state.total_inserted += stats.inserted
            state.total_dedup += stats.dedup

    def _on_gap(self, session_id: str, collector_id: str, gap: RecordingGap) -> None:
        """FakeCollector 触发空档时的回调：落库。"""
        try:
            self._gap.create({
                "collector_id": collector_id,
                "session_id": session_id,
                "gap_type": gap.gap_type.value,
                "started_at": gap.started_at,
                "reason_detail": gap.reason_detail,
            })
        except Exception:
            pass
        # DEV-47 R-47-03：启动阶段致命失败（BLOCKED）自动结束批次为 failed，避免永久 processing
        if gap.gap_type == GapType.BLOCKED:
            with self._lock:
                state = self._active.pop(collector_id, None)
            if state is not None:
                try:
                    self._batch.finish(
                        state.batch_id,
                        InsertStats(
                            accepted=state.total_comments,
                            inserted=state.total_inserted,
                            dedup=state.total_dedup,
                        ),
                        status="failed",
                        error_summary=f"采集启动失败：{gap.reason_detail or '未知原因'}",
                        rejected_rows=0,
                    )
                except Exception:
                    pass

    # ================================================================== 只读查询（路由层调用）

    def list_active_collections(self) -> list[dict]:
        """当前所有活跃采集实例的简要列表（跨 Session）。

        每个条目：collector_id / session_id / session_name / platform / room_id /
        collector_status / total_comments / total_gaps / open_gaps / started_at / duration_sec
        """
        import time as _t
        now = _t.time()

        # 先拿快照（持锁最小化）
        with self._lock:
            states = list(self._active.values())

        results: list[dict] = []
        for st in states:
            # collector 状态（从 pool 取）
            try:
                collector = self._collector_for(st.platform)
                status = collector.status(st.collector_id)
                status_val = status.value if hasattr(status, "value") else str(status)
            except Exception:
                status_val = "unknown"

            # Session 名称（容错）
            session_name = st.session_id
            try:
                sess = self._session.get(st.session_id)
                if sess is not None and sess.name:
                    session_name = sess.name
            except Exception:
                pass

            # 空档
            try:
                gaps = self._gap.list_by_collector(st.collector_id)
                total_gaps = len(gaps)
                open_gaps = sum(1 for g in gaps if g["ended_at"] is None)
            except Exception:
                total_gaps = 0
                open_gaps = 0

            results.append({
                "collector_id": st.collector_id,
                "session_id": st.session_id,
                "session_name": session_name,
                "platform": st.platform,
                "room_id": st.room_id,
                "collector_status": status_val,
                "total_comments": st.total_comments,
                "total_inserted": st.total_inserted,
                "total_dedup": st.total_dedup,
                "total_gaps": total_gaps,
                "open_gaps": open_gaps,
                "started_at": st.started_at,
                "duration_sec": round(now - st.started_at, 1),
            })
        return results

    def pool_overview(self) -> dict:
        """Pool 级别信息：活跃数 / 上限 / 合规开关 / provider。"""
        return {
            "active_count": self._pool.active_count(),
            "max_concurrent": self._pool.max_concurrent,
            "gate_enabled": self._allow,
            "provider": getattr(self._pool, "provider", "unknown"),
        }

    def list_by_session(self, session_id: str) -> list[ImportBatch]:
        """该场次所有真实采集批次。"""
        batches = self._batch.list_by_session(session_id)
        return [b for b in batches if b.source_type == "live_comment"]

    def list_gaps_by_session(self, session_id: str) -> list[dict]:
        """该场次的所有空档明细（含 open/closed）。"""
        gaps = self._gap.list_by_session(session_id)
        return [
            {
                "gap_id": g["gap_id"],
                "collector_id": g["collector_id"],
                "gap_type": g["gap_type"],
                "started_at": g["started_at"],
                "ended_at": g["ended_at"],
                "reason_detail": g["reason_detail"],
            }
            for g in gaps
        ]

    # ================================================================== 工具

    def _find_collector_by_batch(self, batch_id: str) -> str | None:
        for cid, s in self._active.items():
            if s.batch_id == batch_id:
                return cid
        return None
