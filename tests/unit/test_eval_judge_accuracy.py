"""DEV-38 Judge 准确性评估脚本契约测试（先红）。"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _load():
    path = PROJECT_ROOT / "scripts" / "eval_judge_accuracy.py"
    spec = importlib.util.spec_from_file_location("eval_judge_accuracy_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_render_judge_prompt_replaces_allowed_variables_and_rejects_unknown():
    mod = _load()
    template = 'Q={question}\nG={golden_answer}\nA={answer_summary}\nE={evidence_refs}\n{"flag": true}'
    out = mod.render_judge_prompt(
        template,
        {"question": "q", "golden_answer": "g", "answer_summary": "a", "evidence_refs": "e"},
        allowed={"question", "golden_answer", "answer_summary", "evidence_refs"},
    )
    assert "Q=q" in out and "G=g" in out and "A=a" in out and "E=e" in out
    assert '{"flag": true}' in out  # JSON 字面花括号不被当模板变量
    with pytest.raises(mod.JudgeInputError):
        mod.render_judge_prompt(
            "{question} {unknown_var}",
            {"question": "q"},
            allowed={"question"},
        )
    with pytest.raises(mod.JudgeInputError):
        mod.render_judge_prompt("{question}", {}, allowed={"question"})


def test_parse_judge_output_requires_valid_accuracy_and_overclaim():
    mod = _load()
    parsed = mod.parse_judge_output(
        '```json\n{"accuracy": "wrong", "overclaim": true, "reason": "把询问写成肯定"}\n```'
    )
    assert parsed == {"accuracy": "wrong", "overclaim": True, "reason": "把询问写成肯定"}
    with pytest.raises(mod.JudgeInputError):
        mod.parse_judge_output('{"accuracy": "bad", "overclaim": false}')
    with pytest.raises(mod.JudgeInputError):
        mod.parse_judge_output('{"accuracy": "correct"}')
    with pytest.raises(mod.JudgeInputError):
        mod.parse_judge_output("not json")


def test_default_gold_calibration_set_has_at_least_16_items():
    import json

    data = json.loads((PROJECT_ROOT / "data" / "judge_accuracy_gold.json").read_text(encoding="utf-8"))
    items = data["items"]
    assert len(items) >= 16
    assert all(it.get("expected") in ("correct", "partial", "wrong") for it in items)
    assert any(it.get("overclaim") for it in items)
