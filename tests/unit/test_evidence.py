"""DEV-12 证据校验领域层单元测试（evidence.py）。

覆盖 E1-E10：
  E1  Map 全合法
  E2  Map 部分非法（key 不在本块）
  E3  Map 全部非法
  E4  Map 空 evidence_keys
  E5  Map 重复 key（去重保留顺序）
  E6  Reduce 全合法
  E7  Reduce key 不在并集（reason=NOT_IN_UNION）
  E8  evidence_keys 格式错误（不是 c+6 位数字）
  E9  快照 key 为空，所有 evidence_keys 全 invalid
  E10 快照只有前 5 个 key，但模型报 c000006 → 越界 invalid

只测 domain/evidence.py 的纯函数；application/evidence_service.py 由集成测试覆盖。
"""
from __future__ import annotations

import pytest

from liveinsight.domain.evidence import (
    EvidenceViolation,
    EvidenceItemResult,
    EvidenceCheckResult,
    EvidenceStatus,
    check_map_evidence,
    check_reduce_evidence,
    dedupe_preserve_order,
    extract_valid_keys_from_item,
)


# ============================================================
# 工具：构造伪主题/问答项（模拟 ThemeItem / QAItem）
# ============================================================

def _fake_item(evidence_keys: list[str]) -> dict:
    """构造一个最小 fake item dict（ThemeItem 或 QAItem 风格）。"""
    return {
        "theme_id": "t1",
        "label": "测试",
        "summary": "测试摘要",
        "question": "测试问题",
        "answer_summary": "测试回答",
        "evidence_keys": evidence_keys,
    }


def _items_as_dicts(items: list[dict]) -> list[dict]:
    """批量构造 fake items。"""
    return [_fake_item(k) for k in items]


# ============================================================
# 辅助函数测试
# ============================================================

class TestDedupePreserveOrder:
    def test_empty_list(self):
        assert dedupe_preserve_order([]) == []

    def test_no_duplicates(self):
        assert dedupe_preserve_order(["a", "b", "c"]) == ["a", "b", "c"]

    def test_with_duplicates(self):
        # 重复只保留首次出现位置
        assert dedupe_preserve_order(["a", "b", "a", "c", "b"]) == ["a", "b", "c"]

    def test_all_duplicates(self):
        assert dedupe_preserve_order(["x", "x", "x"]) == ["x"]


class TestExtractValidKeysFromItem:
    def test_missing_evidence_keys(self):
        item = {"theme_id": "t1"}  # 没有 evidence_keys 字段
        assert extract_valid_keys_from_item(item, {"c000001"}) == []

    def test_not_list(self):
        item = {"evidence_keys": "not a list"}
        assert extract_valid_keys_from_item(item, {"c000001"}) == []

    def test_non_string_keys_filtered(self):
        item = {"evidence_keys": ["c000001", 123, None, "c000002"]}
        result = extract_valid_keys_from_item(item, {"c000001", "c000002"})
        assert result == ["c000001", "c000002"]  # 123 和 None 被过滤


# ============================================================
# E1-E5: Map 阶段校验
# ============================================================

class TestMapEvidenceCheck:
    """块边界校验：evidence_keys 必须属于本块 key 集合。"""

    def test_E1_all_keys_valid_in_chunk(self):
        """Map 全合法 → valid_keys 全部保留，violations 空。"""
        chunk_keys = {"c000001", "c000002", "c000003"}
        items = _items_as_dicts([
            ["c000001", "c000002"],
            ["c000002", "c000003"],
        ])
        result = check_map_evidence(chunk_keys, items)

        assert len(result.item_results) == 2
        for item_result in result.item_results:
            assert item_result.status == EvidenceStatus.VALID
            assert len(item_result.violations) == 0
        assert result.total_valid_keys == 4
        assert result.total_invalid_keys == 0
        assert result.total_violations == 0

    def test_E2_partial_keys_invalid_not_in_chunk(self):
        """Map 部分非法：某个 key 不在本块 → 非法 key 进 violations。"""
        chunk_keys = {"c000010", "c000011", "c000012"}
        items = _items_as_dicts([
            ["c000010", "c000011", "c000099"],  # c000099 不在块内
        ])
        result = check_map_evidence(chunk_keys, items)

        item_result = result.item_results[0]
        assert item_result.status == EvidenceStatus.VALID  # 还有 valid key
        assert "c000099" in item_result.invalid_keys
        assert "c000010" in item_result.valid_keys
        assert "c000011" in item_result.valid_keys
        assert len(item_result.violations) == 1
        assert item_result.violations[0].key == "c000099"
        assert item_result.violations[0].kind == "NOT_IN_CHUNK"
        assert result.total_violations == 1
        assert result.total_invalid_keys == 1

    def test_E3_all_keys_invalid(self):
        """Map 全部非法 → valid_keys=[]，status=INSUFFICIENT。"""
        chunk_keys = {"c000020"}
        items = _items_as_dicts([
            ["c000099", "c000098"],
        ])
        result = check_map_evidence(chunk_keys, items)

        item_result = result.item_results[0]
        assert item_result.status == EvidenceStatus.INSUFFICIENT
        assert item_result.valid_keys == []
        assert item_result.invalid_keys == ["c000099", "c000098"]
        assert item_result.evidence_insufficient is True

    def test_E4_empty_evidence_keys(self):
        """Map 空 evidence_keys → insufficient。"""
        chunk_keys = {"c000030"}
        items = _items_as_dicts([
            [],
        ])
        result = check_map_evidence(chunk_keys, items)

        item_result = result.item_results[0]
        assert item_result.status == EvidenceStatus.INSUFFICIENT
        assert item_result.valid_keys == []
        assert item_result.evidence_insufficient is True

    def test_E5_duplicate_keys_deduped(self):
        """Map 重复 key 去重保留首次出现顺序。"""
        chunk_keys = {"c000001", "c000002"}
        items = _items_as_dicts([
            ["c000001", "c000001", "c000002", "c000001"],
        ])
        result = check_map_evidence(chunk_keys, items)

        item_result = result.item_results[0]
        assert item_result.valid_keys == ["c000001", "c000002"]  # 去重 + 保持顺序
        assert len(item_result.violations) == 0

    def test_no_items(self):
        """空 items → 空结果。"""
        result = check_map_evidence({"c000001"}, [])
        assert result.item_results == []
        assert result.total_violations == 0


# ============================================================
# E6-E7: Reduce 阶段校验
# ============================================================

class TestReduceEvidenceCheck:
    """并集边界校验：evidence_keys 必须属于全量快照 key 集合。"""

    def test_E6_all_keys_valid_in_union(self):
        """Reduce 全合法。"""
        all_keys = {f"c{i:06d}" for i in range(1, 51)}  # c000001 ~ c000050
        items = _items_as_dicts([
            ["c000003", "c000007"],
            ["c000020", "c000025"],
        ])
        result = check_reduce_evidence(all_keys, items)

        assert result.total_violations == 0
        assert all(r.status == EvidenceStatus.VALID for r in result.item_results)

    def test_E7_key_not_in_union(self):
        """Reduce key 不在并集 → reason=NOT_IN_UNION。"""
        all_keys = {f"c{i:06d}" for i in range(1, 21)}  # c000001 ~ c000020
        items = _items_as_dicts([
            ["c000003", "c000099", "c000100"],  # 后两个越界
        ])
        result = check_reduce_evidence(all_keys, items)

        item_result = result.item_results[0]
        assert item_result.status == EvidenceStatus.VALID
        assert set(item_result.invalid_keys) == {"c000099", "c000100"}
        # violation 的 kind 必须是 NOT_IN_UNION（Map 用 NOT_IN_CHUNK）
        for v in item_result.violations:
            assert v.kind == "NOT_IN_UNION"

    def test_all_keys_invalid_in_reduce(self):
        """Reduce 全部非法 → insufficient。"""
        all_keys = {"c000001"}
        items = _items_as_dicts([
            ["c000002", "c000003"],
        ])
        result = check_reduce_evidence(all_keys, items)

        item_result = result.item_results[0]
        assert item_result.status == EvidenceStatus.INSUFFICIENT
        assert item_result.evidence_insufficient is True


# ============================================================
# E8: 格式错误
# ============================================================

class TestEvidenceFormatErrors:
    def test_E8_non_c_prefix(self):
        """不是 c 前缀的 key → invalid。"""
        all_keys = {"c000001"}
        items = _items_as_dicts([
            ["c000001", "x000001", "abc", "C000001"],  # 只有 c000001 是合法的
        ])
        result = check_reduce_evidence(all_keys, items)

        item_result = result.item_results[0]
        assert item_result.status == EvidenceStatus.VALID  # 还有一个合法
        assert "c000001" in item_result.valid_keys
        # 其他都不在 all_keys 里 → 全部 invalid
        assert len(item_result.invalid_keys) == 3

    def test_E8_wrong_length(self):
        """c 前缀但不是 6 位数字 → invalid。"""
        all_keys = {"c000001"}
        items = _items_as_dicts([
            ["c00001", "c0000001", "c0000a1", "c000001"],
        ])
        result = check_reduce_evidence(all_keys, items)

        item_result = result.item_results[0]
        assert item_result.valid_keys == ["c000001"]
        assert len(item_result.invalid_keys) == 3


# ============================================================
# E9-E10: 边界
# ============================================================

class TestEvidenceEdgeCases:
    def test_E9_empty_snapshot_keys_all_invalid(self):
        """快照 key 为空 → 所有 evidence_keys 全 invalid。"""
        result = check_reduce_evidence(set(), _items_as_dicts([
            ["c000001", "c000002"],
        ]))
        item_result = result.item_results[0]
        assert item_result.status == EvidenceStatus.INSUFFICIENT
        assert item_result.valid_keys == []
        assert len(item_result.invalid_keys) == 2

    def test_E10_snapshot_only_first_5_keys_model_reports_6th(self):
        """快照只有 c000001 ~ c000005，但模型报 c000006 → 越界 invalid。"""
        all_keys = {f"c{i:06d}" for i in range(1, 6)}
        items = _items_as_dicts([
            ["c000001", "c000005", "c000006"],
        ])
        result = check_reduce_evidence(all_keys, items)

        item_result = result.item_results[0]
        assert item_result.valid_keys == ["c000001", "c000005"]
        assert "c000006" in item_result.invalid_keys
        assert len(item_result.violations) == 1
        assert item_result.violations[0].key == "c000006"


# ============================================================
# EvidenceCheckResult 汇总测试
# ============================================================

class TestEvidenceCheckResultAggregation:
    def test_multiple_items_mixed(self):
        """多个 item 混合：部分 valid 部分 insufficient。"""
        chunk_keys = {"c000001", "c000002", "c000010", "c000011"}
        items = _items_as_dicts([
            ["c000001", "c000099"],   # 1 valid + 1 invalid
            ["c000010", "c000011"],   # 2 valid
            ["c000098", "c000097"],   # 全 invalid → insufficient
        ])
        result = check_map_evidence(chunk_keys, items)

        assert len(result.item_results) == 3
        assert result.total_valid_keys == 3
        assert result.total_invalid_keys == 3
        assert result.total_violations == 3
        assert result.items_with_insufficient == 1
        # summary 字典
        assert result.summary["items_total"] == 3
        assert result.summary["items_with_valid_evidence"] == 2
        assert result.summary["items_insufficient"] == 1
        assert result.summary["total_keys_valid"] == 3
        assert result.summary["total_keys_invalid"] == 3

    def test_violation_structure(self):
        """EvidenceViolation frozen dataclass 结构正确（走真实校验路径）。"""
        chunk_keys = {"c000001"}
        items = _items_as_dicts([["c000001", "c000099"]])  # c000099 不在块内
        result = check_map_evidence(chunk_keys, items)
        v = result.item_results[0].violations[0]

        assert v.key == "c000099"
        assert v.kind == "NOT_IN_CHUNK"
        assert "c000099" in v.detail
        # frozen → 不可变
        with pytest.raises(Exception):
            v.key = "c000001"  # type: ignore[misc]

    def test_evidence_status_enum(self):
        """EvidenceStatus 枚举值。"""
        assert EvidenceStatus.VALID.value == "valid"
        assert EvidenceStatus.INSUFFICIENT.value == "insufficient"
