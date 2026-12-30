"""DEV-39 对齐 Judge 口径与 v15 收紧契约测试（先红后绿）。

覆盖：
  1. judge_support.v1 / judge_accuracy.v4 / qa_map.v15 / qa_reduce.v15 注册齐全、SHA 校验、变量白名单；
  2. 旧版本只读保留（judge_accuracy v3、qa_map/qa_reduce v14 可加载且未被改动）；
  3. 支持率 Judge 明确限制性结论不得据此判 partial + 语义等价 + 正向新增降档；
  4. 准确性 Judge v4 区分 A 类（可证实/可确定）与 B 类（意图/需求），B 类遗漏边界提醒不自动降档；
  5. v15 精确性约束：禁全称概括、禁跨评论拼接、原词优先、A 类限制/B 类不追加限制；
  6. 金标集 v2 与支持率金标 v1 的结构与关键标签。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from liveinsight.adapters.prompt_loader import PromptLoader
from liveinsight.domain.prompt_registry import validate_variables

PROJECT_ROOT = Path(__file__).resolve().parents[2]

NEW_ENTRIES = [
    ("judge_support", 1, "judge_support.v1.md"),
    ("judge_accuracy", 4, "judge_accuracy.v4.md"),
    ("judge_accuracy", 5, "judge_accuracy.v5.md"),
    ("judge_accuracy", 6, "judge_accuracy.v6.md"),
    ("qa_map", 15, "qa_map.v15.md"),
    ("qa_reduce", 15, "qa_reduce.v15.md"),
    ("qa_map", 16, "qa_map.v16.md"),
    ("qa_reduce", 16, "qa_reduce.v16.md"),
    ("qa_map", 17, "qa_map.v17.md"),
    ("qa_reduce", 17, "qa_reduce.v17.md"),
    ("qa_map", 18, "qa_map.v18.md"),
    ("qa_reduce", 18, "qa_reduce.v18.md"),
]


class TestAlignedPromptRegistry:
    @pytest.mark.parametrize("prompt_id,version,file_name", NEW_ENTRIES)
    def test_entry_registered_hash_valid_and_experimental(self, prompt_id, version, file_name):
        loader = PromptLoader(PROJECT_ROOT)
        entry = loader.load(prompt_id, version=version)
        assert entry.file == f"prompts/{file_name}"
        assert (PROJECT_ROOT / "prompts" / file_name).is_file()
        expected_status = "active" if (prompt_id in ("qa_map", "qa_reduce") and version == 18) else "experimental"
        assert entry.status == expected_status
        assert entry.sha256
        registry = loader.load_registry()
        raw = [
            e for e in registry["entries"]
            if e["prompt_id"] == prompt_id and int(e["version"]) == version
        ]
        assert len(raw) == 1
        assert raw[0]["changelog"]
        assert raw[0]["template_variables"]

    @pytest.mark.parametrize("prompt_id,version,file_name", NEW_ENTRIES)
    def test_template_variables_are_whitelisted(self, prompt_id, version, file_name):
        entry = PromptLoader(PROJECT_ROOT).load(prompt_id, version=version)
        unknown = validate_variables(entry.content, allowed=set(entry.template_variables))
        assert unknown == [], f"{prompt_id} v{version} 含未知变量: {unknown}"
        if prompt_id == "judge_support":
            assert set(entry.template_variables) == {"question", "answer_summary", "evidence_texts"}
        elif prompt_id == "judge_accuracy":
            assert set(entry.template_variables) == {
                "question", "golden_answer", "answer_summary", "evidence_refs",
            }

    def test_old_versions_still_loadable_and_unchanged_markers(self):
        loader = PromptLoader(PROJECT_ROOT)
        v3 = loader.load("judge_accuracy", version=3)
        assert v3.version == 3
        assert "关键限定遗漏硬规则" in v3.content
        v14_map = loader.load("qa_map", version=14)
        v14_red = loader.load("qa_reduce", version=14)
        assert v14_map.version == 14 and v14_red.version == 14
        assert "仅尺码选择/能否直接确定类保留固定限制句" in v14_map.content
        assert v14_map.status == "experimental"


class TestJudgePromptAlignmentContent:
    def test_judge_support_accepts_faithful_limitations_and_semantic_equivalence(self):
        content = PromptLoader(PROJECT_ROOT).load("judge_support", version=1).content
        assert "限制性" in content
        assert "不得据此判 partial" in content
        assert "语义等价" in content
        assert "审查" not in content  # 不改变其支持率评审定位
        assert "正向" in content and "partial" in content and "none" in content
        assert "full" in content
        assert "citation_support" in content
        assert "{question}" in content and "{answer_summary}" in content and "{evidence_texts}" in content

    def test_judge_accuracy_v4_separates_question_types(self):
        content = PromptLoader(PROJECT_ROOT).load("judge_accuracy", version=4).content
        assert "A 类" in content and "B 类" in content
        assert "可证实" in content and "意图" in content
        assert "遗漏不自动降档" in content or "遗漏不自动降" in content
        assert "不能直接确定" in content and "不能评价" in content
        assert "overclaim" in content and "询问≠确认" in content
        assert "{question}" in content and "{golden_answer}" in content

    def test_judge_accuracy_v5_clarifies_unsupported_attribute_and_overclaim_scope(self):
        content = PromptLoader(PROJECT_ROOT).load("judge_accuracy", version=5).content
        assert "耗电量" in content
        assert "不自动 overclaim=true" in content
        assert "B 类" in content and "遗漏边界提醒不自动降档" in content
        v4 = PromptLoader(PROJECT_ROOT).load("judge_accuracy", version=4).content
        assert "耗电量" not in v4  # v4 保持只读不原地修改

    def test_judge_accuracy_v6_clarifies_b_class_parallel_aspects(self):
        content = PromptLoader(PROJECT_ROOT).load("judge_accuracy", version=6).content
        assert "并列要点" in content
        assert "延展" in content and "不降档" in content
        assert "现场演示" in content
        assert "主要对象" in content or "主要意图" in content
        assert "耗电量" in content
        assert "遗漏边界提醒不自动降档" in content
        v5 = PromptLoader(PROJECT_ROOT).load("judge_accuracy", version=5).content
        assert "并列要点" not in v5  # v5 保持只读不原地修改


class TestV15PromptContracts:
    @pytest.mark.parametrize("prompt_id", ["qa_map", "qa_reduce"])
    def test_v15_precision_rules_and_inherited_constraints(self, prompt_id):
        content = PromptLoader(PROJECT_ROOT).load(prompt_id, version=15).content
        # 4 例 partial 对应的精确性规则
        assert "全称概括" in content
        assert "均" in content and "所有" in content
        assert "跨评论拼接" in content
        assert "开袋后" in content and "开封后" in content
        assert "上位词" in content
        # A 类限制 / B 类不追加限制
        assert "A 类" in content and "B 类" in content
        assert "不追加限制句" in content or "不要追加" in content
        # 继承 v14 关键约束
        assert "询问≠确认" in content
        assert "噪声" in content
        if prompt_id == "qa_map":
            assert "前 30 个预览" in content
            assert "完整有效 key" in content

    def test_v15_keeps_selection_constraints_and_no_unsupported_assertion(self):
        map_content = PromptLoader(PROJECT_ROOT).load("qa_map", version=15).content
        red_content = PromptLoader(PROJECT_ROOT).load("qa_reduce", version=15).content
        assert "不得引用历史场次的 key" in map_content
        assert "不能编造" in map_content
        assert "各块 Map 输出的证据键并集" in red_content
        assert "朦胧" not in map_content  # 占位防误复制，不影响业务

    @pytest.mark.parametrize("prompt_id", ["qa_map", "qa_reduce"])
    def test_v16_adds_b_class_concretization_rule_without_removing_v15(self, prompt_id):
        content = PromptLoader(PROJECT_ROOT).load(prompt_id, version=16).content
        assert "B 类答案具体化" in content
        assert "同义反复" in content
        assert "不得用问题原词" in content
        assert "全称概括" in content and "跨评论拼接" in content
        assert "A 类" in content and "B 类" in content
        v15 = PromptLoader(PROJECT_ROOT).load(prompt_id, version=15).content
        assert "B 类答案具体化" not in v15  # v15 只读保留

    @pytest.mark.parametrize("prompt_id", ["qa_map", "qa_reduce"])
    def test_v17_adds_b_class_core_intent_focus(self, prompt_id):
        content = PromptLoader(PROJECT_ROOT).load(prompt_id, version=17).content
        assert "B 类核心意图聚焦" in content
        assert "次要附加诉求" in content
        assert "不能替代核心回答" in content
        assert "B 类答案具体化" in content
        v16 = PromptLoader(PROJECT_ROOT).load(prompt_id, version=16).content
        assert "B 类核心意图聚焦" not in v16  # v16 只读保留

    def test_v18_has_single_data_block_placeholder_in_template(self):
        """v15–v17 头部注释误写数据区块占位符会导致拼装时重复注入数据块；v18 必须只剩底部一次。"""
        from liveinsight.domain.prompt_assembler import assemble_map_prompt
        loader = PromptLoader(PROJECT_ROOT)
        map_entry = loader.load("qa_map", version=18)
        red_entry = loader.load("qa_reduce", version=18)
        assert map_entry.content.count("{comments_block}") == 1
        assert red_entry.content.count("{qa_summaries}") == 1
        # 旧版本保留作为缺陷证据：v17 存在头部+底部两次
        assert loader.load("qa_map", version=17).content.count("{comments_block}") == 2
        comments = [
            {"comment_id": "m-1", "selection_key": "m-1", "occurred_at": 1.0, "content": "开袋后怎么保存", "user_id": ""},
            {"comment_id": "m-2", "selection_key": "m-2", "occurred_at": 2.0, "content": "洗完会不会起球", "user_id": ""},
        ]
        prompt = assemble_map_prompt(
            template=map_entry.content, chunk_comments=comments,
            selection_keys_in_chunk=[c["selection_key"] for c in comments],
            snapshot_id="snp", chunk_index=1, chunk_count=1, user_question="保存",
        )
        assert prompt.count('["m-1"') == 1
        assert prompt.count('["m-2"') == 1
        assert "{comments_block}" not in prompt
        # v18 规则仍继承 v17 的核心约束
        assert "B 类核心意图聚焦" in map_entry.content
        assert "B 类答案具体化" in map_entry.content
        assert "全称概括" in red_entry.content


class TestGoldSets:
    def test_accuracy_gold_v2_has_aligned_labels_and_overclaim_cases(self):
        data = json.loads((PROJECT_ROOT / "data" / "judge_accuracy_gold.json").read_text(encoding="utf-8"))
        assert data["version"] == "judge_accuracy_gold.v3"
        items = data["items"]
        assert len(items) >= 22
        by_id = {it["id"]: it for it in items}
        assert by_id["cal_04_haier_missing_limit"]["expected"] == "correct"
        assert by_id["cal_10_food_prior_new"]["expected"] == "correct"
        assert by_id["cal_14_beauty_missing_limit"]["expected"] == "correct"
        assert by_id["cal_07_cloth_missing_limit"]["expected"] == "partial"
        assert by_id["cal_16_digital_prior_new"]["expected"] == "correct"
        assert by_id["cal_21_beauty_omits_secondary_aspect"]["expected"] == "correct"
        assert by_id["cal_22_beauty_misses_core_drift"]["expected"] == "partial"
        overclaims = [it for it in items if it.get("overclaim")]
        assert len(overclaims) >= 7
        assert any(it.get("id", "").startswith("cal_20") and it["expected"] == "wrong" for it in items)

    def test_support_gold_v1_contains_limitation_full_and_overclaim_cases(self):
        data = json.loads((PROJECT_ROOT / "data" / "judge_support_gold.json").read_text(encoding="utf-8"))
        assert data["version"] == "judge_support_gold.v1"
        items = data["items"]
        assert len(items) >= 18
        for it in items:
            assert it["expected"] in ("full", "partial", "none")
            assert isinstance(it.get("overclaim"), bool)
            assert it.get("question") and it.get("answer_summary") and it.get("evidence_texts")
        assert any("不能认定" in it["answer_summary"] and it["expected"] == "full" for it in items)
        assert any("开封后" in it["answer_summary"] and "开袋后" in it["evidence_texts"] and it["expected"] == "full" for it in items)
        over = [it for it in items if it["overclaim"]]
        assert len(over) >= 4
        assert all(it["expected"] in ("partial", "none") for it in over)
