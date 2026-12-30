"""Map-Reduce 分析管线（应用层）。

职责：编排 ChunkPlanner → Map 各块（并发）→ Reduce 合并（串行）→ 返回 AnalysisResult。

这是**首次真正把提示词 + 模型 + 分块串成一条完整管线**的地方。
Pipeline 不知道底层是 HttpModelGateway 还是 FakeModelGateway——只认 ModelGateway Protocol。
Pipeline 不知道提示词在哪个文件——只认 prompt_id + PromptLoader。
Pipeline 不知道分块参数——只认 Settings 里的 analysis_chunk_* 配置。

块级失败 → 整次运行失败，不展示部分结果。
块级状态写入 run_chunks 表（queued → running → succeeded/failed）。
"""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor, Future, as_completed
from dataclasses import dataclass, field, replace
from typing import Any

from liveinsight.config import Settings
from liveinsight.domain.chunking import (
    ChunkPlan,
    chunk_plan,
    ChunkPlanExceedsLimitError,
)
from liveinsight.domain.errors import (
    DomainError,
    SnapshotNotFoundError,
    SnapshotCorruptError,
)
from liveinsight.domain.model_contract import (
    ModelCallResult,
    ModelErrorKind,
    ThemeMapOutput,
    ThemeMergeOutput,
    QAMapOutput,
    QAMergeOutput,
    redact_detail,
)
from liveinsight.domain.prompt_assembler import (
    assemble_map_prompt,
    assemble_reduce_prompt,
    combine_prompt_fingerprints,
    prompt_fingerprint,
)
from liveinsight.ports.model_gateway import ModelGateway


# ============================================================
# 错误
# ============================================================

class AnalysisPipelineError(DomainError):
    """分析管线错误基类。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(code, message)


class MapChunkFailedError(AnalysisPipelineError):
    """某块 Map 阶段失败（整次运行失败）。"""

    def __init__(self, chunk_no: int, error_kind: ModelErrorKind, detail: str) -> None:
        self.chunk_no = chunk_no
        self.error_kind = error_kind
        self.detail = detail
        super().__init__(
            "MAP_CHUNK_FAILED",
            f"第 {chunk_no} 块 Map 失败 [{error_kind.value}]: {detail}",
        )


class ReduceFailedError(AnalysisPipelineError):
    """Reduce 阶段失败。"""

    def __init__(self, error_kind: ModelErrorKind, detail: str) -> None:
        self.error_kind = error_kind
        self.detail = detail
        super().__init__(
            "REDUCE_FAILED",
            f"Reduce 合并失败 [{error_kind.value}]: {detail}",
        )


class SnapshotEmptyError(AnalysisPipelineError):
    """snapshot analyzed_count == 0 → 短路，不调模型。"""

    def __init__(self, snapshot_id: str) -> None:
        self.snapshot_id = snapshot_id
        super().__init__(
            "SNAPSHOT_EMPTY",
            f"快照 {snapshot_id} 无评论，跳过分析",
        )


# ============================================================
# AnalysisResult
# ============================================================

@dataclass
class AnalysisResult:
    """一次分析运行的完整结果（成功或失败都返回）。"""
    success: bool
    snapshot_id: str
    chunk_plan: ChunkPlan | None
    map_outputs: list[dict] | None    # 每块 Map 的 JSON 输出（dict）
    reduce_output: dict | None        # Reduce 的 JSON 输出（dict）
    model_id: str
    chunk_failed: int | None = None   # 失败块号（Map 失败）
    failed_stage: str | None = None   # "map" / "reduce"
    error_kind: ModelErrorKind | None = None
    error_detail: str | None = None
    duration_ms: int = 0
    fake: bool = False                # 假模型标记
    stage_ms: dict = field(default_factory=dict)  # DEV-27 T6 PERF：chunk_plan/map/reduce 阶段 wall_ms
    chunk_attempts: dict = field(default_factory=dict)  # S5 观测（REQ-29-05）：chunk_no -> 真实模型调用次数
    prompt_info: dict = field(default_factory=dict)  # S5 观测：{"map": {prompt_id,version,sha256}, "merge": {...}}
    chunk_outcomes: dict = field(default_factory=dict)  # DEV-44：chunk_no -> {status, attempts, error_kind} 实际块级结果


def build_obs_patch(result: AnalysisResult) -> dict:
    """S5 观测（REQ-29-05）：结果观测字段 → runs 表 patch（model_id + map/merge 提示词版本与指纹）。

    供 analysis/qa 执行收尾写运行记录；缺项不写（不覆盖既有值）。
    """
    info = getattr(result, "prompt_info", None) or {}
    patch: dict = {}
    mid = getattr(result, "model_id", None)
    if mid and mid != "unknown":
        patch["model_id"] = mid
    for role, id_key, ver_key, sha_key, assembled_key in (
        ("map", "prompt_id", "prompt_version", "prompt_sha256", "prompt_assembled_sha256"),
        ("merge", "merge_prompt_id", "merge_prompt_version", "merge_prompt_sha256", "merge_prompt_assembled_sha256"),
    ):
        meta = info.get(role) or {}
        if meta.get("prompt_id"):
            patch[id_key] = meta["prompt_id"]
        if meta.get("version") is not None:
            patch[ver_key] = str(meta["version"])
        if meta.get("sha256"):
            patch[sha_key] = meta["sha256"]
        if meta.get("assembled_sha256"):
            patch[assembled_key] = meta["assembled_sha256"]
    return patch


# ============================================================
# AnalysisPipeline 主体
# ============================================================

class AnalysisPipeline:
    """Map-Reduce 分析管线（主题分析 + 问答分析）。

    依赖注入（全部走端口，不硬绑定实现）：
      - model_gateway: HttpModelGateway | FakeModelGateway
      - prompt_loader: PromptLoader（可选；MVP 允许直接传 prompt_text 绕开）
      - settings: Settings（分块参数 / 并发参数）
    """

    def __init__(
        self,
        model_gateway: ModelGateway,
        settings: Settings,
        prompt_loader: Any | None = None,
        history_context: str = "",
    ) -> None:
        self._gw = model_gateway
        self._settings = settings
        self._prompt_loader = prompt_loader
        # DEV-34 RAG：历史参考上下文（注入 prompt；空时不影响旧 prompt）
        self._history_context = history_context or ""

    def set_history_context(self, history: str) -> None:
        """DEV-34 RAG：每次 run 前设置历史上下文（串行执行安全）。"""
        self._history_context = history or ""

    # ----------------------------------------------------------
    # S5 观测（REQ-29-05）：结果补写观测字段
    # ----------------------------------------------------------

    @staticmethod
    def _chunk_outcome(result: ModelCallResult) -> dict:
        """统一块级实际结果，供外层在整次失败时保留已成功块的真实状态。"""
        error_kind = None
        if not result.success and result.error_kind is not None:
            error_kind = getattr(result.error_kind, "value", str(result.error_kind))
        return {
            "status": "succeeded" if result.success else "failed",
            "attempts": result.attempts,
            "error_kind": error_kind,
        }

    def _stamp_observability(self, result: AnalysisResult, obs: dict, *, map_id: str, merge_id: str) -> AnalysisResult:
        """统一补写：chunk_attempts（每块真实调用次数）、prompt_info（map/merge 提示词版本与指纹）、
        model_id（取块级真实值：真实=模型名、假模型=fake，供运行记录区分真实/模拟）。"""
        result.chunk_attempts = obs.get("chunk_attempts", {})
        result.chunk_outcomes = obs.get("chunk_outcomes", {})
        result.prompt_info = self._prompt_info(map_id=map_id, merge_id=merge_id, obs=obs)
        if obs.get("model_id"):
            result.model_id = obs["model_id"]
        return result

    def _prompt_info(self, *, map_id: str, merge_id: str, obs: dict | None = None) -> dict:
        """map/merge 两套提示词的 (id, active 版本, SHA-256) + DEV-38 拼装后指纹；加载失败只降级观测。"""
        obs = obs or {}
        map_chunk_hashes = obs.get("map_assembled_sha256") or {}
        assembled_map = combine_prompt_fingerprints(map_chunk_hashes) if map_chunk_hashes else None
        assembled_merge = obs.get("merge_assembled_sha256")
        info: dict = {}
        for role, pid in (("map", map_id), ("merge", merge_id)):
            entry = None
            if self._prompt_loader is not None:
                try:
                    entry = self._prompt_loader.load(pid)
                except Exception:  # noqa: BLE001 - 观测缺版本不得让分析失败
                    entry = None
            info[role] = {
                "prompt_id": pid,
                "version": getattr(entry, "version", None),
                "sha256": getattr(entry, "sha256", None),
                "assembled_sha256": assembled_map if role == "map" else assembled_merge,
            }
        return info

    # ----------------------------------------------------------
    # 主题分析主入口
    # ----------------------------------------------------------

    def run_theme_analysis(
        self,
        snapshot_id: str,
        snapshot_comments: list[dict],
        *,
        run_id: str | None = None,
        run_chunk_repo: Any | None = None,
    ) -> AnalysisResult:
        """对一个快照跑完整的 Map-Reduce 主题分析。

        参数：
          - snapshot_id: 快照 ID
          - snapshot_comments: 快照评论（必须已按 occurred_at + selection_key 稳定排序）
          - run_id: 运行 ID（用于写 run_chunks 表；None 则跳过持久化）
          - run_chunk_repo: RunChunkRepository（用于写块级状态；None 则跳过持久化）

        返回：AnalysisResult（含 S5 观测字段：chunk_attempts / prompt_info / model_id）
        """
        obs: dict = {}
        result = self._run_theme_impl(snapshot_id, snapshot_comments, run_id, run_chunk_repo, obs)
        return self._stamp_observability(result, obs, map_id="theme_map", merge_id="theme_merge")

    def _run_theme_impl(self, snapshot_id, snapshot_comments, run_id, run_chunk_repo, _obs):
        t_start = time.time()

        # 1. 空快照 → 短路，不调模型
        if not snapshot_comments:
            return AnalysisResult(
                success=False,
                snapshot_id=snapshot_id,
                chunk_plan=None,
                map_outputs=None,
                reduce_output=None,
                model_id="unknown",
                failed_stage="validate",
                error_kind=None,
                error_detail="快照无评论，跳过分析",
                duration_ms=0,
                fake=getattr(self._gw, "fake", False),
            )

        # 2. 分块规划
        total = len(snapshot_comments)
        t_stage = time.time()
        try:
            plan = chunk_plan(
                total,
                target=self._settings.analysis_chunk_target,
                cap=self._settings.analysis_chunk_cap,
                max_chunks=self._settings.analysis_chunk_max_count,
            )
        except ChunkPlanExceedsLimitError as e:
            return AnalysisResult(
                success=False,
                snapshot_id=snapshot_id,
                chunk_plan=None,
                map_outputs=None,
                reduce_output=None,
                model_id="unknown",
                failed_stage="chunk_plan",
                error_kind=None,
                error_detail=redact_detail(str(e)),
                duration_ms=0,
                fake=getattr(self._gw, "fake", False),
            )
        stage_ms: dict = {"chunk_plan": int((time.time() - t_stage) * 1000)}

        # 3. 初始化 run_chunks 表（queued）
        if run_id and run_chunk_repo:
            chunks_init = []
            for i, (start, end) in enumerate(plan.ranges):
                chunks_init.append({
                    "chunk_no": i + 1,
                    "from_at": start,
                    "to_at": end,
                    "comment_count": end - start,
                })
            run_chunk_repo.create_many(run_id, chunks_init)

        # 4. Map 阶段（每块并发）
        t_stage = time.time()
        map_results: list[ModelCallResult] = []
        failed_chunk_no: int | None = None
        failed_result: ModelCallResult | None = None

        # 用 ThreadPoolExecutor 控制并发
        concurrency = max(1, self._settings.analysis_map_concurrency)
        with ThreadPoolExecutor(max_workers=concurrency) as executor:
            future_to_chunk: dict[Future, int] = {}
            for i, (start, end) in enumerate(plan.ranges):
                chunk_no = i + 1
                chunk_comments = snapshot_comments[start:end]
                future = executor.submit(
                    self._map_chunk,
                    snapshot_id=snapshot_id,
                    chunk_no=chunk_no,
                    chunk_count=plan.chunk_count,
                    chunk_comments=chunk_comments,
                    run_id=run_id,
                    run_chunk_repo=run_chunk_repo,
                )
                future_to_chunk[future] = chunk_no

            for future in as_completed(future_to_chunk):
                chunk_no = future_to_chunk[future]
                try:
                    result = future.result()
                except Exception as exc:
                    # 未知异常（不应该发生，_map_chunk 内部已 try/except）
                    result = ModelCallResult(
                        success=False, parsed=None,
                        error_kind=ModelErrorKind.UNKNOWN,
                        attempts=0, duration_ms=0,
                        model_id="unknown", fake=getattr(self._gw, "fake", False),
                        error_detail=redact_detail(f"块执行异常: {type(exc).__name__} {exc}"),
                    )

                map_results.append(result)
                # S5 观测：每块真实调用次数 + 块级真实 model_id（真实=模型名 / 假模型=fake）
                _obs.setdefault("chunk_attempts", {})[chunk_no] = result.attempts
                _obs.setdefault("chunk_outcomes", {})[chunk_no] = self._chunk_outcome(result)
                if getattr(result, "assembled_prompt_sha256", None):
                    _obs.setdefault("map_assembled_sha256", {})[chunk_no] = result.assembled_prompt_sha256
                if result.model_id and result.model_id != "unknown":
                    _obs.setdefault("model_id", result.model_id)
                if not result.success and failed_chunk_no is None:
                    # 记录第一个失败的块；继续等待其他块完成（让它们也有状态写入）
                    failed_chunk_no = chunk_no
                    failed_result = result

        stage_ms["map"] = int((time.time() - t_stage) * 1000)

        # 5. 任一块失败 → 整次失败，不做 Reduce
        if failed_chunk_no is not None:
            return AnalysisResult(
                success=False,
                snapshot_id=snapshot_id,
                chunk_plan=plan,
                map_outputs=None,
                reduce_output=None,
                model_id=getattr(self._gw, "_settings", None).model_id if hasattr(self._gw, "_settings") else "unknown",
                chunk_failed=failed_chunk_no,
                failed_stage="map",
                error_kind=failed_result.error_kind if failed_result else ModelErrorKind.UNKNOWN,
                error_detail=failed_result.error_detail or failed_result.error_kind.value if failed_result else "unknown",
                duration_ms=int((time.time() - t_start) * 1000),
                fake=getattr(self._gw, "fake", False),
                stage_ms=stage_ms,
            )

        # 6. Reduce 阶段（串行）
        t_stage = time.time()
        try:
            reduce_output = self._reduce_theme(
                snapshot_id=snapshot_id,
                chunk_count=plan.chunk_count,
                map_results=map_results,
                _obs=_obs,
            )
        except ReduceFailedError as e:
            stage_ms["reduce"] = int((time.time() - t_stage) * 1000)
            return AnalysisResult(
                success=False,
                snapshot_id=snapshot_id,
                chunk_plan=plan,
                map_outputs=[r.parsed.model_dump() for r in map_results],
                reduce_output=None,
                model_id="unknown",
                failed_stage="reduce",
                error_kind=e.error_kind,
                error_detail=redact_detail(str(e)),
                duration_ms=int((time.time() - t_start) * 1000),
                fake=getattr(self._gw, "fake", False),
                stage_ms=stage_ms,
            )
        stage_ms["reduce"] = int((time.time() - t_stage) * 1000)

        # 7. 成功返回
        return AnalysisResult(
            success=True,
            snapshot_id=snapshot_id,
            chunk_plan=plan,
            map_outputs=[r.parsed.model_dump() for r in map_results],
            reduce_output=reduce_output,
            model_id=getattr(self._gw, "_settings", None).model_id if hasattr(self._gw, "_settings") else getattr(self._gw, "model_id", "unknown"),
            failed_stage=None,
            error_kind=None,
            error_detail=None,
            duration_ms=int((time.time() - t_start) * 1000),
            fake=getattr(self._gw, "fake", False),
            stage_ms=stage_ms,
        )

    # ----------------------------------------------------------
    # QA 问答主入口（与 run_theme_analysis 对称）
    # ----------------------------------------------------------

    def run_qa_analysis(
        self,
        snapshot_id: str,
        snapshot_comments: list[dict],
        question: str,
        *,
        run_id: str | None = None,
        run_chunk_repo: Any | None = None,
        conversation_context: str = "",
    ) -> AnalysisResult:
        """对一个快照跑完整的 Map-Reduce 问答分析。

        参数：
          - snapshot_id: 快照 ID
          - snapshot_comments: 快照评论（已按 occurred_at + selection_key 稳定排序）
          - question: 用户问题
          - run_id / run_chunk_repo: 可选，用于写块级状态
          - conversation_context: DEV-31 多轮追问前文上下文（"问题+回答摘要"文本块，
            首轮为空串）；经模板变量白名单注入 qa_map/qa_reduce 提示词，
            仅作指代解析，不作证据来源（提示词硬约束兜底）

        返回：AnalysisResult（map_outputs 是 QAMapOutput dict 列表，reduce_output 是 QAMergeOutput dict；含 S5 观测字段）
        """
        obs: dict = {}
        result = self._run_qa_impl(
            snapshot_id, snapshot_comments, question, run_id, run_chunk_repo, obs,
            conversation_context=conversation_context,
        )
        return self._stamp_observability(result, obs, map_id="qa_map", merge_id="qa_reduce")

    def _run_qa_impl(self, snapshot_id, snapshot_comments, question, run_id, run_chunk_repo, _obs,
                     conversation_context: str = ""):
        t_start = time.time()

        # 1. 空快照 → 短路
        if not snapshot_comments:
            return AnalysisResult(
                success=False,
                snapshot_id=snapshot_id,
                chunk_plan=None,
                map_outputs=None,
                reduce_output=None,
                model_id="unknown",
                failed_stage="validate",
                error_kind=None,
                error_detail="快照无评论，跳过分析",
                duration_ms=0,
                fake=getattr(self._gw, "fake", False),
            )

        # 2. 分块规划（复用主题分析的 chunk_plan）
        total = len(snapshot_comments)
        t_stage = time.time()
        try:
            plan = chunk_plan(
                total,
                target=self._settings.analysis_chunk_target,
                cap=self._settings.analysis_chunk_cap,
                max_chunks=self._settings.analysis_chunk_max_count,
            )
        except ChunkPlanExceedsLimitError as e:
            return AnalysisResult(
                success=False,
                snapshot_id=snapshot_id,
                chunk_plan=None,
                map_outputs=None,
                reduce_output=None,
                model_id="unknown",
                failed_stage="chunk_plan",
                error_kind=None,
                error_detail=redact_detail(str(e)),
                duration_ms=0,
                fake=getattr(self._gw, "fake", False),
            )
        stage_ms: dict = {"chunk_plan": int((time.time() - t_stage) * 1000)}

        # 3. 初始化 run_chunks
        if run_id and run_chunk_repo:
            chunks_init = []
            for i, (start, end) in enumerate(plan.ranges):
                chunks_init.append({
                    "chunk_no": i + 1,
                    "from_at": start,
                    "to_at": end,
                    "comment_count": end - start,
                })
            run_chunk_repo.create_many(run_id, chunks_init)

        # 4. Map 阶段（QA 专用单块方法）
        t_stage = time.time()
        map_results: list[ModelCallResult] = []
        failed_chunk_no: int | None = None
        failed_result: ModelCallResult | None = None

        concurrency = max(1, self._settings.analysis_map_concurrency)
        with ThreadPoolExecutor(max_workers=concurrency) as executor:
            future_to_chunk: dict[Future, int] = {}
            for i, (start, end) in enumerate(plan.ranges):
                chunk_no = i + 1
                chunk_comments = snapshot_comments[start:end]
                future = executor.submit(
                    self._map_chunk_qa,
                    snapshot_id=snapshot_id,
                    chunk_no=chunk_no,
                    chunk_count=plan.chunk_count,
                    chunk_comments=chunk_comments,
                    question=question,
                    run_id=run_id,
                    run_chunk_repo=run_chunk_repo,
                    conversation_context=conversation_context,
                )
                future_to_chunk[future] = chunk_no

            for future in as_completed(future_to_chunk):
                chunk_no = future_to_chunk[future]
                try:
                    result = future.result()
                except Exception as exc:
                    result = ModelCallResult(
                        success=False, parsed=None,
                        error_kind=ModelErrorKind.UNKNOWN,
                        attempts=0, duration_ms=0,
                        model_id="unknown", fake=getattr(self._gw, "fake", False),
                        error_detail=redact_detail(f"块执行异常: {type(exc).__name__} {exc}"),
                    )

                map_results.append(result)
                # S5 观测：每块真实调用次数 + 块级真实 model_id（真实=模型名 / 假模型=fake）
                _obs.setdefault("chunk_attempts", {})[chunk_no] = result.attempts
                _obs.setdefault("chunk_outcomes", {})[chunk_no] = self._chunk_outcome(result)
                if getattr(result, "assembled_prompt_sha256", None):
                    _obs.setdefault("map_assembled_sha256", {})[chunk_no] = result.assembled_prompt_sha256
                if result.model_id and result.model_id != "unknown":
                    _obs.setdefault("model_id", result.model_id)
                if not result.success and failed_chunk_no is None:
                    failed_chunk_no = chunk_no
                    failed_result = result

        stage_ms["map"] = int((time.time() - t_stage) * 1000)

        # 5. 任一块失败 → 整次失败
        if failed_chunk_no is not None:
            return AnalysisResult(
                success=False,
                snapshot_id=snapshot_id,
                chunk_plan=plan,
                map_outputs=None,
                reduce_output=None,
                model_id=getattr(self._gw, "_settings", None).model_id if hasattr(self._gw, "_settings") else "unknown",
                chunk_failed=failed_chunk_no,
                failed_stage="map",
                error_kind=failed_result.error_kind if failed_result else ModelErrorKind.UNKNOWN,
                error_detail=failed_result.error_detail or failed_result.error_kind.value if failed_result else "unknown",
                duration_ms=int((time.time() - t_start) * 1000),
                fake=getattr(self._gw, "fake", False),
                stage_ms=stage_ms,
            )

        # 6. Reduce 阶段（QA 专用）
        t_stage = time.time()
        try:
            reduce_output = self._reduce_qa(
                snapshot_id=snapshot_id,
                chunk_count=plan.chunk_count,
                map_results=map_results,
                question=question,
                conversation_context=conversation_context,
                _obs=_obs,
            )
        except ReduceFailedError as e:
            stage_ms["reduce"] = int((time.time() - t_stage) * 1000)
            return AnalysisResult(
                success=False,
                snapshot_id=snapshot_id,
                chunk_plan=plan,
                map_outputs=[r.parsed.model_dump() for r in map_results],
                reduce_output=None,
                model_id="unknown",
                failed_stage="reduce",
                error_kind=e.error_kind,
                error_detail=redact_detail(str(e)),
                duration_ms=int((time.time() - t_start) * 1000),
                fake=getattr(self._gw, "fake", False),
                stage_ms=stage_ms,
            )
        stage_ms["reduce"] = int((time.time() - t_stage) * 1000)

        # 7. 成功返回
        return AnalysisResult(
            success=True,
            snapshot_id=snapshot_id,
            chunk_plan=plan,
            map_outputs=[r.parsed.model_dump() for r in map_results],
            reduce_output=reduce_output,
            model_id=getattr(self._gw, "_settings", None).model_id if hasattr(self._gw, "_settings") else getattr(self._gw, "model_id", "unknown"),
            failed_stage=None,
            error_kind=None,
            error_detail=None,
            duration_ms=int((time.time() - t_start) * 1000),
            fake=getattr(self._gw, "fake", False),
            stage_ms=stage_ms,
        )

    # ----------------------------------------------------------
    # 内部：QA 单块 Map
    # ----------------------------------------------------------

    def _map_chunk_qa(
        self,
        snapshot_id: str,
        chunk_no: int,
        chunk_count: int,
        chunk_comments: list[dict],
        question: str,
        run_id: str | None,
        run_chunk_repo: Any | None,
        conversation_context: str = "",
    ) -> ModelCallResult:
        """QA Map 单块：调 qa_map 提示词 + QAMapOutput schema。"""
        t_start = time.time()

        if run_id and run_chunk_repo:
            run_chunk_repo.upsert_status(
                run_id=run_id, chunk_no=chunk_no,
                status="running", started_at=t_start,
            )

        try:
            selection_keys = [
                c.get("selection_key") or c.get("comment_id", f"c{chunk_no}")
                for c in chunk_comments
            ]

            template = ""
            if self._prompt_loader:
                entry = self._prompt_loader.load("qa_map")
                template = entry.content
            prompt_text = assemble_map_prompt(
                template=template or "{comments_block}",
                chunk_comments=chunk_comments,
                selection_keys_in_chunk=selection_keys,
                snapshot_id=snapshot_id,
                chunk_index=chunk_no,
                chunk_count=chunk_count,
                user_question=question,
                conversation_context=conversation_context,
            )

            result = self._gw.call_structured(
                prompt_text=prompt_text,
                output_schema=QAMapOutput,
                chunk_no=chunk_no,
                chunk_count=chunk_count,
                prompt_id="qa_map",
            )
            result = replace(result, assembled_prompt_sha256=prompt_fingerprint(prompt_text))

            finished = time.time()
            if run_id and run_chunk_repo:
                run_chunk_repo.upsert_status(
                    run_id=run_id, chunk_no=chunk_no,
                    status="succeeded" if result.success else "failed",
                    attempts=result.attempts,
                    error_kind=result.error_kind.value if result.error_kind else None,
                    started_at=t_start,
                    finished_at=finished,
                )

            return result

        except Exception as exc:
            # 保留异常类型与信息（脱敏），禁止裸吞（与 theme Map 同纪律）
            finished = time.time()
            if run_id and run_chunk_repo:
                run_chunk_repo.upsert_status(
                    run_id=run_id, chunk_no=chunk_no,
                    status="failed",
                    attempts=0,
                    error_kind=ModelErrorKind.UNKNOWN.value,
                    started_at=t_start,
                    finished_at=finished,
                )
            return ModelCallResult(
                success=False, parsed=None,
                error_kind=ModelErrorKind.UNKNOWN,
                error_detail=redact_detail(f"{type(exc).__name__}: {exc}"),
                attempts=0,
                duration_ms=int((finished - t_start) * 1000),
                model_id="unknown",
                fake=getattr(self._gw, "fake", False),
            )

    # ----------------------------------------------------------
    # 内部：QA Reduce 阶段
    # ----------------------------------------------------------

    def _reduce_qa(
        self,
        snapshot_id: str,
        chunk_count: int,
        map_results: list[ModelCallResult],
        question: str,
        conversation_context: str = "",
        _obs: dict | None = None,
    ) -> dict:
        """QA Reduce：调 qa_reduce 提示词 + QAMergeOutput schema。"""
        map_outputs_str = []
        for r in map_results:
            if r.parsed is None:
                raise ReduceFailedError(
                    ModelErrorKind.UNKNOWN,
                    f"QA Map 结果无 parsed 但 success=True（内部不一致）",
                )
            map_outputs_str.append(json.dumps(r.parsed.model_dump(), ensure_ascii=False))

        template = ""
        if self._prompt_loader:
            entry = self._prompt_loader.load("qa_reduce")
            template = entry.content
        prompt_text = assemble_reduce_prompt(
            template=template or "{qa_summaries}",
            map_outputs=map_outputs_str,
            snapshot_id=snapshot_id,
            chunk_count=chunk_count,
            user_question=question,
            conversation_context=conversation_context,
            history_context=self._history_context,
        )
        if _obs is not None:
            _obs["merge_assembled_sha256"] = prompt_fingerprint(prompt_text)

        result = self._gw.call_structured(
            prompt_text=prompt_text,
            output_schema=QAMergeOutput,
            prompt_id="qa_reduce",
        )

        if not result.success:
            raise ReduceFailedError(
                result.error_kind or ModelErrorKind.UNKNOWN,
                result.error_kind.value if result.error_kind else "unknown error",
            )

        return result.parsed.model_dump()

    # ----------------------------------------------------------
    # 内部：单块 Map（主题分析）
    # ----------------------------------------------------------

    def _map_chunk(
        self,
        snapshot_id: str,
        chunk_no: int,
        chunk_count: int,
        chunk_comments: list[dict],
        run_id: str | None,
        run_chunk_repo: Any | None,
    ) -> ModelCallResult:
        """单块 Map：状态迁移 queued→running→succeeded/failed → 调模型 → 返回 ModelCallResult。"""
        t_start = time.time()

        # 状态 queued → running
        if run_id and run_chunk_repo:
            run_chunk_repo.upsert_status(
                run_id=run_id, chunk_no=chunk_no,
                status="running", started_at=t_start,
            )

        try:
            # 构造 selection_keys
            selection_keys = [
                c.get("selection_key") or c.get("comment_id", f"c{chunk_no}")
                for c in chunk_comments
            ]

            # 组装提示词
            # MVP 简化：直接传空字符串模板（FakeModelGateway 不关心模板）
            # 真实管线应该从 PromptLoader.load("theme_map") 拿模板
            template = ""
            if self._prompt_loader:
                entry = self._prompt_loader.load("theme_map")
                template = entry.content
            prompt_text = assemble_map_prompt(
                template=template or "{comments_block}",
                chunk_comments=chunk_comments,
                selection_keys_in_chunk=selection_keys,
                snapshot_id=snapshot_id,
                chunk_index=chunk_no,
                chunk_count=chunk_count,
                history_context=self._history_context,
            )

            # 调模型
            result = self._gw.call_structured(
                prompt_text=prompt_text,
                output_schema=ThemeMapOutput,
                chunk_no=chunk_no,
                chunk_count=chunk_count,
                prompt_id="theme_map",
            )
            result = replace(result, assembled_prompt_sha256=prompt_fingerprint(prompt_text))

            # 状态 running → succeeded / failed
            finished = time.time()
            if run_id and run_chunk_repo:
                run_chunk_repo.upsert_status(
                    run_id=run_id, chunk_no=chunk_no,
                    status="succeeded" if result.success else "failed",
                    attempts=result.attempts,
                    error_kind=result.error_kind.value if result.error_kind else None,
                    started_at=t_start,
                    finished_at=finished,
                )

            return result

        except Exception as exc:
            # 任何意外异常 → 标记失败；必须保留异常类型与信息（脱敏），
            # 禁止裸吞——否则真实装配缺陷被盖成 UNKNOWN 黑盒（2026-12-10 冒烟教训）
            finished = time.time()
            if run_id and run_chunk_repo:
                run_chunk_repo.upsert_status(
                    run_id=run_id, chunk_no=chunk_no,
                    status="failed",
                    attempts=0,
                    error_kind=ModelErrorKind.UNKNOWN.value,
                    started_at=t_start,
                    finished_at=finished,
                )
            return ModelCallResult(
                success=False,
                parsed=None,
                error_kind=ModelErrorKind.UNKNOWN,
                error_detail=redact_detail(f"{type(exc).__name__}: {exc}"),
                attempts=0,
                duration_ms=int((finished - t_start) * 1000),
                model_id="unknown",
                fake=getattr(self._gw, "fake", False),
            )

    # ----------------------------------------------------------
    # 内部：Reduce 阶段（串行）
    # ----------------------------------------------------------

    def _reduce_theme(
        self,
        snapshot_id: str,
        chunk_count: int,
        map_results: list[ModelCallResult],
        _obs: dict | None = None,
    ) -> dict:
        """Reduce 合并各块 Map 结果 → ThemeMergeOutput。

        前置条件：所有 map_results.success == True（调用方已保证）。
        """
        # 拼各块 Map 的 JSON 输出（字符串）
        map_outputs_str = []
        for r in map_results:
            if r.parsed is None:
                raise ReduceFailedError(
                    ModelErrorKind.UNKNOWN,
                    f"Map 结果无 parsed 但 success=True（内部不一致）",
                )
            map_outputs_str.append(json.dumps(r.parsed.model_dump(), ensure_ascii=False))

        # 组装 Reduce 提示词
        template = ""
        if self._prompt_loader:
            entry = self._prompt_loader.load("theme_merge")
            template = entry.content
        prompt_text = assemble_reduce_prompt(
            template=template or "{theme_summaries}",
            map_outputs=map_outputs_str,
            snapshot_id=snapshot_id,
            chunk_count=chunk_count,
            history_context=self._history_context,
        )
        if _obs is not None:
            _obs["merge_assembled_sha256"] = prompt_fingerprint(prompt_text)

        # 调模型
        result = self._gw.call_structured(
            prompt_text=prompt_text,
            output_schema=ThemeMergeOutput,
            prompt_id="theme_merge",
        )

        if not result.success:
            raise ReduceFailedError(
                result.error_kind or ModelErrorKind.UNKNOWN,
                result.error_kind.value if result.error_kind else "unknown error",
            )

        return result.parsed.model_dump()
