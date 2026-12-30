"""DEV-26 EVAL-007 评估脚本单测（TDD：先红后绿）。

覆盖（specs/dev-26-credibility-round.md §9）：
  ① 评分计算函数（full/partial/none → 支持率公式，正确拒答单独归类）
  ② 输入校验 fail-closed：真实输出文件缺失 / 字段缺失 / msg_id 对不上 → 报错终止
  ③ AST 防硬编码：脚本内不得出现硬编码回答 / 主题 / 证据数据
"""
from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import eval_qa_support as eqs  # noqa: E402


# ============================================================
# ① 评分计算纯函数
# ============================================================

class TestComputeSupportSummary:
    def test_full_partial_count_as_supported(self):
        s = eqs.compute_support_summary(["full", "partial", "none"])
        assert s["full"] == 1
        assert s["partial"] == 1
        assert s["none"] == 1
        assert s["n_scored"] == 3
        assert s["support_rate"] == pytest.approx(2 / 3, abs=1e-4)

    def test_strict_full_rate(self):
        s = eqs.compute_support_summary(["full", "partial", "none"])
        assert s["strict_full_rate"] == pytest.approx(1 / 3, abs=1e-4)

    def test_correct_refusal_excluded_from_denominator(self):
        s = eqs.compute_support_summary(["full", "correct_refusal", "correct_refusal"])
        assert s["correct_refusal"] == 2
        assert s["n_scored"] == 1
        assert s["support_rate"] == pytest.approx(1.0)
        assert s["refusal_rate"] == pytest.approx(2 / 3, abs=1e-4)

    def test_all_refusal_returns_none_rate(self):
        s = eqs.compute_support_summary(["correct_refusal", "correct_refusal"])
        assert s["n_scored"] == 0
        assert s["support_rate"] is None  # 分母为 0 不编造数值

    def test_unknown_grade_rejected(self):
        with pytest.raises(eqs.EvalInputError):
            eqs.compute_support_summary(["full", "great"])

    def test_total_count(self):
        s = eqs.compute_support_summary(["full", "none", "correct_refusal"])
        assert s["n_total"] == 3


class TestSelectSampleQids:
    def _fake_golden(self) -> dict:
        def mk_q(qid, tag):
            return {"qid": qid, "question": "q", "key_comments": [{"msg_id": "x1", "theme_tag": tag}]}
        return {"categories": [
            {"category": "A", "questions": [
                mk_q("A-01", "x"), mk_q("A-02", "x"), mk_q("A-03", "x"),
                mk_q("A-04", "y"), mk_q("A-05", "y"), mk_q("A-06", "z"),
            ]},
        ]}

    def test_deterministic_and_stratified(self):
        g = self._fake_golden()
        s1 = eqs.select_sample_qids(g, 4)
        s2 = eqs.select_sample_qids(g, 4)
        assert s1 == s2  # 确定性
        # 分层轮转：每个 theme_tag 至少 1 题后才重复取同层
        assert set(s1) == {"A-01", "A-04", "A-06", "A-02"}

    def test_per_category_count(self):
        g = self._fake_golden()
        s = eqs.select_sample_qids(g, 2)
        assert s == ["A-01", "A-04"]


class TestClassifyGrade:
    def test_full(self):
        assert eqs.classify_grade({"citation_support": "full"}) == "full"

    def test_partial(self):
        assert eqs.classify_grade({"citation_support": "partial"}) == "partial"

    def test_none(self):
        assert eqs.classify_grade({"citation_support": "none"}) == "none"

    def test_invalid_grade_rejected(self):
        with pytest.raises(eqs.EvalInputError):
            eqs.classify_grade({"citation_support": "good"})


# ============================================================
# ② fail-closed 输入校验
# ============================================================

class TestFailClosed:
    def test_missing_qa_output_file_raises(self, tmp_path):
        with pytest.raises(eqs.EvalInputError):
            eqs.load_qa_outputs(tmp_path / "no_such_file.json")

    def test_invalid_json_raises(self, tmp_path):
        p = tmp_path / "bad.json"
        p.write_text("{not json", encoding="utf-8")
        with pytest.raises(eqs.EvalInputError):
            eqs.load_qa_outputs(p)

    def test_missing_fields_raises(self, tmp_path):
        p = tmp_path / "qa.json"
        p.write_text(json.dumps({
            "items": [{"qid": "x-01", "question": "q", "answer_summary": "a"}],
        }), encoding="utf-8")
        with pytest.raises(eqs.EvalInputError):
            eqs.load_qa_outputs(p)  # 缺 evidence_keys / confidence

    def test_valid_file_loads(self, tmp_path):
        p = tmp_path / "qa.json"
        p.write_text(json.dumps({
            "items": [{
                "qid": "x-01", "question": "q", "answer_summary": "a",
                "evidence_keys": [], "confidence": "high",
            }],
        }), encoding="utf-8")
        out = eqs.load_qa_outputs(p)
        assert len(out["items"]) == 1

    def test_msg_id_mismatch_raises(self):
        with pytest.raises(eqs.EvalInputError):
            eqs.check_evidence_keys(["m-000001"], known_ids={"m-000002"})

    def test_msg_id_match_passes(self):
        eqs.check_evidence_keys(["m-000001"], known_ids={"m-000001", "m-000002"})

    def test_empty_evidence_keys_passes(self):
        # 空 evidence_keys = 正确拒答口径，不在本函数校验范围
        eqs.check_evidence_keys([], known_ids={"m-000001"})


# ============================================================
# ③ AST 防硬编码门禁（历史教训：硬编码假数据曾致 84% 幻觉率误判）
# ============================================================

class TestNoHardcodedEvalData:
    def _all_string_constants(self) -> list[str]:
        src_path = ROOT / "scripts" / "eval_qa_support.py"
        tree = ast.parse(src_path.read_text(encoding="utf-8"))
        return [
            node.value for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        ]

    def test_no_hardcoded_msg_ids(self):
        import re
        hits = [s for s in self._all_string_constants() if re.search(r"\bm-\d{6}\b", s)]
        assert hits == [], f"脚本内发现硬编码证据 msg_id: {hits}"

    def test_no_hardcoded_golden_qids(self):
        import re
        pat = r"(女装|食品零食|美妆护肤|数码电子|家用电器)-\d+"
        hits = [s for s in self._all_string_constants() if re.search(pat, s)]
        assert hits == [], f"脚本内发现硬编码黄金题号: {hits}"

    def test_no_fake_answer_dict_literals(self):
        src_path = ROOT / "scripts" / "eval_qa_support.py"
        tree = ast.parse(src_path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Dict):
                for k, v in zip(node.keys, node.values):
                    if (isinstance(k, ast.Constant) and k.value == "answer_summary"
                            and isinstance(v, ast.Constant) and isinstance(v.value, str)):
                        pytest.fail(
                            f"脚本内发现硬编码 QA 假数据（answer_summary 字面量，行 {node.lineno}）"
                        )
