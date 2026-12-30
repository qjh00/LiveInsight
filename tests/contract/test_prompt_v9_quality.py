"""DEV-38 REQ-38-01/02/04 提示词 v9/v6 与 Judge accuracy 契约测试（先红）。

覆盖：
  1. 新版本提示词文件存在、注册表字段齐全、sha256 校验通过、模板变量合法；
  2. qa_map.v9 / theme_map.v6 明确 selection_keys 为前 30 个预览，完整有效 key 在评论数据块；
  3. qa_map.v9 / qa_reduce.v9 包含“询问≠确认”与噪声引用约束；
  4. judge_accuracy 提示词登记且包含询问/断言与三档判分要求；
  5. 旧版本文件与条目保持只读可加载（历史运行可复现）。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from liveinsight.adapters.prompt_loader import PromptLoader
from liveinsight.domain.prompt_registry import validate_variables

PROJECT_ROOT = Path(__file__).resolve().parents[2]
REQUIRED_ENTRY_FIELDS = {
    "prompt_id", "version", "file", "schema_version", "model_family",
    "status", "sha256", "changelog", "updated_at", "template_variables",
}


class TestNewPromptEntries:
    @pytest.mark.parametrize(
        "prompt_id,version,file_name",
        [
            ("qa_map", 9, "qa_map.v9.md"),
            ("qa_reduce", 9, "qa_reduce.v9.md"),
            ("theme_map", 6, "theme_map.v6.md"),
            ("judge_accuracy", 1, "judge_accuracy.v1.md"),
        ],
    )
    def test_entry_registered_and_hash_valid(self, prompt_id, version, file_name):
        loader = PromptLoader(PROJECT_ROOT)
        entry = loader.load(prompt_id, version=version)
        assert entry.file == f"prompts/{file_name}"
        assert entry.status in ("experimental", "active")
        assert (PROJECT_ROOT / "prompts" / file_name).is_file()
        registry = loader.load_registry()
        raw = [e for e in registry["entries"] if e["prompt_id"] == prompt_id and int(e["version"]) == version]
        assert len(raw) == 1
        assert REQUIRED_ENTRY_FIELDS.issubset(raw[0].keys())
        assert raw[0]["changelog"]

    @pytest.mark.parametrize(
        "prompt_id,version",
        [("qa_map", 9), ("qa_reduce", 9), ("theme_map", 6)],
    )
    def test_new_prompt_variables_are_whitelisted(self, prompt_id, version):
        entry = PromptLoader(PROJECT_ROOT).load(prompt_id, version=version)
        unknown = validate_variables(entry.content, allowed=set(entry.template_variables))
        assert unknown == [], f"{prompt_id} v{version} 含未知变量: {unknown}"

    def test_old_prompt_versions_still_loadable(self):
        loader = PromptLoader(PROJECT_ROOT)
        assert loader.load("qa_map", version=8).version == 8
        assert loader.load("qa_reduce", version=8).version == 8
        assert loader.load("theme_map", version=5).version == 5
        assert (PROJECT_ROOT / "prompts" / "qa_map.v8.md").is_file()
        assert (PROJECT_ROOT / "prompts" / "theme_map.v5.md").is_file()


class TestPromptContentContracts:
    def test_qa_map_v9_aligns_selection_keys_preview(self):
        content = PromptLoader(PROJECT_ROOT).load("qa_map", version=9).content
        assert "前 30 个预览" in content
        assert "完整有效 key" in content
        assert "评论数据块" in content
        # 不能删除原有安全边界
        assert "不得引用历史场次的 key" in content
        assert "不能编造" in content

    def test_theme_map_v6_aligns_selection_keys_preview(self):
        content = PromptLoader(PROJECT_ROOT).load("theme_map", version=6).content
        assert "前 30 个预览" in content
        assert "完整有效 key" in content
        assert "观众询问是否一级能效" in content
        assert "不得引用历史场次的 key" in content

    def test_qa_map_v9_has_ask_vs_assert_and_noise_rules(self):
        content = PromptLoader(PROJECT_ROOT).load("qa_map", version=9).content
        assert "询问≠确认" in content
        assert "观众询问" in content
        assert "不得写成" in content
        assert "噪声" in content
        assert "谢谢" in content

    def test_qa_reduce_v9_has_ask_vs_assert_and_noise_rules(self):
        content = PromptLoader(PROJECT_ROOT).load("qa_reduce", version=9).content
        assert "询问≠确认" in content
        assert "不得写成" in content
        assert "噪声" in content
        assert "各块 Map 输出的证据键并集" in content

    def test_judge_accuracy_prompt_contract(self):
        content = PromptLoader(PROJECT_ROOT).load("judge_accuracy", version=1).content
        assert "accuracy" in content
        assert "correct" in content and "partial" in content and "wrong" in content
        assert "overclaim" in content
        assert "询问" in content and "断言" in content
        assert "{question}" in content and "{golden_answer}" in content and "{answer_summary}" in content
