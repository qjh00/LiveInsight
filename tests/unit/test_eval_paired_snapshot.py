"""DEV-38 REQ-38-04/05 配对快照评估机制单元测试（先红）。

覆盖 scripts/eval_paired_snapshot.py 纯函数：
  1. golden 40 条 key_comments 快照构建确定性 + snapshot_keys_sha256；
  2. case#repeat 配对键在 old/new 两版之间一致；
  3. 预算守卫超过上限必须拒绝；
  4. Judge 准确性金标校准门禁：一致率 ≥90% 且过度推断 100% 检出。
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _load_script():
    path = PROJECT_ROOT / "scripts" / "eval_paired_snapshot.py"
    spec = importlib.util.spec_from_file_location("eval_paired_snapshot_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _golden_question():
    data = json.loads((PROJECT_ROOT / "data" / "golden_questions.json").read_text(encoding="utf-8"))
    return data["categories"][0]["questions"][0]


class TestSnapshotBuilder:
    def test_golden_snapshot_is_deterministic_and_40_items(self):
        mod = _load_script()
        q = _golden_question()
        s1 = mod.build_golden_snapshot(q)
        s2 = mod.build_golden_snapshot(q)
        assert len(s1) == 40
        assert s1 == s2
        assert all(set(x.keys()) >= {"selection_key", "comment_id", "content", "occurred_at"} for x in s1)
        keys1 = [x["selection_key"] for x in s1]
        keys2 = [x["selection_key"] for x in s2]
        assert mod.snapshot_fingerprint(keys1) == mod.snapshot_fingerprint(keys2)
        assert len(mod.snapshot_fingerprint(keys1)) == 64

    def test_snapshot_fingerprint_changes_on_order_or_keys(self):
        mod = _load_script()
        a = ["m-1", "m-2", "m-3"]
        b = ["m-1", "m-3", "m-2"]
        assert mod.snapshot_fingerprint(a) != mod.snapshot_fingerprint(b)
        assert mod.snapshot_fingerprint(a) == hashlib.sha256(
            json.dumps(a, ensure_ascii=False).encode("utf-8")
        ).hexdigest()

    def test_pair_key_consistent_across_versions(self):
        mod = _load_script()
        assert mod.pair_key("qa_女装-01", 1) == "qa_女装-01#r1"
        assert mod.pair_key("qa_女装-01", 3) == "qa_女装-01#r3"


class TestBudgetGuard:
    def test_budget_rejects_over_limit(self):
        mod = _load_script()
        guard = mod.BudgetGuard(limit=2)
        guard.consume()
        guard.consume()
        try:
            guard.consume()
            raised = False
        except mod.BudgetExceeded:
            raised = True
        assert raised
        assert guard.used == 2


class TestJudgeCalibrationGate:
    def _items(self):
        return [
            {"id": "c1", "expected": "correct", "judged": "correct", "overclaim": False},
            {"id": "c2", "expected": "partial", "judged": "partial", "overclaim": False},
            {"id": "c3", "expected": "wrong", "judged": "wrong", "overclaim": True},  # 家用电器-01 类似
            {"id": "c4", "expected": "correct", "judged": "correct", "overclaim": False},
            {"id": "c5", "expected": "wrong", "judged": "wrong", "overclaim": True},
        ]

    def test_gate_passes_when_agreement_high_and_overclaim_all_caught(self):
        mod = _load_script()
        result = mod.calibration_gate(self._items(), min_agreement=0.9)
        assert result["passed"] is True
        assert result["agreement_rate"] == 1.0
        assert result["overclaim_recall"] == 1.0

    def test_gate_fails_when_overclaim_missed_as_correct(self):
        mod = _load_script()
        items = self._items()
        items[2]["judged"] = "correct"  # 模拟 Judge 漏检过度推断
        result = mod.calibration_gate(items, min_agreement=0.9)
        assert result["overclaim_recall"] == 0.5
        assert result["passed"] is False

    def test_gate_fails_when_agreement_below_threshold(self):
        mod = _load_script()
        items = self._items()
        items[0]["judged"] = "partial"
        items[1]["judged"] = "wrong"
        result = mod.calibration_gate(items, min_agreement=0.9)
        assert result["agreement_rate"] == 0.6
        assert result["passed"] is False
