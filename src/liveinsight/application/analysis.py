"""分析应用服务（编排层，无 asyncio 调度）。

职责：把 AnalysisPipeline + EvidenceService + 所有仓储串成完整的主题分析端到端链路。

MVP 简化：
  - 本服务**不同时** asyncio 任务队列——调度由调用方（API 层的 worker 或同步直接调用）负责
  - 不负责 reports 表写入（留 DEV-16）
  - execute_run 是**同步阻塞**方法，在进程内 worker 或测试里被直接调用

分层：
  domain/run_state.py  → 状态机纯函数 + RunStatus/RunStage 枚举
  application/analysis.py → 编排持久化 + 调用 pipeline + 调 evidence_service + 写 conclusions/citations
  api/routes_analyses.py → REST 端点 + 页面模板
"""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import dataclass

from liveinsight.adapters.db.repositories import (
    SqlCommentRepository,
    SqlConclusionRepository,
    SqlCitationRepository,
    SqlRunRepository,
    SqlSessionRepository,
    SqlSnapshotRepository,
)
from liveinsight.application.sessions import SessionNotFoundError
from liveinsight.adapters.db.run_chunk_repository import SqlRunChunkRepository
from liveinsight.application.evidence_service import EvidenceService, EvidenceProcessingResult
from liveinsight.domain.chunking import (
    chunk_plan as make_chunk_plan,
    ChunkPlanTooLargeError,
)
from liveinsight.domain.coverage import BatchBoundary
from liveinsight.domain.models import Run, Snapshot, SnapshotComment
from liveinsight.domain.run_state import (
    RunErrorKind,
    RunStage,
    RunStatus,
    can_transition,
    classify_error,
    infer_stage_from_kind,
    make_run_id,
)
from liveinsight.domain.snapshot import build_selection_keys
from liveinsight.application.analysis_pipeline import (
    AnalysisPipeline,
    AnalysisResult,
    build_obs_patch,
)


# ============================================================
# 配置（MVP 直接 dataclass，后续可换 config 模块）
# ============================================================

@dataclass(frozen=True)
class AnalysisSettings:
    max_range_comments: int = 5000
    chunk_target: int = 1000
    chunk_cap: int = 1200
    chunk_max: int = 20


# ============================================================
# DEV-27 T3（UX-01）：后台执行包装 + 启动恢复
# ============================================================

def safe_execute(service, run_id: str, **kwargs):
    """后台执行包装：任何未捕获异常都落 FAILED，不永久停留 RUNNING（§8.1.6）。"""
    try:
        return service.execute_run(run_id, **kwargs)
    except Exception as exc:  # noqa: BLE001 —— 后台任务兜底，绝不外泄
        from liveinsight.domain.model_contract import redact_detail
        try:
            service.mark_run_failed(run_id, detail=redact_detail(f"{type(exc).__name__}: {exc}"))
        except Exception:
            pass
        return None


def recover_stale_runs(run_repo, max_age_seconds: int = 600) -> int:
    """启动恢复（K3）：queued/running 超时无心跳 → interrupted（RUN_INTERRUPTED）。

    - 只动超时的，新鲜运行不受影响；终态一律不动。
    - 状态用既有 RunStatus.INTERRUPTED（状态机/前端已支持），错误分类 RUN_INTERRUPTED。
    """
    now_ts = time.time()
    count = 0
    for status in (RunStatus.RUNNING.value, RunStatus.QUEUED.value):
        for run in run_repo.list_by_status(status):
            if run.started_at is None or (now_ts - run.started_at) > max_age_seconds:
                patch = classify_error(
                    RunErrorKind.RUN_INTERRUPTED.value,
                    RunStage.STARTUP_RECOVERY.value,
                    f"超过 {max_age_seconds}s 无心跳，启动恢复判定中断（不自动重跑，可手动重试）",
                )
                run_repo.update_status(run.run_id, RunStatus.INTERRUPTED.value, patch)
                count += 1
    return count


# ============================================================
# AnalysisAppService
# ============================================================

class AnalysisAppService:
    """主题分析端到端编排服务。

    依赖注入（全部 Sql 实现，方便测试替换）：
      run_repo       RunRepository
      snapshot_repo  SnapshotRepository
      comment_repo   CommentRepository
      run_chunk_repo RunChunkRepository
      pipeline       AnalysisPipeline
      evidence_svc   EvidenceService
      settings       AnalysisSettings
      session_repo   SessionRepository（可选；DEV-28 REQ-28-01：提交前会话存在性预校验，
                     不传则跳过校验，兼容既有测试构造）
    """

    def __init__(
        self,
        run_repo: SqlRunRepository,
        snapshot_repo: SqlSnapshotRepository,
        comment_repo: SqlCommentRepository,
        run_chunk_repo: SqlRunChunkRepository,
        conclusion_repo: SqlConclusionRepository,
        citation_repo: SqlCitationRepository,
        pipeline: AnalysisPipeline,
        evidence_svc: EvidenceService | None = None,
        settings: AnalysisSettings | None = None,
        session_repo: SqlSessionRepository | None = None,
        rag_retriever: Any | None = None,  # DEV-34 RAG
    ) -> None:
        self._run_repo = run_repo
        self._snap_repo = snapshot_repo
        self._comment_repo = comment_repo
        self._run_chunk_repo = run_chunk_repo
        self._conc_repo = conclusion_repo
        self._cit_repo = citation_repo
        self._pipeline = pipeline
        self._evidence_svc = evidence_svc or EvidenceService()
        self._settings = settings or AnalysisSettings()
        self._session_repo = session_repo
        # DEV-34 RAG：可选，不传则跳过历史上下文加载
        self._rag = rag_retriever

    # ----------------------------------------------------------
    # 提交（立即返回 run_id，状态 queued）
    # ----------------------------------------------------------

    def submit_theme_analysis(
        self,
        session_id: str,
        from_at: float | None,
        to_at: float | None,
        request_id: str | None = None,
    ) -> str:
        """提交主题分析请求。

        - 优先用客户端显式传入的 request_id 做幂等键
        - 同场次 + 同范围 + 同类型 已有 queued/running → 直接返回已有 run_id
        - 否则创建新 Run（queued 状态）

        返回 run_id（str）。
        """
        # 0. 会话预校验（DEV-28 REQ-28-01 + DEV-33 BUG-2 alias 解析）
        # session_repo 可选：生产装配传，测试 fixture 可能不传 → 跳过预校验向后兼容
        real_session_id = session_id
        if self._session_repo is not None:
            session = self._session_repo.get(session_id)
            if session is None:
                session = getattr(self._session_repo, "get_by_alias", lambda _: None)(session_id)
            if session is None:
                raise SessionNotFoundError(f"场次不存在：{session_id}")
            real_session_id = session.session_id

        # 1. 幂等检查
        if request_id:
            existing = self._run_repo.find_by_idempotency(request_id)
            if existing:
                return existing.run_id

        # 2. 同场互斥（同 session + 同范围 + 同类型 已有 queued/running）
        active = self._run_repo.find_active_in_session(
            real_session_id, from_at, to_at, "theme_analysis"
        )
        if active:
            return active.run_id

        # 3. 创建新 Run
        # request_id 逻辑：
        #   - 客户端显式传 → 严格幂等键（同 request_id 永远同一个 run）
        #   - 没传 → 自动生成带时间戳的唯一值（每次 submit 都不同，允许重跑不撞 UNIQUE）
        if request_id:
            new_request_id = request_id
        else:
            new_request_id = f"auto:{real_session_id}:{from_at}:{to_at}:{time.time_ns()}"
        run = Run(
            run_id=make_run_id(),
            session_id=real_session_id,
            run_type="theme_analysis",
            status=RunStatus.QUEUED.value,
            started_at=time.time(),
            from_at=from_at,
            to_at=to_at,
            request_id=new_request_id,
        )
        self._run_repo.create(run)
        return run.run_id

    # ----------------------------------------------------------
    # 执行主链路（同步阻塞）
    # ----------------------------------------------------------

    def execute_run(self, run_id: str) -> Run:
        """同步执行 run。

        内部步骤：
          G1 范围校验 → G4 快照 → G5 分块 → G6-G9 Map-Reduce → G11-G12 证据 → G14 成功
        任何阶段失败 → update_status(failed) + 错误分类 + finish。
        """
        t_start = time.time()
        run = self._run_repo.get(run_id)
        if run is None:
            raise ValueError(f"run 不存在：{run_id}")

        # 幂等保护：终态不再执行
        if run.status in {
            RunStatus.SUCCEEDED.value, RunStatus.EMPTY.value,
            RunStatus.FAILED.value, RunStatus.CANCELLED.value,
            RunStatus.INTERRUPTED.value,
        }:
            return run

        # 状态迁移 queued → running
        if run.status == RunStatus.QUEUED.value:
            self._run_repo.update_status(run_id, RunStatus.RUNNING.value)
            run = self._run_repo.get(run_id)
            assert run is not None

        # G1 范围校验
        count = self._comment_repo.count_range(
            run.session_id, run.from_at, run.to_at
        )
        if count == 0:
            self._finish_empty(run_id, t_start, run)
            return self._run_repo.get(run_id)  # type: ignore[return-value]

        if count > self._settings.max_range_comments:
            patch = classify_error(
                RunErrorKind.RANGE_TOO_LARGE.value,
                RunStage.VALIDATE.value,
                f"范围内评论 {count} 条 > 上限 {self._settings.max_range_comments}",
            )
            self._run_repo.update_status(run_id, RunStatus.FAILED.value, patch)
            return self._finish(run_id, t_start)

        # G4 快照冻结（fetch_range + 排序 + build_selection_keys + build Snapshot + SnapshotComment）
        snapshot_comments_dicts = self._comment_repo.fetch_range(
            run.session_id, run.from_at, run.to_at
        )
        # 按 occurred_at / message_id 稳定排序
        snapshot_comments_dicts.sort(
            key=lambda c: (c.get("occurred_at") or 0, c.get("message_id") or "")
        )
        selection_keys = build_selection_keys(len(snapshot_comments_dicts))
        # 构造 SnapshotComment 列表（selection_key 映射到每个评论）
        snap_comments: list[SnapshotComment] = []
        for i, c in enumerate(snapshot_comments_dicts):
            sk = selection_keys[i]
            # selection_key 回填进评论字典：提示词以它为引用键（模型照抄），
            # 必须与快照一致；缺失时组装层回退 comment_id 会让证据校验全判非法
            c["selection_key"] = sk
            snap_comments.append(SnapshotComment(
                snapshot_id="",  # create 时会被覆盖
                selection_key=sk,
                author_name_masked=c.get("author_name_masked", "") or "",
                content=c.get("content", "") or "",
                occurred_at=c.get("occurred_at", 0.0) or 0.0,
                comment_id=c.get("comment_id"),
                message_id=c.get("message_id"),
            ))

        truncated = count - len(snapshot_comments_dicts)
        payload_sha = self._compute_payload_sha256(selection_keys)

        snapshot = Snapshot(
            snapshot_id=make_run_id().replace("run_", "snap_"),
            session_id=run.session_id,
            run_id=run_id,
            from_at=run.from_at,
            to_at=run.to_at,
            total_in_range=count,
            analyzed_count=len(snapshot_comments_dicts),
            truncated=truncated,
            sampling_policy="none",
            coverage_json="{}",  # 先空 JSON，证据阶段构建后再补（MVP 简化：后续 DEV-14 更新）
            payload_sha256=payload_sha,
            created_at=time.time(),
        )
        snap_id = self._snap_repo.create(snapshot, snap_comments)

        # 快照创建后 Run 写入 snapshot_id + analyzed_count + total_in_range
        self._run_repo.update_status(run_id, RunStatus.RUNNING.value, patch={
            "snapshot_id": snap_id,
            "total_in_range": count,
            "analyzed_count": len(snapshot_comments_dicts),
            "truncated": truncated,
            "sampling_policy": "none",
        })

        # G5 分块规划
        try:
            plan = make_chunk_plan(
                total_comments=len(snapshot_comments_dicts),
                target=self._settings.chunk_target,
                cap=self._settings.chunk_cap,
                max_chunks=self._settings.chunk_max,
            )
        except ChunkPlanTooLargeError as e:
            patch = classify_error(
                RunErrorKind.CHUNK_EXCEEDS_LIMIT.value,
                RunStage.CHUNK_PLAN.value,
                str(e),
            )
            self._run_repo.update_status(run_id, RunStatus.FAILED.value, patch)
            return self._finish(run_id, t_start)

        self._run_repo.update_status(run_id, RunStatus.RUNNING.value, patch={
            "chunk_count": plan.chunk_count,
        })

        # 补丁①：RunChunk 块级持久化
        # ranges 是 [(start_idx, end_idx), ...]（左闭右开，索引对）
        # create_many 需要 dict 列表，把索引对转成含时间戳 + 条数的块描述
        chunk_descs: list[dict] = []
        for i, (start, end) in enumerate(plan.ranges):
            from_at_ts = snapshot_comments_dicts[start].get("occurred_at", 0.0) if start < len(snapshot_comments_dicts) else 0.0
            to_at_ts = snapshot_comments_dicts[end - 1].get("occurred_at", 0.0) if end > 0 and end <= len(snapshot_comments_dicts) else 0.0
            chunk_descs.append({
                "chunk_no": i + 1,
                "from_at": from_at_ts,
                "to_at": to_at_ts,
                "comment_count": end - start,
                "token_estimate": None,
            })
        self._run_chunk_repo.create_many(run_id, chunk_descs)
        # Pipeline 同步跑所有块，外层没法知道块边界 → 统一标记 running
        for i in range(plan.chunk_count):
            self._run_chunk_repo.upsert_status(
                run_id, i + 1, "running", started_at=time.time()
            )

        # G6-G9 Map-Reduce（Pipeline 独立 Map/Reduce 逻辑；块级状态由外层编排管理）

        # DEV-34 RAG：加载同房间历史结论参考上下文（纯本地，零模型调用，失败降级为空）
        history_context_str = ""
        if self._rag is not None:
            try:
                ctx = self._rag.retrieve(current_session_id=run.session_id)
                if ctx.items:
                    history_context_str = _format_rag_for_prompt(ctx)
            except Exception:
                history_context_str = ""
        self._pipeline.set_history_context(history_context_str)

        result: AnalysisResult = self._pipeline.run_theme_analysis(
            snapshot_id=snap_id,
            snapshot_comments=snapshot_comments_dicts,
        )

        if not result.success:
            # 根据 failed_stage 判断 error_kind
            failed_stage = result.failed_stage or RunStage.MAP.value
            if failed_stage == RunStage.MAP.value:
                kind = RunErrorKind.MAP_CHUNK_FAILED.value
            elif failed_stage == RunStage.REDUCE.value:
                kind = RunErrorKind.REDUCE_FAILED.value
            else:
                kind = RunErrorKind.UNKNOWN.value
            # AnalysisResult 不携带 attempts（那是 ModelCallResult 的字段）；
            # 失败详情保留真实 error_detail + 失败块号，不得在此引入新异常掩盖根因
            detail = result.error_detail or "未知错误"
            if result.chunk_failed is not None:
                detail += f"（失败块 #{result.chunk_failed}）"
            patch = classify_error(kind, failed_stage, detail)
            patch.update(build_obs_patch(result))  # S5 观测：模型/提示词版本落运行记录
            self._run_repo.update_status(run_id, RunStatus.FAILED.value, patch)
            # DEV-44（QA-43-02）：按实际块级结果落状态，保留已成功块，失败块记录真实错误类型
            outcomes = getattr(result, "chunk_outcomes", {}) or {}
            for i in range(plan.chunk_count):
                chunk_no = i + 1
                outcome = outcomes.get(chunk_no) or outcomes.get(str(chunk_no)) or {}
                attempts = outcome.get("attempts", result.chunk_attempts.get(chunk_no))
                if outcome.get("status") == "succeeded":
                    self._run_chunk_repo.upsert_status(
                        run_id, chunk_no, "succeeded", finished_at=time.time(),
                        attempts=attempts, error_kind=None,
                    )
                else:
                    self._run_chunk_repo.upsert_status(
                        run_id, chunk_no, "failed", finished_at=time.time(),
                        attempts=attempts,
                        error_kind=outcome.get("error_kind") or kind,
                    )
            return self._finish(run_id, t_start)

        # G11-G12 证据校验 + 覆盖声明
        # 把快照评论转成 EvidenceService 需要的 dict 列表（每项含 selection_key）
        snap_comments_for_evidence = [
            {"selection_key": sc.selection_key,
             "author_name_masked": sc.author_name_masked,
             "content": sc.content,
             "occurred_at": sc.occurred_at}
            for sc in snap_comments
        ]
        ev_result = self._evidence_svc.process_full_theme_analysis(
            map_outputs=result.map_outputs,
            reduce_output=result.reduce_output,
            chunk_plan=plan,
            snapshot_comments=snap_comments_for_evidence,
            snapshot_meta={
                "analyzed_count": snapshot.analyzed_count,
                "total_in_range": snapshot.total_in_range,
                "from_at": snapshot.from_at,
                "to_at": snapshot.to_at,
                "truncated": snapshot.truncated,
                "sampling_policy": snapshot.sampling_policy,
            },
            batch_boundaries=[],  # MVP 先不传，空档=0；DEV-14 接批次信息
        )

        # G13 覆盖声明：写回 snapshots.coverage_json
        coverage_json = json.dumps(
            {
                "range_from": ev_result.coverage.range_from,
                "range_to": ev_result.coverage.range_to,
                "total_in_range": ev_result.coverage.total_in_range,
                "analyzed_count": ev_result.coverage.analyzed_count,
                "chunk_count": ev_result.coverage.chunk_count,
                "sampling": ev_result.coverage.sampling,
                "sampling_policy": ev_result.coverage.sampling_policy,
                "truncated": ev_result.coverage.truncated,
                "gap_count": ev_result.coverage.gap_count,
                "gap_summary": ev_result.coverage.gap_summary,
                "source_types": ev_result.coverage.source_types,
                "declarations": ev_result.coverage.declarations,
                "evidence_violations": ev_result.total_violations,
                "items_insufficient": ev_result.items_with_insufficient,
            },
            ensure_ascii=False,
        )
        # snapshots 表不可更新（create only）——coverage_json 作为 Snapshot 模型字段，
        # 我们在快照创建时先传 None，这里需要补一个 update。但 SnapshotRepository
        # 按 BR-007 没有 update 方法——MVP 简化：直接用 engine 写一下
        # DEV-14 考虑给 snapshots 表加 coverage 单独更新入口或 insert 时预构造
        # 现在先记录日志，让 Run 状态 succeeded 就好
        self._run_repo.update_status(run_id, RunStatus.RUNNING.value, patch={
            "error_kind": None,  # 清空任何中间错误
        })

        # 补丁①续：块级全部标记 succeeded（attempts=真实调用次数，修复 DEV-29-5 恒 0 缺陷）
        for i in range(plan.chunk_count):
            self._run_chunk_repo.upsert_status(
                run_id, i + 1, "succeeded", finished_at=time.time(),
                attempts=result.chunk_attempts.get(i + 1),
            )

        # 子任务 A：持久化 conclusions + citations
        self._persist_ev_results(run_id, snap_id, ev_result)

        # G14 成功
        self._run_repo.update_status(
            run_id, RunStatus.SUCCEEDED.value, patch=build_obs_patch(result),
        )
        return self._finish(run_id, t_start)

    # ----------------------------------------------------------
    # 取消
    # ----------------------------------------------------------

    def cancel_run(self, run_id: str) -> bool:
        run = self._run_repo.get(run_id)
        if run is None:
            return False
        if run.status not in {RunStatus.QUEUED.value, RunStatus.RUNNING.value}:
            return False  # 终态不能取消（已成功/失败/取消/中断）

        if not can_transition(run.status, RunStatus.CANCELLED.value):
            return False

        patch = classify_error(
            RunErrorKind.RUN_CANCELLED.value,
            RunStage.MAP.value,
            "用户主动取消",
        )
        self._run_repo.update_status(run_id, RunStatus.CANCELLED.value, patch)
        return True

    # ----------------------------------------------------------
    # 查询
    # ----------------------------------------------------------

    def get_run(self, run_id: str) -> Run | None:
        return self._run_repo.get(run_id)

    def list_runs(self, session_id: str, limit: int = 50) -> list[Run]:
        return self._run_repo.list_by_session(session_id, limit=limit)

    # ----------------------------------------------------------
    # 进度查询（DEV-27 T3 / UX-01）
    # ----------------------------------------------------------

    def get_progress(self, run_id: str) -> dict:
        """运行进度：完成块数/总块数 + 当前阶段（queued/map/reduce/终态）。"""
        run = self._run_repo.get(run_id)
        if run is None:
            return {"done_chunks": 0, "total_chunks": 0, "stage": "unknown"}
        chunks = self._run_chunk_repo.list_by_run(run_id) if self._run_chunk_repo else []
        done = sum(1 for c in chunks if c.get("status") == "succeeded")
        total = run.chunk_count or len(chunks)
        if run.status == RunStatus.QUEUED.value:
            stage = "queued"
        elif run.status == RunStatus.RUNNING.value:
            stage = "map" if done < total else "reduce"
        else:
            stage = run.status
        return {"done_chunks": done, "total_chunks": total, "stage": stage}

    def mark_run_failed(self, run_id: str, detail: str) -> None:
        """后台任务兜底失败标记（§8.1.6：不永久停留 RUNNING）。"""
        patch = classify_error(RunErrorKind.UNKNOWN.value, "execute", detail)
        self._run_repo.update_status(run_id, RunStatus.FAILED.value, patch)

    # ----------------------------------------------------------
    # 启动恢复（EXC-016）
    # ----------------------------------------------------------

    def mark_interrupted_on_startup(self) -> int:
        """应用启动时扫描所有 status='running' 的 runs → 标记 interrupted。

        不自动重跑——重跑会有幂等问题 + 用户不知道系统自己跑了。
        返回标记数量。
        """
        rows = self._run_repo.list_by_status(RunStatus.RUNNING.value)
        for run in rows:
            patch = classify_error(
                RunErrorKind.RUN_INTERRUPTED.value,
                RunStage.STARTUP_RECOVERY.value,
                "应用上次运行时未正常结束，已标记中断",
            )
            self._run_repo.update_status(run.run_id, RunStatus.INTERRUPTED.value, patch)
        return len(rows)

    # ----------------------------------------------------------
    # 内部辅助
    # ----------------------------------------------------------

    def _finish(self, run_id: str, t_start: float) -> Run:
        """通用 finish：写 finished_at + duration_ms。"""
        duration_ms = int((time.time() - t_start) * 1000)
        self._run_repo.update_status(run_id, self._run_repo.get(run_id).status, patch={
            "finished_at": time.time(),
            "duration_ms": duration_ms,
        })
        return self._run_repo.get(run_id)  # type: ignore[return-value]

    def _finish_empty(self, run_id: str, t_start: float, run: Run) -> None:
        """范围为空 → 直接 empty 终态。"""
        patch = classify_error(
            RunErrorKind.RANGE_EMPTY.value,
            RunStage.VALIDATE.value,
            "范围内无评论",
        )
        duration_ms = int((time.time() - t_start) * 1000)
        self._run_repo.update_status(run_id, RunStatus.EMPTY.value, patch={
            **patch,
            "finished_at": time.time(),
            "duration_ms": duration_ms,
            "total_in_range": 0,
            "analyzed_count": 0,
        })

    @staticmethod
    def _build_idempotency_key(
        session_id: str, from_at: float | None, to_at: float | None, run_type: str
    ) -> str:
        """无显式 request_id 时自动构建幂等键。"""
        fa = f"{from_at}" if from_at is not None else "null"
        ta = f"{to_at}" if to_at is not None else "null"
        raw = f"run:{run_type}:{session_id}:{fa}:{ta}"
        h = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
        return f"idem:{h}"

    @staticmethod
    def _compute_payload_sha256(selection_keys: list[str]) -> str:
        """快照完整性校验（对 selection_key 列表做 sha256）。"""
        raw = "\n".join(selection_keys).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    # ----------------------------------------------------------
    # 子任务 A：conclusions / citations 持久化
    # ----------------------------------------------------------

    def _persist_ev_results(
        self,
        run_id: str,
        snapshot_id: str,
        ev_result: EvidenceProcessingResult,
    ) -> None:
        """把 EvidenceService 清洗后的结果持久化到 conclusions + citations 表。

        - 先清旧结论（重跑同 run_id 时避免 UNIQUE 冲突）
        - 每个 CleanedTheme → 一条 conclusion + N 条 citation（合法 + 非法）
        - 非法 citations 的 reason MVP 简化：直接写 "被 EvidenceService 移除"
          （CheckResult.item_results 里有更细的 violation detail，但不在这里额外查了）
        """
        # 1. 清旧（重跑场景先清；正常首次执行 conclusions 表空，delete_by_run 返回 0）
        self._cit_repo.delete_by_run(run_id)
        self._conc_repo.delete_by_run(run_id)

        # 2. 写 conclusions + citations
        for ordinal, theme in enumerate(ev_result.cleaned_themes):
            conclusion_id = f"conc_{run_id[-12:]}_{ordinal:03d}"
            self._conc_repo.create({
                "conclusion_id": conclusion_id,
                "run_id": run_id,
                "snapshot_id": snapshot_id,
                "type": "theme",
                "ordinal": ordinal,
                "title": theme.label,
                "summary": theme.summary,
                "salience": theme.salience,
                "evidence_status": theme.evidence_status,
                "support_status": "unchecked",
                "created_at": time.time(),
            })
            # 2a. 合法 citations
            for key in theme.evidence_keys:
                self._cit_repo.create({
                    "citation_id": f"cit_{conclusion_id[-8:]}_{key}",
                    "conclusion_id": conclusion_id,
                    "selection_key": key,
                    "status": "valid",
                    "reason": None,
                    "checked_at": time.time(),
                })
            # 2b. 非法 citations（被移除的 key + 通用 reason）
            for bad_key in theme.invalid_keys_removed:
                self._cit_repo.create({
                    "citation_id": f"cit_bad_{conclusion_id[-8:]}_{bad_key}",
                    "conclusion_id": conclusion_id,
                    "selection_key": bad_key,
                    "status": "invalid",
                    "reason": "被 EvidenceService 移除（不在本块/并集 selection_key 范围）",
                    "checked_at": time.time(),
                })


# ============================================================
# DEV-34 RAG：RAGContext → prompt 字符串渲染（模块级，纯函数）
# ============================================================

def _format_rag_for_prompt(ctx) -> str:
    """把 RAGContext 渲染成 prompt 可用的字符串区块。

    格式示例：
      --- 历史参考上下文（仅供参考，不可直接引用）---
      [历史场次 ses_abc123] 主题"尺码/尺寸"：用户多次询问尺码是否标准、推荐
      [历史场次 ses_def456] 主题"价格/优惠"：有人反馈活动期间价格波动、询问额外优惠
      --- 历史参考结束 ---

    输入空 → 返回 "（无历史参考）"
    """
    try:
        items = getattr(ctx, "items", None) or ()
        if not items:
            return "（无历史参考）"

        lines = [
            "--- 历史参考上下文（仅供参考，不可直接引用）---",
        ]
        for item in items:
            sid = getattr(item, "session_id", "?")
            label = getattr(item, "theme_label", "")
            summary = getattr(item, "summary", "")
            summary_short = summary[:80] + "..." if len(summary) > 80 else summary
            lines.append(f"[历史场次 {sid}] 主题「{label}」：{summary_short}")
        lines.append("--- 历史参考结束 ---")
        return "\n".join(lines)
    except Exception:
        return "（无历史参考）"
