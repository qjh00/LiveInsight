"""DEV-39 支持率 Judge 脚本对齐测试（先红后绿）。"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _load_support():
    path = PROJECT_ROOT / "scripts" / "eval_paired_support.py"
    spec = importlib.util.spec_from_file_location("eval_paired_support_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_parse_support_output_validates_grade_and_score():
    mod = _load_support()
    parsed = mod.parse_support_output('{"citation_support":"full","score":5,"notes":"限制句有边界说明"}')
    assert parsed["citation_support"] == "full"
    assert parsed["score"] == 5
    assert parsed["notes"].startswith("限制句")
    fenced = mod.parse_support_output('```json\n{"citation_support":"partial","score":3,"notes":"x"}\n```')
    assert fenced["citation_support"] == "partial"
    with pytest.raises(ValueError):
        mod.parse_support_output('{"citation_support":"great","score":5,"notes":"x"}')
    with pytest.raises(ValueError):
        mod.parse_support_output("not json")


def test_parse_support_output_rejects_invalid_score_values():
    mod = _load_support()
    # score 允许缺失/空字符串，但提供时须为 1-5 整数
    parsed = mod.parse_support_output('{"citation_support":"none","notes":"x"}')
    assert parsed["citation_support"] == "none"
    with pytest.raises(ValueError):
        mod.parse_support_output('{"citation_support":"full","score":9,"notes":"x"}')


def test_render_support_prompt_fail_closed_on_unknown_and_missing():
    mod = _load_support()
    out = mod.render_support_prompt(
        "Q={question}\nA={answer_summary}\nE={evidence_texts}\n{\"k\": 1}",
        {"question": "q", "answer_summary": "a", "evidence_texts": "e"},
        allowed={"question", "answer_summary", "evidence_texts"},
    )
    assert "Q=q" in out and "E=e" in out and '{"k": 1}' in out
    with pytest.raises(ValueError):
        mod.render_support_prompt("{question} {evil}", {"question": "q"}, allowed={"question"})
    with pytest.raises(ValueError):
        mod.render_support_prompt("{question} {evidence_texts}", {"question": "q"}, allowed={"question", "evidence_texts"})


def test_conservative_grade_takes_lowest_round():
    mod = _load_support()
    assert mod.conservative_grade(["full", "full"]) == "full"
    assert mod.conservative_grade(["full", "partial"]) == "partial"
    assert mod.conservative_grade(["partial", "none"]) == "none"


def test_accuracy_judge_builds_evidence_refs_for_verification():
    import importlib.util as _iu
    path = PROJECT_ROOT / "scripts" / "eval_judge_accuracy.py"
    spec = _iu.spec_from_file_location("eval_judge_accuracy_under_test2", path)
    mod = _iu.module_from_spec(spec)
    spec.loader.exec_module(mod)
    refs = mod.build_evidence_refs(["k1", "k2"], {"k1": "一级能效吗", "k2": "能现场演示吗"}, limit=1)
    assert "[1] 一级能效吗" in refs and "[2]" not in refs


class TestSupportCalibrationGate:
    def _items(self):
        return [
            {"id": "s1", "expected": "full", "judged": "full", "overclaim": False},
            {"id": "s2", "expected": "full", "judged": "full", "overclaim": False},
            {"id": "s3", "expected": "partial", "judged": "partial", "overclaim": True},
            {"id": "s4", "expected": "none", "judged": "none", "overclaim": True},
            {"id": "s5", "expected": "none", "judged": "none", "overclaim": False},
        ]

    def test_gate_passes_when_agreement_high_and_overclaim_never_full(self):
        mod = _load_support()
        result = mod.support_calibration_gate(self._items(), min_agreement=0.9)
        assert result["passed"] is True
        assert result["agreement_rate"] == 1.0
        assert result["overclaim_recall"] == 1.0

    def test_gate_fails_if_overclaim_judged_full(self):
        mod = _load_support()
        items = self._items()
        items[2]["judged"] = "full"
        result = mod.support_calibration_gate(items, min_agreement=0.9)
        assert result["overclaim_recall"] == 0.5
        assert result["passed"] is False

    def test_gate_fails_if_agreement_below_threshold(self):
        mod = _load_support()
        items = self._items()
        items[0]["judged"] = "partial"
        items[1]["judged"] = "none"
        result = mod.support_calibration_gate(items, min_agreement=0.9)
        assert result["agreement_rate"] == 0.6
        assert result["passed"] is False
