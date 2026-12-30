"""DEV-31 T4 提示词 v6 契约测试（qa_map.v6 / qa_reduce.v6 多轮追问）。

对应规格 specs/dev-31-multi-turn-qa.md §六：
  - test_prompt_v6_template_contract：conversation_context 变量通过白名单；
    缺变量 / 未知变量报错；v6 只增不减比对 v5
  - test_registry_v6_entries：registry.yaml 新增条目字段齐全、sha256 与文件一致、v5 仍 active

验收口径（A-31-01-6）：上下文注入提示词时仅含最近几轮"问题 + 回答摘要"，
不含评论原文与证据键——由 qa_rules.assemble_context 的输出格式保证（unit 层已测），
本契约层验证 v6 模板正确承载 conversation_context 变量且硬约束存在。
"""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from liveinsight.adapters.prompt_loader import PromptLoader
from liveinsight.domain.prompt_assembler import (
    _MAP_VAR_NAMES,
    _REDUCE_VAR_NAMES,
    _safe_replace_vars,
    PromptAssemblyError,
    assemble_map_prompt,
    assemble_reduce_prompt,
)
from liveinsight.domain.prompt_registry import (
    compute_file_sha256,
    validate_variables,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PROMPTS_DIR = PROJECT_ROOT / "prompts"
REGISTRY_YAML = PROMPTS_DIR / "registry.yaml"

# 与 qa_rules.assemble_context 输出格式一致的示例上下文（含指代词的问题）
SAMPLE_CONTEXT = (
    "【第1轮】\n问题：观众最关心什么？\n回答摘要：评论主要在问尺码和发货时间。"
)

# v6 硬约束关键句（specs/dev-31 §三 规则 4 的提示词落点）
V6_CONSTRAINT_MARKERS = [
    "仅作指代解析",
    "禁止作为证据来源",
    "证据键必须来自本轮快照",
]


# ============================================================
# 1. 模板渲染：conversation_context 通过白名单并被替换
# ============================================================

class TestV6TemplateRendering:
    def test_qa_map_v6_renders_with_context(self):
        template = (PROMPTS_DIR / "qa_map.v6.md").read_text(encoding="utf-8")
        # 白名单校验：内容里的模板变量都必须在 _MAP_VAR_NAMES 内
        assert validate_variables(template, allowed=set(_MAP_VAR_NAMES)) == []

        result = assemble_map_prompt(
            template,
            chunk_comments=[{"selection_key": "c000001", "occurred_at": 1.0, "content": "有运费险吗"}],
            selection_keys_in_chunk=["c000001"],
            snapshot_id="snap_1",
            chunk_index=1,
            chunk_count=1,
            user_question="那价格问题呢",
            conversation_context=SAMPLE_CONTEXT,
        )
        assert SAMPLE_CONTEXT in result  # 上下文已注入
        assert "那价格问题呢" in result
        assert "{conversation_context}" not in result  # 无残留占位符
        assert "{user_question}" not in result

    def test_qa_reduce_v6_renders_with_context(self):
        template = (PROMPTS_DIR / "qa_reduce.v6.md").read_text(encoding="utf-8")
        assert validate_variables(template, allowed=set(_REDUCE_VAR_NAMES)) == []

        result = assemble_reduce_prompt(
            template,
            map_outputs=['{"answers": []}'],
            snapshot_id="snap_1",
            chunk_count=1,
            user_question="那价格问题呢",
            conversation_context=SAMPLE_CONTEXT,
        )
        assert SAMPLE_CONTEXT in result
        assert "{conversation_context}" not in result
        assert "{user_question}" not in result

    def test_v6_renders_with_empty_context_first_turn(self):
        """首轮提问：上下文为空串，渲染不报错、不残留占位符。"""
        template = (PROMPTS_DIR / "qa_map.v6.md").read_text(encoding="utf-8")
        result = assemble_map_prompt(
            template,
            chunk_comments=[],
            selection_keys_in_chunk=[],
            snapshot_id="snap_1",
            chunk_index=1,
            chunk_count=1,
            user_question="观众最关心什么",
            conversation_context="",
        )
        assert "{conversation_context}" not in result
        assert "观众最关心什么" in result

    def test_unknown_variable_raises(self):
        with pytest.raises(PromptAssemblyError) as exc:
            _safe_replace_vars("{evil_var}", {"evil_var": "x"}, allowed=_MAP_VAR_NAMES)
        assert "未知变量" in str(exc.value)

    def test_missing_variable_raises(self):
        with pytest.raises(PromptAssemblyError) as exc:
            _safe_replace_vars("{conversation_context}", {}, allowed=_MAP_VAR_NAMES)
        assert "缺少必需变量" in str(exc.value)

    def test_conversation_context_in_both_whitelists(self):
        assert "conversation_context" in _MAP_VAR_NAMES
        assert "conversation_context" in _REDUCE_VAR_NAMES


# ============================================================
# 2. 只增不减：v6 正文（头部元注释之外）包含 v5 正文全部行（有序）
# ============================================================

def _body_lines(path: Path) -> list[str]:
    """去掉文件头部连续的 # 元注释行，返回正文行列表。"""
    lines = path.read_text(encoding="utf-8").splitlines()
    i = 0
    while i < len(lines) and lines[i].startswith("#"):
        i += 1
    return lines[i:]


def _is_ordered_subsequence(needle: list[str], haystack: list[str]) -> bool:
    """needle 的每行都按顺序出现在 haystack 中（允许 haystack 插入新行）。"""
    it = iter(haystack)
    return all(item in it for item in needle)


class TestV6OnlyAddsVsV5:
    @pytest.mark.parametrize("name", ["qa_map", "qa_reduce"])
    def test_v6_body_keeps_all_v5_lines(self, name):
        v5 = _body_lines(PROMPTS_DIR / f"{name}.v5.md")
        v6 = _body_lines(PROMPTS_DIR / f"{name}.v6.md")
        missing = [ln for ln in v5 if not _is_ordered_subsequence([ln], v6)]
        assert _is_ordered_subsequence(v5, v6), (
            f"{name}.v6 相对 v5 删改了既有正文行（只增不减被破坏）: {missing[:5]}"
        )

    @pytest.mark.parametrize("name", ["qa_map", "qa_reduce"])
    def test_v6_hard_constraint_present(self, name):
        content = (PROMPTS_DIR / f"{name}.v6.md").read_text(encoding="utf-8")
        for marker in V6_CONSTRAINT_MARKERS:
            assert marker in content, f"{name}.v6 缺少硬约束关键句: {marker}"


# ============================================================
# 3. registry.yaml：v6 条目齐全 + sha256 一致 + v5 仍 active
# ============================================================

REQUIRED_FIELDS = {
    "prompt_id", "version", "file", "schema_version", "model_family",
    "status", "sha256", "changelog", "template_variables", "updated_at",
}


class TestRegistryV6Entries:
    def _load_entries(self) -> list[dict]:
        data = yaml.safe_load(REGISTRY_YAML.read_text(encoding="utf-8"))
        return data["entries"]

    def _find(self, prompt_id: str, version: int) -> dict:
        matches = [e for e in self._load_entries()
                   if e["prompt_id"] == prompt_id and e["version"] == version]
        assert len(matches) == 1, f"registry 应有且仅有一条 {prompt_id} v{version}"
        return matches[0]

    @pytest.mark.parametrize("prompt_id", ["qa_map", "qa_reduce"])
    def test_v6_entry_fields_complete(self, prompt_id):
        entry = self._find(prompt_id, 6)
        assert REQUIRED_FIELDS <= set(entry.keys()), (
            f"{prompt_id} v6 缺字段: {REQUIRED_FIELDS - set(entry.keys())}"
        )
        assert entry["schema_version"] == f"{prompt_id}.v6"
        assert entry["model_family"] == "qwen"
        assert entry["changelog"].strip() != ""
        assert entry["updated_at"] == "2026-12-10"

    @pytest.mark.parametrize("prompt_id", ["qa_map", "qa_reduce"])
    def test_v6_sha256_matches_file(self, prompt_id):
        entry = self._find(prompt_id, 6)
        file_path = PROJECT_ROOT / entry["file"]
        assert file_path.exists(), f"{entry['file']} 不存在"
        assert entry["sha256"] == compute_file_sha256(file_path), (
            f"{prompt_id} v6 registry sha256 与文件内容不一致"
        )

    @pytest.mark.parametrize("prompt_id", ["qa_map", "qa_reduce"])
    def test_v6_template_variables_match_content(self, prompt_id):
        entry = self._find(prompt_id, 6)
        content = (PROJECT_ROOT / entry["file"]).read_text(encoding="utf-8")
        assert validate_variables(content, allowed=set(entry["template_variables"])) == []
        assert "conversation_context" in entry["template_variables"]

    @pytest.mark.parametrize("prompt_id", ["qa_map", "qa_reduce"])
    def test_v7_is_active_v5_and_v6_not(self, prompt_id):
        """DEV-39 切 v18 active 后：v18 active，v5/v6/v7/v8 均 deprecated。"""
        v5 = self._find(prompt_id, 5)
        v6 = self._find(prompt_id, 6)
        v7 = self._find(prompt_id, 7)
        v8 = self._find(prompt_id, 8)
        v18 = self._find(prompt_id, 18)
        assert v18["status"] == "active", f"{prompt_id} v18 应为 active"
        assert v8["status"] == "deprecated"
        assert v5["status"] == "deprecated"
        assert v6["status"] == "deprecated"
        assert v7["status"] == "deprecated"

    @pytest.mark.parametrize("prompt_id", ["qa_map", "qa_reduce"])
    def test_loader_returns_v7_active_and_can_load_v6_by_version(self, prompt_id):
        loader = PromptLoader(PROJECT_ROOT)
        active = loader.load(prompt_id)
        assert active.version == 18, "默认加载（active 指针）应为 v18"
        v6 = loader.load(prompt_id, version=6)
        assert v6.version == 6
        assert v6.content == (PROJECT_ROOT / f"prompts/{prompt_id}.v6.md").read_text(encoding="utf-8")
