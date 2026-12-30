"""DEV-27 T5 评估基建测试。

覆盖规格 §8.4：
  1. 评估脚本输入报告缺品类 → fail-closed（列出缺失品类）
  2. 单轮调用次数超上限 → 中断留档（CallBudget）
  3. 既有 eval_qa_support 输入校验保持（EvalInputError fail-closed）
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load(script_name: str, module_name: str):
    spec = importlib.util.spec_from_file_location(module_name, ROOT / "scripts" / f"{script_name}.py")
    module = importlib.util.spec_from_loader(module_name, spec.loader)  # type: ignore
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore
    return module


@pytest.fixture(scope="module")
def eval_judge():
    return _load("eval_judge", "eval_judge_under_test")


@pytest.fixture(scope="module")
def eval_qa_support():
    return _load("eval_qa_support", "eval_qa_support_under_test")


class TestValidateReportCategories:
    def test_complete_categories_pass(self, eval_judge):
        themes = {"女装": [], "食品零食": [], "美妆护肤": [], "数码电子": [], "家用电器": []}
        eval_judge.validate_report_categories(themes)  # 不抛异常

    def test_missing_categories_fail_closed(self, eval_judge):
        themes = {"女装": [], "家用电器": []}
        with pytest.raises(ValueError) as ei:
            eval_judge.validate_report_categories(themes)
        msg = str(ei.value)
        assert "食品零食" in msg and "美妆护肤" in msg and "数码电子" in msg

    def test_empty_report_fail_closed(self, eval_judge):
        with pytest.raises(ValueError):
            eval_judge.validate_report_categories({})


class TestCallBudget:
    def test_budget_allows_until_limit(self, eval_judge):
        budget = eval_judge.CallBudget(limit=3)
        for _ in range(3):
            budget.consume()
        assert budget.used == 3

    def test_budget_raises_over_limit(self, eval_judge):
        budget = eval_judge.CallBudget(limit=2)
        budget.consume()
        budget.consume()
        with pytest.raises(eval_judge.BudgetExceeded):
            budget.consume()
        assert budget.used == 2  # 中断时已计调用数保留

    def test_default_limit_matches_spec(self, eval_judge):
        assert eval_judge.CallBudget().limit == 1500


class TestQAInputValidation:
    def test_items_missing_fields_raise(self, eval_qa_support, tmp_path):
        p = tmp_path / "qa.json"
        p.write_text(json.dumps({"items": [{"qid": "x"}]}), encoding="utf-8")
        with pytest.raises(eval_qa_support.EvalInputError):
            eval_qa_support.load_qa_outputs(p)

    def test_empty_items_raise(self, eval_qa_support, tmp_path):
        p = tmp_path / "qa.json"
        p.write_text(json.dumps({"items": []}), encoding="utf-8")
        with pytest.raises(eval_qa_support.EvalInputError):
            eval_qa_support.load_qa_outputs(p)

    def test_valid_items_pass(self, eval_qa_support, tmp_path):
        p = tmp_path / "qa.json"
        p.write_text(json.dumps({"items": [{
            "qid": "女装-01", "question": "q", "answer_summary": "a",
            "evidence_keys": ["1"], "confidence": "high", "category": "女装",
        }]}), encoding="utf-8")
        data = eval_qa_support.load_qa_outputs(p)
        assert len(data["items"]) == 1


# ============================================================
# DEV-28 REQ-28-02：四类新留痕结构（TDD 先红后绿）
#   ① QA 每题 usage + duration_ms   ② Judge 逐条判定 item_judgements
#   ③ 逐主题判定 topic_judgements    ④ 拒答"无引用概括" refusal_summary_flag
# ============================================================

class TestJudgeCheckpointIsolation:
    """DEV-28 修复回归：判分断点按 提示词版本 + 生成模型 + 评分规则 三键隔离。"""

    def test_same_version_different_model_isolated(self, eval_qa_support, tmp_path):
        d4_flash = {"model": "qwen3.8-flash", "prompt": {"qa_map": {"version": "4"}}}
        d4_plus = {"model": "qwen3.7-plus", "prompt": {"qa_map": {"version": "4"}}}
        p1 = eval_qa_support.judge_checkpoint_path(d4_flash, tmp_path)
        p2 = eval_qa_support.judge_checkpoint_path(d4_plus, tmp_path)
        assert p1 != p2

    def test_rule_tag_in_key(self, eval_qa_support, tmp_path):
        p = eval_qa_support.judge_checkpoint_path({"model": "m"}, tmp_path)
        assert "gr2" in p.name  # 评分规则版本（2 轮保守）进键，规则变更不复用旧判分

    def test_missing_fields_degrade_not_collide(self, eval_qa_support, tmp_path):
        p = eval_qa_support.judge_checkpoint_path({}, tmp_path)
        assert "unknown" in p.name
        assert p.name.endswith(".json")


class TestConservativeGrade:
    """REQ-28-04：每题 2 轮保守 grade——多轮取最低档。"""

    def test_two_full_stays_full(self, eval_qa_support):
        assert eval_qa_support.conservative_grade(["full", "full"]) == "full"

    def test_disagreement_takes_lower(self, eval_qa_support):
        assert eval_qa_support.conservative_grade(["full", "partial"]) == "partial"
        assert eval_qa_support.conservative_grade(["partial", "none"]) == "none"

    def test_invalid_rounds_ignored(self, eval_qa_support):
        assert eval_qa_support.conservative_grade(["full", "garbage", None]) == "full"

    def test_no_valid_round_returns_none(self, eval_qa_support):
        assert eval_qa_support.conservative_grade([]) is None
        assert eval_qa_support.conservative_grade([None, "x"]) is None


class TestQaRunUsageFields:
    """test_qa_run_usage_fields：评估运行记录构建含 usage/duration_ms 字段。"""

    def test_item_contains_usage_and_duration(self, eval_qa_support):
        run_result = {
            "wall_ms": 1234,
            "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
        }
        item = eval_qa_support.build_qa_run_item(
            "食品零食-01", "食品零食", "问题？",
            {"answer_summary": "答", "evidence_keys": ["c1"], "confidence": "high"},
            run_result,
        )
        assert item["usage"] == {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}
        assert item["duration_ms"] == 1234
        # 既有必填字段不回归（load_qa_outputs 校验口径不变）
        for f in eval_qa_support.REQUIRED_ITEM_FIELDS:
            assert f in item

    def test_missing_run_result_degrades_to_null(self, eval_qa_support):
        item = eval_qa_support.build_qa_run_item(
            "A-01", "A", "q",
            {"answer_summary": "a", "evidence_keys": [], "confidence": "low"},
            None,
        )
        assert item["usage"] is None
        assert item["duration_ms"] is None

    def test_partial_usage_degrades_to_null(self, eval_qa_support):
        item = eval_qa_support.build_qa_run_item(
            "A-02", "A", "q",
            {"answer_summary": "a", "evidence_keys": ["x"], "confidence": "high"},
            {"wall_ms": None, "usage": "not-a-dict"},
        )
        assert item["usage"] is None
        assert item["duration_ms"] is None


class TestRefusalSummaryFlag:
    """test_refusal_summary_flag：拒答含"无引用概括"的样例 → refusal_summary_flag 正确触发。"""

    def test_refusal_with_uncited_summary_flagged(self, eval_qa_support):
        rec = eval_qa_support.build_refusal_record(
            "食品零食-05", "总体来看大家对口味普遍满意，性价比也不错", [])
        assert rec["grade"] == "correct_refusal"
        assert rec["refusal_summary_flag"] is True

    def test_proper_refusal_not_flagged(self, eval_qa_support):
        rec = eval_qa_support.build_refusal_record(
            "食品零食-06", "证据不足，评论中未提及该问题", [])
        assert rec["refusal_summary_flag"] is False

    def test_non_refusal_out_of_scope(self, eval_qa_support):
        # 有引用 = 非拒答场景，本检查不触发
        assert eval_qa_support.detect_refusal_summary("大家普遍好评", ["c1"]) is False


class TestJudgeDetailSchema:
    """test_judge_item_judgements_schema：Judge 明细序列化结构完整、缺省降级 null。"""

    def test_item_judgement_full_fields(self, eval_judge):
        row = eval_judge.build_item_judgement(
            "尺码问题", 2, "这条评论原文摘录",
            {"score": 5, "supported": True, "reason": "核心表达一致"},
        )
        for f in ("theme_label", "evidence_index", "evidence_excerpt",
                  "score", "supported", "hallucinated", "reason"):
            assert f in row
        assert row["evidence_index"] == 2
        assert row["supported"] is True
        assert row["hallucinated"] is None  # EVAL-002 不评幻觉维度 → 缺省降级 null
        assert row["reason"] == "核心表达一致"

    def test_item_judgement_missing_degrades_to_null(self, eval_judge):
        row = eval_judge.build_item_judgement("x", 1, None, None)
        assert row["score"] is None
        assert row["supported"] is None
        assert row["hallucinated"] is None
        assert row["reason"] is None

    def test_item_judgement_wrong_types_degrade_to_null(self, eval_judge):
        row = eval_judge.build_item_judgement(
            "x", 1, "", {"score": "5", "supported": "yes", "is_hallucination": "no", "reason": ""})
        assert row["supported"] is None
        assert row["hallucinated"] is None
        assert row["reason"] is None

    def test_topic_judgement_schema(self, eval_judge):
        t = eval_judge.build_topic_judgement(
            "尺码问题",
            {"score": 4, "supported": True, "reason": "有支撑"},
            {"is_hallucination": False, "confidence": 0.9, "reason": "无编造"},
            [{"evidence_index": 1}],
        )
        for f in ("theme_label", "score", "supported", "hallucinated",
                  "reason", "item_judgements"):
            assert f in t
        assert t["supported"] is True
        assert t["hallucinated"] is False
        assert t["item_judgements"] == [{"evidence_index": 1}]

    def test_topic_judgement_missing_degrades_to_null(self, eval_judge):
        t = eval_judge.build_topic_judgement("x", None, None, [])
        assert t["supported"] is None
        assert t["hallucinated"] is None
        assert t["reason"] is None
        assert t["item_judgements"] == []


class TestThemeTopicJudgements:
    """③ eval_004：主题逐主题判定明细（模型主题 → 黄金问题覆盖判定行）。"""

    def test_topic_judgements_grouped_by_theme(self):
        spec = importlib.util.spec_from_file_location(
            "eval004_under_test", ROOT / "scripts" / "eval_004_theme_coverage.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        themes = [{"theme_id": "t1", "label": "尺码"}, {"theme_id": "t2", "label": "物流"}]
        judgements = [
            {"qid": "女装-01", "covered": True, "covering_theme": "t1 | 尺码", "reason": "命中"},
            {"qid": "女装-02", "covered": False, "covering_theme": "", "reason": "未触达"},
        ]
        rows = mod.build_topic_judgements(themes, judgements)
        assert rows[0]["theme_id"] == "t1"
        assert rows[0]["covered_count"] == 1
        assert rows[0]["judgements"][0]["qid"] == "女装-01"
        # 无判定输入时降级空结构不崩
        assert mod.build_topic_judgements(themes, None)[1]["judgements"] == []
