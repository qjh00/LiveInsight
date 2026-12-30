"""证据校验与覆盖声明的应用层编排。

职责：
  1. 编排 domain/evidence.py 的 Map 块边界校验 + Reduce 并集边界校验
  2. 清洗模型输出的 themes（移除非法 evidence_keys，标记 insufficient）
  3. 编排 domain/coverage.py 的 build_coverage_declaration
  4. 汇总 violations 统计

这是一个**无状态服务**——不保存任何运行时数据；所有输入由调用方（DEV-13 AnalysisAppService）传入。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from liveinsight.domain.chunking import ChunkPlan
from liveinsight.domain.coverage import (
    BatchBoundary,
    CoverageDeclaration,
    build_coverage_declaration,
)
from liveinsight.domain.evidence import (
    CompareItemEvidenceResult,
    EvidenceCheckResult,
    EvidenceItemResult,
    EvidenceStatus,
    check_compare_evidence,
    check_map_evidence,
    check_reduce_evidence,
    dedupe_preserve_order,
)


# ============================================================
# 输出结构
# ============================================================

@dataclass
class CleanedTheme:
    """清洗后的主题（Reduce 阶段用）。

    和模型原始 ThemeItem dict 不同：这里显式携带 evidence_status 和 valid_keys/invalid_keys，
    让渲染层/报告层不需要再自己重跑校验。
    """
    theme_id: str
    label: str
    summary: str
    evidence_keys: list[str]              # 仅合法的 evidence_keys（去重 + 块内/并集内）
    evidence_status: str                  # "valid" / "insufficient"
    invalid_keys_removed: list[str]       # 被移除的非法 key
    salience: str | None = None

    @property
    def has_valid_evidence(self) -> bool:
        return self.evidence_status == "valid"


@dataclass
class CleanedQA:
    """清洗后的问答项（QA 分析 Reduce 阶段用）。"""
    question: str
    answer_summary: str
    evidence_keys: list[str]
    evidence_status: str
    invalid_keys_removed: list[str]
    confidence: str | None = None


@dataclass
class EvidenceProcessingResult:
    """一次完整的证据校验 + 覆盖声明结果。"""
    # 校验汇总
    map_checks: list[EvidenceCheckResult]     # 每块的 Map 校验结果
    reduce_check: EvidenceCheckResult | None   # Reduce 阶段校验结果（None = 没做 Reduce）
    # 清洗后的最终输出
    cleaned_themes: list[CleanedTheme]
    cleaned_answers: list[CleanedQA]           # QA 分析时填充，主题分析时为空列表
    # 覆盖声明
    coverage: CoverageDeclaration
    # 汇总统计
    total_violations: int
    items_with_insufficient: int
    total_keys_valid: int
    total_keys_invalid: int


# ============================================================
# EvidenceService
# ============================================================

class EvidenceService:
    """证据校验与覆盖声明编排服务（无状态）。"""

    # ----------------------------------------------------------
    # Map 阶段：块边界校验（每块独立调用）
    # ----------------------------------------------------------

    def check_map_chunk(
        self,
        chunk_selection_keys: set[str],
        chunk_map_output: dict,
    ) -> EvidenceCheckResult:
        """对单块 Map 输出做块边界校验。

        chunk_map_output 预期是 ThemeMapOutput 风格 dict：{"chunk_id": ..., "themes": [...]}
        或 QAMapOutput 风格 dict：{"chunk_id": ..., "answers": [...]}
        """
        items = chunk_map_output.get("themes") or chunk_map_output.get("answers") or []
        if not isinstance(items, list):
            return EvidenceCheckResult(
                item_results=[],
                total_valid_keys=0,
                total_invalid_keys=0,
                total_violations=0,
                items_with_insufficient=0,
            )
        return check_map_evidence(chunk_selection_keys, items)

    # ----------------------------------------------------------
    # Reduce 阶段：并集边界校验 + 清洗
    # ----------------------------------------------------------

    def check_reduce_themes(
        self,
        all_selection_keys: set[str],
        reduce_output: dict | None,
    ) -> tuple[EvidenceCheckResult | None, list[CleanedTheme]]:
        """对 Reduce 合并后的主题做并集边界校验 + 返回清洗后的 themes。

        返回：(EvidenceCheckResult | None, list[CleanedTheme])
          - reduce_output 为 None → 返回 (None, [])
          - reduce_output 无 "themes" 键 → 返回 (空结果, [])
        """
        if reduce_output is None:
            return None, []

        raw_themes = reduce_output.get("themes")
        if not isinstance(raw_themes, list):
            empty = EvidenceCheckResult(
                item_results=[],
                total_valid_keys=0,
                total_invalid_keys=0,
                total_violations=0,
                items_with_insufficient=0,
            )
            return empty, []

        check_result = check_reduce_evidence(all_selection_keys, raw_themes)
        cleaned = self._build_cleaned_themes(raw_themes, check_result)
        return check_result, cleaned

    def check_reduce_answers(
        self,
        all_selection_keys: set[str],
        reduce_output: dict | None,
    ) -> tuple[EvidenceCheckResult | None, list[CleanedQA]]:
        """对 Reduce 合并后的问答做并集边界校验 + 返回清洗后的 answers。"""
        if reduce_output is None:
            return None, []

        raw_answers = reduce_output.get("answers")
        if not isinstance(raw_answers, list):
            empty = EvidenceCheckResult(
                item_results=[],
                total_valid_keys=0,
                total_invalid_keys=0,
                total_violations=0,
                items_with_insufficient=0,
            )
            return empty, []

        check_result = check_reduce_evidence(all_selection_keys, raw_answers)
        cleaned = self._build_cleaned_answers(raw_answers, check_result)
        return check_result, cleaned

    # ----------------------------------------------------------
    # 完整主题分析后处理入口
    # ----------------------------------------------------------

    def process_full_theme_analysis(
        self,
        *,
        map_outputs: list[dict],
        reduce_output: dict | None,
        chunk_plan: ChunkPlan | None,
        snapshot_comments: list[dict],
        snapshot_meta: dict,
        batch_boundaries: list[BatchBoundary],
    ) -> EvidenceProcessingResult:
        """一次完整主题分析的证据后处理。

        步骤：
          1. 从 snapshot_comments 提取全量 selection_key 集合
          2. 对每个 map_output 做 Map 块边界校验（需要 chunk_plan.ranges 算每块 key 子集）
          3. 对 reduce_output 做 Reduce 并集边界校验 + 清洗
          4. 构建覆盖声明
          5. 返回 EvidenceProcessingResult

        snapshot_comments 预期每项含 "selection_key" 字段（snapshot.py 的格式）。
        """
        # 1. 全量 key 集合
        all_keys = {
            c["selection_key"]
            for c in snapshot_comments
            if isinstance(c, dict) and "selection_key" in c
        }

        # 2. Map 阶段块边界校验（遍历 chunk_plan.ranges 和 map_outputs）
        map_checks: list[EvidenceCheckResult] = []
        if chunk_plan is not None and map_outputs:
            for i, (start, end) in enumerate(chunk_plan.ranges):
                if i >= len(map_outputs):
                    break  # ranges 比 map_outputs 多是正常的（空快照时 ranges=[(0,0)]）
                chunk_keys = set()
                # 从 snapshot_comments[start:end] 取 selection_key
                for j in range(start, min(end, len(snapshot_comments))):
                    c = snapshot_comments[j]
                    if isinstance(c, dict) and "selection_key" in c:
                        chunk_keys.add(c["selection_key"])
                mc = self.check_map_chunk(chunk_keys, map_outputs[i])
                map_checks.append(mc)

        # 3. Reduce 阶段
        reduce_check, cleaned_themes = self.check_reduce_themes(all_keys, reduce_output)

        # 4. 覆盖声明
        coverage = build_coverage_declaration(
            snapshot_meta=snapshot_meta,
            chunk_plan=chunk_plan,
            batch_boundaries=batch_boundaries,
        )

        # 5. 汇总统计
        total_v = sum(mc.total_violations for mc in map_checks)
        total_violations = total_v + (reduce_check.total_violations if reduce_check else 0)
        total_keys_valid = sum(mc.total_valid_keys for mc in map_checks) + (
            reduce_check.total_valid_keys if reduce_check else 0
        )
        total_keys_invalid = sum(mc.total_invalid_keys for mc in map_checks) + (
            reduce_check.total_invalid_keys if reduce_check else 0
        )
        items_insufficient = sum(mc.items_with_insufficient for mc in map_checks) + (
            reduce_check.items_with_insufficient if reduce_check else 0
        )

        return EvidenceProcessingResult(
            map_checks=map_checks,
            reduce_check=reduce_check,
            cleaned_themes=cleaned_themes,
            cleaned_answers=[],  # 主题分析不产生 QA
            coverage=coverage,
            total_violations=total_violations,
            items_with_insufficient=items_insufficient,
            total_keys_valid=total_keys_valid,
            total_keys_invalid=total_keys_invalid,
        )

    # ----------------------------------------------------------
    # 完整 QA 分析后处理入口（与 process_full_theme_analysis 对称）
    # ----------------------------------------------------------

    def process_full_qa_analysis(
        self,
        *,
        map_outputs: list[dict],
        reduce_output: dict | None,
        chunk_plan: ChunkPlan | None,
        snapshot_comments: list[dict],
        snapshot_meta: dict,
        batch_boundaries: list[BatchBoundary],
    ) -> EvidenceProcessingResult:
        """一次完整 QA 分析的证据后处理。

        与 process_full_theme_analysis 逻辑对称，只是处理 answers 而非 themes。
        """
        # 1. 全量 key 集合
        all_keys = {
            c["selection_key"]
            for c in snapshot_comments
            if isinstance(c, dict) and "selection_key" in c
        }

        # 2. Map 阶段块边界校验
        map_checks: list[EvidenceCheckResult] = []
        if chunk_plan is not None and map_outputs:
            for i, (start, end) in enumerate(chunk_plan.ranges):
                if i >= len(map_outputs):
                    break
                chunk_keys = set()
                for j in range(start, min(end, len(snapshot_comments))):
                    c = snapshot_comments[j]
                    if isinstance(c, dict) and "selection_key" in c:
                        chunk_keys.add(c["selection_key"])
                mc = self.check_map_chunk(chunk_keys, map_outputs[i])
                map_checks.append(mc)

        # 3. Reduce 阶段（answers）
        reduce_check, cleaned_answers = self.check_reduce_answers(all_keys, reduce_output)

        # 4. 覆盖声明
        coverage = build_coverage_declaration(
            snapshot_meta=snapshot_meta,
            chunk_plan=chunk_plan,
            batch_boundaries=batch_boundaries,
        )

        # 5. 汇总统计
        total_v = sum(mc.total_violations for mc in map_checks)
        total_violations = total_v + (reduce_check.total_violations if reduce_check else 0)
        total_keys_valid = sum(mc.total_valid_keys for mc in map_checks) + (
            reduce_check.total_valid_keys if reduce_check else 0
        )
        total_keys_invalid = sum(mc.total_invalid_keys for mc in map_checks) + (
            reduce_check.total_invalid_keys if reduce_check else 0
        )
        items_insufficient = sum(mc.items_with_insufficient for mc in map_checks) + (
            reduce_check.items_with_insufficient if reduce_check else 0
        )

        return EvidenceProcessingResult(
            map_checks=map_checks,
            reduce_check=reduce_check,
            cleaned_themes=[],  # QA 不产生主题
            cleaned_answers=cleaned_answers,
            coverage=coverage,
            total_violations=total_violations,
            items_with_insufficient=items_insufficient,
            total_keys_valid=total_keys_valid,
            total_keys_invalid=total_keys_invalid,
        )

    # ----------------------------------------------------------
    # 覆盖声明便捷方法（给 DEV-13 单独调用）
    # ----------------------------------------------------------

    def build_coverage(
        self,
        snapshot_meta: dict,
        chunk_plan: ChunkPlan | None,
        batch_boundaries: list[BatchBoundary],
    ) -> CoverageDeclaration:
        return build_coverage_declaration(
            snapshot_meta=snapshot_meta,
            chunk_plan=chunk_plan,
            batch_boundaries=batch_boundaries,
        )

    # ----------------------------------------------------------
    # DEV-32 对比阶段：多快照证据校验（薄封装 domain 纯函数）
    # ----------------------------------------------------------

    def check_compare_items(
        self,
        items: list[dict],
        snapshot_keys: dict[str, set[str]],
    ) -> list[CompareItemEvidenceResult]:
        """对对比模型输出做跨场次证据校验。

        零信任：模型声称的每条 (session_id, selection_key) 引用都必须能在对应场次
        的快照 key 集合里解析，否则标 invalid（不丢弃结论，只标 insufficient）。
        纯函数在 domain/evidence.py，这里仅做应用层入口暴露给 CompareAppService（T7）。
        """
        return check_compare_evidence(items, snapshot_keys)

    # ----------------------------------------------------------
    # 内部：把 raw item dict + EvidenceItemResult → CleanedTheme / CleanedQA
    # ----------------------------------------------------------

    def _build_cleaned_themes(
        self,
        raw_themes: list[dict],
        check_result: EvidenceCheckResult,
    ) -> list[CleanedTheme]:
        cleaned: list[CleanedTheme] = []
        for raw, ir in zip(raw_themes, check_result.item_results):
            cleaned.append(CleanedTheme(
                theme_id=str(raw.get("theme_id", "")),
                label=str(raw.get("label", "")),
                summary=str(raw.get("summary", "")),
                evidence_keys=ir.valid_keys,
                evidence_status=ir.status.value,
                invalid_keys_removed=ir.invalid_keys,
                salience=raw.get("salience"),
            ))
        return cleaned

    def _build_cleaned_answers(
        self,
        raw_answers: list[dict],
        check_result: EvidenceCheckResult,
    ) -> list[CleanedQA]:
        cleaned: list[CleanedQA] = []
        for raw, ir in zip(raw_answers, check_result.item_results):
            cleaned.append(CleanedQA(
                question=str(raw.get("question", "")),
                answer_summary=str(raw.get("answer_summary", "")),
                evidence_keys=ir.valid_keys,
                evidence_status=ir.status.value,
                invalid_keys_removed=ir.invalid_keys,
                confidence=raw.get("confidence"),
            ))
        return cleaned
