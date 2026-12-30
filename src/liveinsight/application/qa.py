"""QA 问答应用服务（编排层，无 asyncio 调度）。

职责：把 AnalysisPipeline.run_qa_analysis + EvidenceService.process_full_qa_analysis
+ 所有仓储串成完整的问答端到端链路。

DEV-31 多轮追问（specs/dev-31-multi-turn-qa.md）：
  - submit_qa：同场次同范围连续提问自动归入同一问答线程（thread），
    按 decide_thread 决定 thread_id/turn_no；第 11 轮拒绝（ThreadDepthError）
  - execute_run：turn_no ≥ 2 复用线程首轮快照 + 组装最近 3 轮"问题+回答摘要"
    上下文透传 pipeline（上下文仅作指代解析，证据仍须来自本轮快照）；
    首轮快照缺失 → 降级独立单轮（重新冻结快照，不编造上下文）

与 AnalysisAppService（主题分析）的关键差异：
  1. run_type = "qa"
  2. submit 前先 qa_rules.validate_question() → 空/超长立即失败
  3. 幂等键包含 question_hash（sha256 截断）
  4. pipeline 用 run_qa_analysis，evidence 用 process_full_qa_analysis
  5. conclusions.type = "answer"，title = "回答"，summary = answer_summary

分层（与主题分析一致）：
  domain/qa_rules.py → 问题校验纯函数
  domain/run_state.py → 状态机 + RunErrorKind（QA_QUESTION_EMPTY / QA_QUESTION_TOO_LONG 已注册）
  application/qa.py → 编排持久化 + 调 pipeline + 调 evidence_service + 写 conclusions/citations
"""
from __future__ import annotations

import hashlib
import time
import uuid

from liveinsight.adapters.db.repositories import (
    SqlCommentRepository,
    SqlConclusionRepository,
    SqlCitationRepository,
    SqlRunRepository,
    SqlSessionRepository,
    SqlSnapshotRepository,
)
from liveinsight.adapters.db.run_chunk_repository import SqlRunChunkRepository
from liveinsight.application.analysis import AnalysisSettings
from liveinsight.application.analysis_pipeline import AnalysisPipeline, build_obs_patch
from liveinsight.application.comments import SessionNoThemeAnalysisError
from liveinsight.application.sessions import SessionNotFoundError
from liveinsight.application.evidence_service import EvidenceService
from liveinsight.domain.chunking import (
    chunk_plan as make_chunk_plan,
    ChunkPlanTooLargeError,
)
from liveinsight.domain.models import Run, Snapshot, SnapshotComment
from liveinsight.domain.qa_rules import (
    QAThreadPrior,
    QATurn,
    assemble_context,
    decide_thread,
    question_hash,
    validate_question,
)
from liveinsight.domain.run_state import (
    RunErrorKind,
    RunStage,
    RunStatus,
    classify_error,
    make_run_id,
)
from liveinsight.domain.snapshot import build_selection_keys


class QAAppService:
    """单轮问答端到端编排服务。

    依赖注入（与 AnalysisAppService 共用同一套 Sql 实现）：
      run_repo           RunRepository
      snapshot_repo      SnapshotRepository
      comment_repo       CommentRepository
      run_chunk_repo     RunChunkRepository
      conclusion_repo    ConclusionRepository
      citation_repo      CitationRepository
      pipeline           AnalysisPipeline（内部用 run_qa_analysis）
      evidence_svc       EvidenceService（内部用 process_full_qa_analysis）
      settings           AnalysisSettings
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
        # BUG-2 DEV-33：session_repo 新增（可选，向后兼容），用于 submit_qa session 存在性预校验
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

    def submit_qa(
        self,
        session_id: str,
        from_at: float | None,
        to_at: float | None,
        question: str,
        request_id: str | None = None,
    ) -> str:
        """提交问答请求（DEV-31：同场次同范围连续提问自动归入同一问答线程）。

        - 先 validate_question：空/超长 → 立即抛 ValueError（不创建 run，不调模型）
        - 优先用客户端显式传入的 request_id 做幂等键（严格幂等）
        - 同线程 + 同问题哈希 已有 queued/running → 直接返回已有 run_id（规则 7；
          该检查先于线程深度判定：满 10 轮时同问题重提不算新轮次）
        - 线程归属由 decide_thread 判定：同场次同范围延续线程，第 11 轮抛
          ThreadDepthError（规则 1/2/6；范围变化必然新线程）
        - 否则创建新 Run（queued 状态，落 thread_id/turn_no/question）

        返回 run_id（str）。
        """
        # ====== BUG-2 DEV-33：三关预校验（session 存在 + theme run 前置）======
        # session_repo 可选：生产装配传，测试 fixture 可能不传 → 跳过预校验向后兼容
        real_session_id = session_id
        if self._session_repo is not None:
            # 关 1：session 存在（先按 ses_ ID 查，None 则按 alias 查）
            session = self._session_repo.get(session_id)
            if session is None:
                session = self._session_repo.get_by_alias(session_id)
            if session is None:
                raise SessionNotFoundError(f"场次不存在：{session_id}")
            real_session_id = session.session_id

            # 关 2：该场次有至少一条 succeeded 的 theme_analysis run（QA 依赖主题快照）
            theme_run = self._run_repo.find_latest_succeeded_theme_by_session(real_session_id)
            if theme_run is None:
                raise SessionNoThemeAnalysisError(
                    "当前场次尚未完成主题分析，请先运行主题分析后再提问"
                )
        # ====================================================================

        # 前置 1：问题校验
        err = validate_question(question)
        if err is not None:
            # 问题非法 → 立即抛 ValueError，让路由层返回 400
            raise ValueError(f"问题非法：{err}")

        # 前置 2：幂等检查 1 —— 客户端显式 request_id 严格幂等
        if request_id:
            existing = self._run_repo.find_by_idempotency(request_id)
            if existing:
                return existing.run_id

        q_hash = question_hash(question)

        # QA 不做"同场同范围互斥"——同一 session + range 可以多次问答不同问题。
        # 只对相同 question_hash 的 queued/running 短路（防重复提交同一问题）。
        # （主题分析需要互斥，因为重计算耗时；QA 问答轻量，不同问题独立）
        # 前置 3：幂等检查 2 —— 同线程同问题哈希短路（规则 7）
        if request_id is None:
            existing = self._find_active_same_question(real_session_id, from_at, to_at, q_hash)
            if existing is not None:
                return existing

        # 前置 4：线程归属判定（规则 1/2/6）
        decision = self._decide_thread(real_session_id, from_at, to_at)

        # 创建新 Run
        if request_id:
            new_request_id = request_id
        else:
            # 自动幂等键（规则 7）：auto:qa:{session}:{from}:{to}:{q_hash}:{thread_id}:{turn_no}:{ts}
            new_request_id = (
                f"auto:qa:{real_session_id}:{from_at}:{to_at}:{q_hash}:"
                f"{decision.thread_id}:{decision.turn_no}:{time.time_ns()}"
            )

        run = Run(
            run_id=make_run_id(),
            session_id=real_session_id,
            run_type="qa",
            status=RunStatus.QUEUED.value,
            started_at=time.time(),
            from_at=from_at,
            to_at=to_at,
            request_id=new_request_id,
            thread_id=decision.thread_id,
            turn_no=decision.turn_no,
            question=question,
        )
        self._run_repo.create(run)
        return run.run_id

    # ----------------------------------------------------------
    # DEV-31 内部辅助：线程判定与幂等
    # ----------------------------------------------------------

    def _decide_thread(self, session_id: str, from_at: float | None, to_at: float | None):
        """线程归属判定（规则 1/2/6）：查同场次同范围最近一条 QA run 构造 prior。

        无线程归属的历史 run（DEV-31 前的数据）按无 prior 处理 → 新线程。
        """
        prior_run = self._run_repo.find_latest_qa_in_scope(session_id, from_at, to_at)
        if prior_run is None or not prior_run.thread_id:
            return decide_thread(None, session_id, from_at, to_at)
        thread_runs = self._run_repo.list_by_thread(prior_run.thread_id)
        max_turn = max((r.turn_no or 0) for r in thread_runs) if thread_runs else 0
        prior = QAThreadPrior(
            thread_id=prior_run.thread_id,
            session_id=prior_run.session_id,
            from_at=prior_run.from_at,
            to_at=prior_run.to_at,
            max_turn_no=max_turn,
        )
        return decide_thread(prior, session_id, from_at, to_at)

    def _find_active_same_question(
        self, session_id: str, from_at: float | None, to_at: float | None, q_hash: str
    ) -> str | None:
        """同线程内 queued/running + 同问题哈希的已有 run_id（规则 7）。

        兼容 DEV-31 前遗留 run（无 thread_id）：退回同场同范围 active 查找。
        """
        prior_run = self._run_repo.find_latest_qa_in_scope(session_id, from_at, to_at)
        if prior_run is not None and prior_run.thread_id:
            for r in self._run_repo.list_by_thread(prior_run.thread_id):
                if (
                    r.status in (RunStatus.QUEUED.value, RunStatus.RUNNING.value)
                    and self._run_q_hash(r) == q_hash
                ):
                    return r.run_id
        active = self._run_repo.find_active_in_session(session_id, from_at, to_at, "qa")
        if active is not None and self._run_q_hash(active) == q_hash:
            return active.run_id
        return None

    @staticmethod
    def _run_q_hash(run: Run) -> str | None:
        """从 run 恢复问题哈希：优先 question 落库（DEV-31），回退解析自动幂等键。

        注意 q_hash 自带 "q:" 前缀，split(":") 会把占位拆成两段（parts[5]=="q"）。
        """
        if run.question:
            return question_hash(run.question)
        if run.request_id and run.request_id.startswith("auto:qa:"):
            parts = run.request_id.split(":")
            if len(parts) >= 7 and parts[5] == "q":
                return f"q:{parts[6]}"
        return None

    # ----------------------------------------------------------
    # 执行主链路（同步阻塞）
    # ----------------------------------------------------------

    def get_run(self, run_id: str) -> Run | None:
        return self._run_repo.get(run_id)

    def mark_run_failed(self, run_id: str, detail: str) -> None:
        """后台任务兜底失败标记（DEV-27 T3，§8.1.6）。"""
        patch = classify_error(RunErrorKind.UNKNOWN.value, "execute", detail)
        self._run_repo.update_status(run_id, RunStatus.FAILED.value, patch)

    def execute_run(self, run_id: str, question: str) -> Run:
        """同步执行 QA run。

        内部步骤与 AnalysisAppService.execute_run 对称：
          G1 范围校验 → G4 快照 → G5 分块 → G6-G9 Map-Reduce（QA 路径）
          → G11-G12 证据校验（QA 路径） → G13 覆盖声明 → G14 成功

        任何阶段失败 → update_status(failed) + 错误分类 + finish。
        """
        import json

        t_start = time.time()
        run = self._run_repo.get(run_id)
        if run is None:
            raise ValueError(f"run 不存在：{run_id}")

        # 终态保护
        if run.status in {
            RunStatus.SUCCEEDED.value, RunStatus.EMPTY.value,
            RunStatus.FAILED.value, RunStatus.CANCELLED.value,
            RunStatus.INTERRUPTED.value,
        }:
            return run

        # queued → running
        if run.status == RunStatus.QUEUED.value:
            self._run_repo.update_status(run_id, RunStatus.RUNNING.value)
            run = self._run_repo.get(run_id)
            assert run is not None

        # G1 范围校验
        count = self._comment_repo.count_range(
            run.session_id, run.from_at, run.to_at
        )
        if count == 0:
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
            return self._run_repo.get(run_id)  # type: ignore[return-value]

        if count > self._settings.max_range_comments:
            patch = classify_error(
                RunErrorKind.RANGE_TOO_LARGE.value,
                RunStage.VALIDATE.value,
                f"范围内评论 {count} 条 > 上限 {self._settings.max_range_comments}",
            )
            self._run_repo.update_status(run_id, RunStatus.FAILED.value, patch)
            return self._finish(run_id, t_start)

        # DEV-31 追问分支（§三 规则 3/5）：turn_no ≥ 2 复用线程首轮快照 + 组装上下文；
        # 首轮快照缺失 → 降级独立单轮（重新冻结快照 + 不编造上下文，§四）
        context_str, reuse_snapshot, reuse_snap_comments = (
            self._followup_snapshot_and_context(run, run_id)
        )

        if reuse_snapshot is not None and reuse_snap_comments:
            # 复用首轮快照：不重建快照、不重算 selection_key（追问证据键与首轮一致）
            snapshot = reuse_snapshot
            snap_id = snapshot.snapshot_id
            snap_comments = reuse_snap_comments
            snapshot_comments_dicts = [
                {
                    "selection_key": sc.selection_key,
                    "author_name_masked": sc.author_name_masked,
                    "content": sc.content,
                    "occurred_at": sc.occurred_at,
                }
                for sc in snap_comments
            ]
            self._run_repo.update_status(run_id, RunStatus.RUNNING.value, patch={
                "snapshot_id": snap_id,
                "total_in_range": snapshot.total_in_range,
                "analyzed_count": snapshot.analyzed_count,
                "truncated": snapshot.truncated,
                "sampling_policy": snapshot.sampling_policy,
            })
        else:
            # G4 快照冻结（首轮 / 降级独立单轮）
            snapshot_comments_dicts = self._comment_repo.fetch_range(
                run.session_id, run.from_at, run.to_at
            )
            snapshot_comments_dicts.sort(
                key=lambda c: (c.get("occurred_at") or 0, c.get("message_id") or "")
            )
            selection_keys = build_selection_keys(len(snapshot_comments_dicts))
            snap_comments = []
            for i, c in enumerate(snapshot_comments_dicts):
                sk = selection_keys[i]
                # selection_key 回填进评论字典：提示词以它为引用键（模型照抄），
                # 必须与快照一致；缺失时组装层回退 comment_id 会让证据校验全判非法
                c["selection_key"] = sk
                snap_comments.append(SnapshotComment(
                    snapshot_id="",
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
                coverage_json="{}",
                payload_sha256=payload_sha,
                created_at=time.time(),
            )
            snap_id = self._snap_repo.create(snapshot, snap_comments)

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
        for i in range(plan.chunk_count):
            self._run_chunk_repo.upsert_status(
                run_id, i + 1, "running", started_at=time.time()
            )

        # G6-G9 Map-Reduce（QA 路径；conversation_context 仅作指代解析，规则 4）

        # DEV-34 RAG：加载同房间历史结论参考上下文（失败降级为空）
        history_context_str = ""
        if self._rag is not None:
            try:
                ctx = self._rag.retrieve(current_session_id=run.session_id, query=question)
                if ctx.items:
                    from liveinsight.application.analysis import _format_rag_for_prompt
                    history_context_str = _format_rag_for_prompt(ctx)
            except Exception:
                history_context_str = ""
        self._pipeline.set_history_context(history_context_str)

        result = self._pipeline.run_qa_analysis(
            snapshot_id=snap_id,
            snapshot_comments=snapshot_comments_dicts,
            question=question,
            conversation_context=context_str,
        )

        if not result.success:
            failed_stage = result.failed_stage or RunStage.MAP.value
            if failed_stage == RunStage.MAP.value:
                kind = RunErrorKind.MAP_CHUNK_FAILED.value
            elif failed_stage == RunStage.REDUCE.value:
                kind = RunErrorKind.REDUCE_FAILED.value
            else:
                kind = RunErrorKind.UNKNOWN.value
            detail = result.error_detail or "未知错误"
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

        # G11-G12 证据校验（QA 路径）
        snap_comments_for_evidence = [
            {"selection_key": sc.selection_key,
             "author_name_masked": sc.author_name_masked,
             "content": sc.content,
             "occurred_at": sc.occurred_at}
            for sc in snap_comments
        ]
        ev_result = self._evidence_svc.process_full_qa_analysis(
            map_outputs=result.map_outputs or [],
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
            batch_boundaries=[],
        )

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

        self._run_repo.update_status(run_id, RunStatus.RUNNING.value, patch={
            "error_kind": None,
        })

        for i in range(plan.chunk_count):
            self._run_chunk_repo.upsert_status(
                run_id, i + 1, "succeeded", finished_at=time.time(),
                attempts=result.chunk_attempts.get(i + 1),
            )

        # 持久化 conclusions(type=answer) + citations
        self._persist_qa_results(run_id, snap_id, ev_result)

        # G14 成功
        self._run_repo.update_status(
            run_id, RunStatus.SUCCEEDED.value, patch=build_obs_patch(result),
        )
        return self._finish(run_id, t_start)

    # ----------------------------------------------------------
    # 取消 / 查询
    # ----------------------------------------------------------

    def cancel_run(self, run_id: str) -> bool:
        run = self._run_repo.get(run_id)
        if run is None:
            return False
        from liveinsight.domain.run_state import can_transition
        if run.status not in {RunStatus.QUEUED.value, RunStatus.RUNNING.value}:
            return False
        if not can_transition(run.status, RunStatus.CANCELLED.value):
            return False
        patch = classify_error(
            RunErrorKind.RUN_CANCELLED.value,
            RunStage.MAP.value,
            "用户主动取消",
        )
        self._run_repo.update_status(run_id, RunStatus.CANCELLED.value, patch)
        return True

    def get_run(self, run_id: str) -> Run | None:
        return self._run_repo.get(run_id)

    # ----------------------------------------------------------
    # 内部辅助
    # ----------------------------------------------------------

    def _finish(self, run_id: str, t_start: float) -> Run:
        duration_ms = int((time.time() - t_start) * 1000)
        self._run_repo.update_status(run_id, self._run_repo.get(run_id).status, patch={  # type: ignore[union-attr]
            "finished_at": time.time(),
            "duration_ms": duration_ms,
        })
        return self._run_repo.get(run_id)  # type: ignore[return-value]

    @staticmethod
    def _compute_payload_sha256(selection_keys: list[str]) -> str:
        raw = "\n".join(selection_keys).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def _followup_snapshot_and_context(
        self, run: Run, run_id: str
    ) -> tuple[str, Snapshot | None, list[SnapshotComment] | None]:
        """DEV-31 追问执行前置（§三 规则 3/5 + §四）。

        返回 (conversation_context, 复用快照, 快照评论投影)：
          - 非追问（turn_no < 2 或无线程）→ ("", None, None)：走全新快照流程
          - 首轮快照缺失（被删除/未生成）→ 降级独立单轮（重新冻结快照 +
            不编造上下文，§四）
          - 追问且首轮快照在 → 复用快照 + 上下文（线程内 succeeded 轮次最近
            3 轮"问题 + 回答摘要"，不含评论原文/昵称/证据键，规则 3）
        """
        if (run.turn_no or 1) < 2 or not run.thread_id:
            return "", None, None

        thread_runs = self._run_repo.list_by_thread(run.thread_id)
        first = min(thread_runs, key=lambda r: (r.turn_no or 0)) if thread_runs else None
        snap = self._snap_repo.get(first.snapshot_id) if first and first.snapshot_id else None
        if snap is None:
            return "", None, None
        snap_comments = self._snap_repo.list_comments(snap.snapshot_id)
        if not snap_comments:
            return "", None, None

        turns: list[QATurn] = []
        for r in thread_runs:
            if r.run_id == run_id or r.status != RunStatus.SUCCEEDED.value or not r.question:
                continue
            turns.append(QATurn(
                turn_no=r.turn_no or 0,
                question=r.question,
                answer_summary=self._answer_summary_of(r.run_id) or "",
                status=r.status,
            ))
        return assemble_context(turns), snap, snap_comments

    def _answer_summary_of(self, run_id: str) -> str | None:
        """取一轮回答的摘要（conclusions 表 type=answer 的第一条 summary）。"""
        for c in self._conc_repo.list_by_run(run_id):
            ctype = c.get("type") if isinstance(c, dict) else getattr(c, "type", None)
            summary = c.get("summary") if isinstance(c, dict) else getattr(c, "summary", None)
            if ctype == "answer" and summary:
                return summary
        return None

    # ----------------------------------------------------------
    # 持久化 QA 结果
    # ----------------------------------------------------------

    def _persist_qa_results(
        self,
        run_id: str,
        snapshot_id: str,
        ev_result,
    ) -> None:
        """把 EvidenceService.process_full_qa_analysis 的结果持久化。

        - 清旧结论（重跑同 run_id 时避免 UNIQUE 冲突）
        - 每个 CleanedQA → 一条 conclusion(type=answer, title="回答") + N 条 citation
        """
        self._cit_repo.delete_by_run(run_id)
        self._conc_repo.delete_by_run(run_id)

        # 至少有一个 conclusion（即使所有 answers 都是 insufficient）
        answers = ev_result.cleaned_answers
        if not answers:
            # Reduce 阶段可能返回空 answers → 写一条 evidence_status=insufficient 的结论
            self._conc_repo.create({
                "conclusion_id": f"conc_{run_id[-12:]}_000",
                "run_id": run_id,
                "snapshot_id": snapshot_id,
                "type": "answer",
                "ordinal": 0,
                "title": "回答",
                "summary": "未找到足够证据",
                "salience": None,
                "evidence_status": "insufficient",
                "support_status": "unchecked",
                "created_at": time.time(),
            })
            return

        for ordinal, ans in enumerate(answers):
            conclusion_id = f"conc_{run_id[-12:]}_{ordinal:03d}"
            self._conc_repo.create({
                "conclusion_id": conclusion_id,
                "run_id": run_id,
                "snapshot_id": snapshot_id,
                "type": "answer",
                "ordinal": ordinal,
                "title": "回答",
                "summary": ans.answer_summary or "(无回答摘要)",
                "salience": ans.confidence,  # confidence 映射到 salience 字段
                "evidence_status": ans.evidence_status,
                "support_status": "unchecked",
                "created_at": time.time(),
            })
            # 合法 citations
            for key in ans.evidence_keys:
                self._cit_repo.create({
                    "citation_id": f"cit_{conclusion_id[-8:]}_{key}",
                    "conclusion_id": conclusion_id,
                    "selection_key": key,
                    "status": "valid",
                    "reason": None,
                    "checked_at": time.time(),
                })
            # 非法 citations
            for bad_key in ans.invalid_keys_removed:
                self._cit_repo.create({
                    "citation_id": f"cit_bad_{conclusion_id[-8:]}_{bad_key}",
                    "conclusion_id": conclusion_id,
                    "selection_key": bad_key,
                    "status": "invalid",
                    "reason": "被 EvidenceService 移除（不在快照 selection_key 范围）",
                    "checked_at": time.time(),
                })
