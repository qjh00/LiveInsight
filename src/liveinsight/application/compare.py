"""DEV-32 同房间多场对比：CompareAppService 核心编排。

与 AnalysisAppService 同构的三段式生命周期：
  submit   —— 输入/前置校验（全在创建 run 之前，fail-closed）+ 幂等 + 排队（queued）
  execute  —— running → 组装 prompt → 模型调用 → 证据校验 → 持久化结论/引用 → succeeded/failed
  get      —— 聚合 run + inputs + conclusions + citations + 覆盖率

安全边界（确定性程序实现，不交给提示词）：
  - 数量/去重/同房间/问题长度 由 domain.compare 纯函数校验，不合法直接拒绝、不建 run。
  - 每场必须已有 succeeded 主题分析（run_type="theme_analysis"），否则 ComparePreconditionError。
  - 模型契约错误（contract_error）时**不写任何半成品结论/引用**，run 直接 failed（fail-closed）。
  - 证据引用由 EvidenceService 对多快照逐条核验，无效引用保留但标 invalid（透明可追溯）。
"""
from __future__ import annotations

import json
import time
import uuid

from liveinsight.application.evidence_service import EvidenceService
from liveinsight.application.sessions import resolve_session_ref
from liveinsight.domain.compare import (
    DEFAULT_COMPARE_QUESTION,
    CompareNotFoundError,
    ComparePreconditionError,
    CompareValidationError,
    compare_idempotency_key,
    validate_compare_question,
    validate_no_duplicates,
    validate_same_room,
    validate_session_count,
)
from liveinsight.domain.model_contract import CompareMergeOutput
from liveinsight.domain.prompt_assembler import assemble_compare_prompt
from liveinsight.adapters.prompt_loader import PromptLoader
from liveinsight.ports.model_gateway import ModelGateway
from liveinsight.ports.repositories import (
    CitationRepository,
    CompareRepository,
    ConclusionRepository,
    RunRepository,
    SessionRepository,
    SnapshotRepository,
)

# 终态：execute 对终态 run 直接幂等返回，不重复跑模型
_TERMINAL_STATUSES = ("succeeded", "failed")


def _new_compare_id() -> str:
    return f"cmp_{uuid.uuid4().hex[:12]}"


def _session_sort_key(session) -> float:
    # 场次按时间从早到晚排序（started_at 优先，缺省回退 created_at，再缺省 0）
    return float(getattr(session, "started_at", None)
                 or getattr(session, "created_at", None)
                 or 0)


class CompareAppService:
    def __init__(
        self,
        *,
        compare_repo: CompareRepository,
        session_repo: SessionRepository,
        run_repo: RunRepository,
        snapshot_repo: SnapshotRepository,
        conclusion_repo: ConclusionRepository,
        citation_repo: CitationRepository,
        evidence_svc: EvidenceService,
        model_gateway: ModelGateway,
        prompt_loader: PromptLoader,
    ) -> None:
        self._compare_repo = compare_repo
        self._session_repo = session_repo
        self._run_repo = run_repo
        self._snapshot_repo = snapshot_repo
        self._conclusion_repo = conclusion_repo
        self._citation_repo = citation_repo
        self._evidence_svc = evidence_svc
        self._model_gateway = model_gateway
        self._prompt_loader = prompt_loader

    # ============================================================
    # submit：校验 + 幂等 + 排队（不调用模型）
    # ============================================================
    def submit_compare(
        self,
        session_ids: list[str],
        compare_question: str = "",
        request_id: str | None = None,
    ) -> str:
        # 1) 原始 token 上先做数量 / 去重 / 问题长度校验（未知 token 也要先报数量错误）
        if (err := validate_session_count(session_ids)) is not None:
            raise CompareValidationError(err)
        if (err := validate_no_duplicates(session_ids)) is not None:
            raise CompareValidationError(err)
        if (err := validate_compare_question(compare_question)) is not None:
            raise CompareValidationError(err)

        # 2) 解析场次引用（id 或别名）；任一不存在 → 前置条件失败
        sessions: list = []
        for token in session_ids:
            s = resolve_session_ref(self._session_repo, token)
            if s is None:
                raise ComparePreconditionError(f"场次不存在：{token}")
            sessions.append(s)

        # 3) 同房间硬约束
        if (err := validate_same_room(sessions)) is not None:
            raise CompareValidationError(err)

        # 4) 每场必须已有 succeeded 主题分析（fail-closed：不自动触发分析）
        pairs: list[tuple] = []  # (session, theme_run)
        for s in sessions:
            theme_run = self._run_repo.find_latest_succeeded_theme_by_session(s.session_id)
            if theme_run is None:
                raise ComparePreconditionError(
                    f"场次 {s.session_id} 暂无已完成的主题分析，请先对该场次运行主题分析后再对比"
                )
            pairs.append((s, theme_run))

        # 场次按时间从早到晚排序（与幂等键的顺序无关性一致：执行顺序确定、展示按时间）
        pairs.sort(key=lambda p: _session_sort_key(p[0]))

        room_id = sessions[0].room_id
        real_ids = [s.session_id for s, _ in pairs]

        # 5) 幂等：相同场次集合 + 相同问题 → 同一 run（失败 run 允许重提）
        idem_key = request_id or compare_idempotency_key(real_ids, compare_question)
        existing = self._compare_repo.find_by_request_id(idem_key)
        if existing is not None and existing["status"] not in _TERMINAL_STATUSES:
            # queued/running/interrupted 都复用，不重复创建
            return existing["compare_run_id"]
        if existing is not None and existing["status"] == "succeeded":
            return existing["compare_run_id"]
        # existing is None 或 status=="failed" → 继续创建（failed 允许重提）

        # 6) 创建 queued run（started_at/created_at NOT NULL）
        now = time.time()
        compare_run_id = _new_compare_id()
        self._compare_repo.create_run({
            "compare_run_id": compare_run_id,
            "room_id": room_id,
            "status": "queued",
            "compare_question": compare_question or DEFAULT_COMPARE_QUESTION,
            "request_id": idem_key,
            "started_at": now,
            "created_at": now,
        })

        # 7) 冻结输入快照（ordinal 即时间序）；comment_count 预计算用于覆盖率展示
        input_rows: list[dict] = []
        for ordinal, (s, theme_run) in enumerate(pairs):
            snap_id = getattr(theme_run, "snapshot_id", None)
            comment_count = 0
            if snap_id:
                comments = self._snapshot_repo.list_comments(snap_id)
                comment_count = len(comments)
            input_rows.append({
                "ordinal": ordinal,
                "session_id": s.session_id,
                "session_name": s.name,
                "theme_run_id": theme_run.run_id,
                "snapshot_id": snap_id,
                "coverage_json": None,
                "comment_count": comment_count,
            })
        self._compare_repo.add_inputs(compare_run_id, input_rows)

        return compare_run_id

    # ============================================================
    # execute：模型调用 + 证据校验 + 持久化
    # ============================================================
    def execute_compare(self, compare_run_id: str) -> dict:
        run = self._compare_repo.get_run(compare_run_id)
        if run is None:
            raise CompareNotFoundError(f"对比任务不存在：{compare_run_id}")
        if run["status"] in _TERMINAL_STATUSES:
            return run  # 幂等：终态不重跑

        started_at = run.get("started_at") or time.time()
        self._compare_repo.update_run_status(compare_run_id, "running",
                                             patch={"started_at": started_at})

        # 1) 从冻结输入组装 session_summaries + 各场快照选择键集合
        inputs = self._compare_repo.list_inputs(compare_run_id)
        session_summaries: list[dict] = []
        snapshot_keys: dict[str, set[str]] = {}
        for inp in inputs:
            sid = inp["session_id"]
            themes: list[dict] = []
            for conc in self._conclusion_repo.list_by_run(inp["theme_run_id"]):
                cites = self._citation_repo.list_by_conclusion(conc["conclusion_id"])
                valid_keys = [c["selection_key"] for c in cites if c.get("status") == "valid"]
                themes.append({
                    "label": conc.get("title") or "",
                    "summary": conc.get("summary") or "",
                    "selection_keys": valid_keys,
                })
            session_summaries.append({
                "session_id": sid,
                "session_name": inp.get("session_name") or sid,
                "themes": themes,
            })
            snap_id = inp.get("snapshot_id")
            keys: set[str] = set()
            if snap_id:
                for cm in self._snapshot_repo.list_comments(snap_id):
                    keys.add(cm.selection_key)
            snapshot_keys[sid] = keys

        # 2) 组装提示词 + 调模型（重试在 gateway 内部，这里只透传 attempts）
        entry = self._prompt_loader.load("compare_merge")
        prompt_text = assemble_compare_prompt(
            entry.content, session_summaries,
            compare_question=run.get("compare_question") or "",
        )
        result = self._model_gateway.call_structured(
            prompt_text=prompt_text,
            output_schema=CompareMergeOutput,
            prompt_id="compare_merge",
        )

        if not result.success:
            # fail-closed：模型契约错误时不写任何半成品结论/引用
            self._compare_repo.update_run_status(compare_run_id, "failed", patch={
                "error_kind": result.error_kind,
                "error_stage": "model",
                "finished_at": time.time(),
                "duration_ms": int((time.time() - started_at) * 1000),
            })
            return self._compare_repo.get_run(compare_run_id)

        output = result.parsed
        items_raw = [it.model_dump() for it in output.items]

        # 3) 多快照证据校验（确定性程序：引用必须能在对应场次快照中找到）
        evidence_results = self._evidence_svc.check_compare_items(items_raw, snapshot_keys)

        # 4) 持久化结论（含证据状态）+ 引用（含来源场次，无效也保留）
        now = time.time()
        conclusion_records = [
            {
                "ordinal": idx,
                "category": it["category"],
                "label": it["label"],
                "summary": it["summary"],
                "evidence_status": ev.evidence_status,
                "created_at": now,
            }
            for idx, (it, ev) in enumerate(zip(items_raw, evidence_results))
        ]
        conclusion_ids = self._compare_repo.add_conclusions(compare_run_id, conclusion_records)
        for cid, ev in zip(conclusion_ids, evidence_results):
            for cite in ev.citations:
                self._compare_repo.add_citations(cid, [{
                    "source_session_id": cite.session_id,
                    "selection_key": cite.selection_key,
                    "status": cite.status,
                    "reason": cite.reason,
                    "checked_at": now,
                }])

        # 5) 标记 succeeded + 观测字段（prompt 指纹 / model_id / attempts 留痕，便于复现与追责）
        stage_ms = {
            "model_ms": result.duration_ms,
            "model_attempts": result.attempts,
            "item_count": len(items_raw),
        }
        self._compare_repo.update_run_status(compare_run_id, "succeeded", patch={
            "summary": output.summary,
            "item_count": len(items_raw),
            "model_id": result.model_id,
            "prompt_id": "compare_merge",
            "prompt_version": entry.version,
            "prompt_sha256": entry.sha256,
            "stage_ms_json": json.dumps(stage_ms, ensure_ascii=False),
            "finished_at": now,
            "duration_ms": int((now - started_at) * 1000),
        })
        return self._compare_repo.get_run(compare_run_id)

    # ============================================================
    # get：聚合展示
    # ============================================================
    def get_compare(self, compare_run_id: str) -> dict:
        run = self._compare_repo.get_run(compare_run_id)
        if run is None:
            raise CompareNotFoundError(f"对比任务不存在：{compare_run_id}")
        inputs = self._compare_repo.list_inputs(compare_run_id)
        conclusions = self._compare_repo.list_conclusions(compare_run_id)
        for c in conclusions:
            c["citations"] = self._compare_repo.list_citations_by_conclusion(
                c["compare_conclusion_id"]
            )
        coverage = {
            inp["session_id"]: (inp.get("comment_count") or 0)
            for inp in inputs
        }
        return {
            "compare_run": run,
            "inputs": inputs,
            "conclusions": conclusions,
            "coverage": coverage,
        }

    # ============================================================
    # 兜底：后台执行逃逸异常时落 failed（供 safe_execute_compare 调用）
    # ============================================================
    def mark_failed(
        self,
        compare_run_id: str,
        *,
        error_kind: str,
        stage: str,
        detail_masked: str | None = None,
    ) -> None:
        """把 run 标记为 failed（不抛异常）。用于后台任务兜底，避免永久停留 running。"""
        self._compare_repo.update_run_status(compare_run_id, "failed", patch={
            "error_kind": error_kind,
            "error_stage": stage,
            "error_detail_masked": detail_masked,
            "finished_at": time.time(),
        })


def safe_execute_compare(service: "CompareAppService", compare_run_id: str) -> None:
    """后台执行包装：任何未捕获异常都落 FAILED，不永久停留 running。

    与 analysis.safe_execute 同口径；detail 经 redact_detail 脱敏（不泄露原始异常全文）。
    execute_compare 内部已处理模型契约错误（fail-closed），这里只兜住逃逸的意外异常。
    """
    try:
        service.execute_compare(compare_run_id)
    except Exception as exc:  # noqa: BLE001 —— 后台任务兜底，绝不外泄
        from liveinsight.domain.model_contract import redact_detail
        try:
            service.mark_failed(
                compare_run_id,
                error_kind="UNEXPECTED",
                stage="compare",
                detail_masked=redact_detail(f"{type(exc).__name__}: {exc}"),
            )
        except Exception:
            pass
