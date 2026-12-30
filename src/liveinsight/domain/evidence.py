"""证据校验领域规则（纯函数，零框架依赖）。

职责：
  1. 从模型输出的 evidence_keys 中提取有效引用（属于当前 key 集合的）
  2. 校验 Map 阶段块边界：key 必须属于本块 selection_key 集合
  3. 校验 Reduce 阶段并集边界：key 必须属于全量快照 selection_key 集合
  4. 标记 insufficient（无证据）状态
  5. 汇总 violations（非法引用）统计

不负责：写数据库、读评论表、调模型（那些是 application 层的事）。

核心不变量：
  - Map 校验边界更严（块内），Reduce 校验边界更松（全量并集）
  - 非法 key 零容忍：移出报告，记录 violations
  - valid_keys 为空时 → evidence_status = "insufficient"（不编造证据）
  - dedupe 保持首次出现顺序
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Iterable


# ============================================================
# EvidenceStatus 枚举
# ============================================================

class EvidenceStatus(str, Enum):
    """单条结论/问答的证据状态。"""
    VALID = "valid"
    INSUFFICIENT = "insufficient"


# ============================================================
# frozen dataclass 数据结构
# ============================================================

@dataclass(frozen=True)
class EvidenceViolation:
    """单条非法引用。

    kind:
      - "NOT_IN_CHUNK"  Map 阶段：key 不在本块 selection_key 集合
      - "NOT_IN_UNION"  Reduce 阶段：key 不在全量快照 selection_key 集合
      - "FORMAT_INVALID" key 格式不符合 c 前缀加 6 位数字
    """
    key: str
    kind: str
    detail: str


@dataclass(frozen=True)
class EvidenceItemResult:
    """单条主题/问答的证据校验结果。"""
    # 规范化并校验后的字段
    valid_keys: list[str]
    invalid_keys: list[str]
    violations: list[EvidenceViolation]
    status: EvidenceStatus

    # 语义便捷属性
    @property
    def evidence_insufficient(self) -> bool:
        return self.status == EvidenceStatus.INSUFFICIENT


@dataclass(frozen=True)
class EvidenceCheckResult:
    """一批（单块或全局）证据校验汇总。"""
    item_results: list[EvidenceItemResult]
    total_valid_keys: int
    total_invalid_keys: int
    total_violations: int
    items_with_insufficient: int

    @property
    def summary(self) -> dict:
        """可读 summary dict（给 application 层和测试用）。"""
        items_total = len(self.item_results)
        items_valid = sum(
            1 for r in self.item_results
            if r.status == EvidenceStatus.VALID
        )
        items_insufficient = items_total - items_valid
        return {
            "items_total": items_total,
            "items_with_valid_evidence": items_valid,
            "items_insufficient": items_insufficient,
            "total_keys_valid": self.total_valid_keys,
            "total_keys_invalid": self.total_invalid_keys,
        }


# ============================================================
# 工具函数
# ============================================================

def dedupe_preserve_order(seq: Iterable[str]) -> list[str]:
    """去重，保持首次出现顺序。"""
    seen: set[str] = set()
    out: list[str] = []
    for item in seq:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def extract_valid_keys_from_item(
    item: dict,
    available_keys: set[str],
) -> list[str]:
    """从一个 item dict 里提取 evidence_keys 并过滤。

    - item 必须是 dict，且含 list[str] 类型的 "evidence_keys"
    - 非字符串元素被跳过
    - 最终只返回在 available_keys 里的 key（调用方会进一步判断）
    """
    raw = item.get("evidence_keys")
    if not isinstance(raw, list):
        return []
    # 只保留字符串
    str_keys = [k for k in raw if isinstance(k, str)]
    # 去重 + 保持顺序 + 只要在 available_keys 里的
    seen: set[str] = set()
    result: list[str] = []
    for k in str_keys:
        if k not in seen and k in available_keys:
            seen.add(k)
            result.append(k)
    return result


def _extract_all_keys(item: dict) -> list[str]:
    """从 item dict 提取原始 evidence_keys（不去重不过滤，返回去重后保持顺序的字符串键）。"""
    raw = item.get("evidence_keys")
    if not isinstance(raw, list):
        return []
    return dedupe_preserve_order(k for k in raw if isinstance(k, str))


# ============================================================
# 核心校验函数
# ============================================================

def _check_items(
    items: list[dict],
    allowed_keys: set[str],
    violation_kind: str,
) -> EvidenceCheckResult:
    """通用证据校验逻辑（Map 和 Reduce 共用，只是 violation_kind 不同）。

    参数：
      - items: 模型输出的 item dict 列表（ThemeItem 或 QAItem 风格）
      - allowed_keys: 本次允许引用的 key 集合（Map=块内，Reduce=全量并集）
      - violation_kind: "NOT_IN_CHUNK" 或 "NOT_IN_UNION"

    返回 EvidenceCheckResult（汇总所有 item 的校验结果）。
    """
    item_results: list[EvidenceItemResult] = []
    total_valid = 0
    total_invalid = 0
    total_violations = 0
    items_insufficient = 0

    for item in items:
        if not isinstance(item, dict):
            # 非 dict 的 item 也当 invalid 处理
            er = EvidenceItemResult(
                valid_keys=[],
                invalid_keys=[],
                violations=[],
                status=EvidenceStatus.INSUFFICIENT,
            )
            item_results.append(er)
            items_insufficient += 1
            continue

        raw_keys = _extract_all_keys(item)
        if not raw_keys:
            # 空 evidence_keys → 直接 insufficient
            er = EvidenceItemResult(
                valid_keys=[],
                invalid_keys=[],
                violations=[],
                status=EvidenceStatus.INSUFFICIENT,
            )
            item_results.append(er)
            items_insufficient += 1
            continue

        valid_keys: list[str] = []
        invalid_keys: list[str] = []
        violations: list[EvidenceViolation] = []

        for k in raw_keys:
            if k in allowed_keys:
                valid_keys.append(k)
            else:
                invalid_keys.append(k)
                violations.append(EvidenceViolation(
                    key=k,
                    kind=violation_kind,
                    detail=_violation_detail(k, violation_kind),
                ))

        if valid_keys:
            status = EvidenceStatus.VALID
        else:
            status = EvidenceStatus.INSUFFICIENT
            items_insufficient += 1

        er = EvidenceItemResult(
            valid_keys=valid_keys,
            invalid_keys=invalid_keys,
            violations=violations,
            status=status,
        )
        item_results.append(er)
        total_valid += len(valid_keys)
        total_invalid += len(invalid_keys)
        total_violations += len(violations)

    return EvidenceCheckResult(
        item_results=item_results,
        total_valid_keys=total_valid,
        total_invalid_keys=total_invalid,
        total_violations=total_violations,
        items_with_insufficient=items_insufficient,
    )


def _violation_detail(key: str, kind: str) -> str:
    """生成人类可读的违规描述（detail 字段）。"""
    if kind == "NOT_IN_CHUNK":
        return f"引用 key {key} 不在当前分块的 selection_key 集合中"
    if kind == "NOT_IN_UNION":
        return f"引用 key {key} 不在全量快照的 selection_key 并集中"
    if kind == "FORMAT_INVALID":
        return f"引用 key {key} 格式不符合 c+6 位数字规范"
    return f"引用 key {key} 不属于允许集合"


# Map 和 Reduce 的薄包装（语义更清晰）

def check_map_evidence(
    chunk_selection_keys: set[str],
    items: list[dict],
) -> EvidenceCheckResult:
    """Map 阶段证据校验：key 必须属于本块 selection_key 集合。

    violation_kind = "NOT_IN_CHUNK"
    """
    return _check_items(items, chunk_selection_keys, "NOT_IN_CHUNK")


def check_reduce_evidence(
    all_selection_keys: set[str],
    items: list[dict],
) -> EvidenceCheckResult:
    """Reduce 阶段证据校验：key 必须属于全量快照 selection_key 并集。

    violation_kind = "NOT_IN_UNION"
    """
    return _check_items(items, all_selection_keys, "NOT_IN_UNION")


# ============================================================
# DEV-32 多快照证据校验（对比阶段，零信任）
# ============================================================

@dataclass(frozen=True)
class CompareCitationResult:
    """对比结论里单条 (session_id, selection_key) 引用的校验结果。"""
    session_id: str
    selection_key: str
    status: str          # "valid" | "invalid"
    reason: str | None   # None=valid；"source_session_not_in_inputs" | "key_not_in_snapshot"


@dataclass(frozen=True)
class CompareItemEvidenceResult:
    """对比结论单条 item 的证据校验结果（与输入 items 平行）。"""
    item_index: int
    citations: list[CompareCitationResult]
    valid_keys: list[str]          # 去重后有效 key（跨场次拍平，覆盖统计用）
    invalid_keys: list[str]
    evidence_status: str           # "sufficient" | "insufficient"
    total_violations: int


def check_compare_evidence(
    items: list[dict],
    snapshot_keys: dict[str, set[str]],
) -> list[CompareItemEvidenceResult]:
    """多快照证据校验：逐引用校验 (source_session_id, selection_key) 能否在对应场次快照解析。

    规则（BR-32-04 零信任，确定性程序实现，不依赖模型自觉）：
      - session_id 不在 snapshot_keys → 该引用所有 key 全 invalid，reason=source_session_not_in_inputs
      - session_id 在，但 key 不在该场快照集合 → invalid，reason=key_not_in_snapshot
      - 两者都满足 → valid

    不变量：
      - 结论永不丢弃：全部引用 invalid 时 evidence_status="insufficient"，结论仍保留。
      - citation 去重：同一 (session_id, key) 只保留首次出现（保持顺序）。
      - 非字符串 key 忽略，不计违规（容错模型脏输出）。
    """
    results: list[CompareItemEvidenceResult] = []
    for idx, item in enumerate(items):
        citations: list[CompareCitationResult] = []
        valid_keys: list[str] = []
        invalid_keys: list[str] = []
        seen: set[tuple[str, str]] = set()

        raw_evidence = item.get("evidence") if isinstance(item, dict) else None
        refs = raw_evidence if isinstance(raw_evidence, list) else []
        for ref in refs:
            if not isinstance(ref, dict):
                continue
            sid = ref.get("session_id")
            sid_str = str(sid) if sid is not None else ""
            raw_keys = ref.get("selection_keys")
            key_list = raw_keys if isinstance(raw_keys, list) else []
            session_keys = snapshot_keys.get(sid_str)
            for k in key_list:
                if not isinstance(k, str):
                    continue  # 非字符串 key 忽略，不计违规
                dedup_key = (sid_str, k)
                if dedup_key in seen:
                    continue
                seen.add(dedup_key)
                if session_keys is None:
                    citations.append(CompareCitationResult(
                        sid_str, k, "invalid", "source_session_not_in_inputs"))
                    invalid_keys.append(k)
                elif k in session_keys:
                    citations.append(CompareCitationResult(sid_str, k, "valid", None))
                    valid_keys.append(k)
                else:
                    citations.append(CompareCitationResult(
                        sid_str, k, "invalid", "key_not_in_snapshot"))
                    invalid_keys.append(k)

        evidence_status = "sufficient" if valid_keys else "insufficient"
        results.append(CompareItemEvidenceResult(
            item_index=idx,
            citations=citations,
            valid_keys=valid_keys,
            invalid_keys=invalid_keys,
            evidence_status=evidence_status,
            total_violations=len(invalid_keys),
        ))
    return results
