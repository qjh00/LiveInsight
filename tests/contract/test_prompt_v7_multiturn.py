"""DEV-31 T8 提示词 v7 契约测试（qa_map.v7 / qa_reduce.v7）。

背景：v6 在 EVAL-007 评估中严格支持率退化（85%→75%），根因是 v6 新增的
"多轮追问上下文使用硬约束"区块无条件渲染，在首轮（conversation_context 为空）
时保守措辞溢出、改变证据键选取。v7 修复：把该区块改为"仅追问场景生效"，
开头增加生效闸门（上下文为空时忽略本区块全部规则），各条规则加"上下文非空时"
条件前缀。v6 原文件只读保留，v7 新建版本。

本契约层验证（对应 AGENTS.md §九.7 提示词变更必须同步模板契约测试）：
  - v7 模板能加载、能渲染；conversation_context 变量通过白名单、无残留占位符
  - v7 空上下文渲染时，生效闸门文本存在（修复点的回归锁定）
  - v7 仍保留多轮核心约束（仅作指代解析 / 不得作为证据来源 / 证据键必须来自本轮快照）
    且带"上下文非空时"条件前缀与"仅追问场景生效"标记
  - v7 正文相对 v5 只增不减（v7 只改了 v6 新增区块的措辞，未动 v5 既有内容）
  - registry.yaml v7 条目字段齐全、sha256 与文件一致、v5 仍 active、v7 非 active
"""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from liveinsight.adapters.prompt_loader import PromptLoader
from liveinsight.domain.prompt_assembler import (
    _MAP_VAR_NAMES,
    _REDUCE_VAR_NAMES,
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

SAMPLE_CONTEXT = (
    "【第1轮】\n问题：观众最关心什么？\n回答摘要：评论主要在问尺码和发货时间。"
)

# v7 修复的核心：生效闸门 + 条件前缀 + 保留的核心约束
V7_GATE_MARKERS = [
    "仅追问场景生效",
    "忽略本区块全部规则",
    "上下文非空时",
]
V7_CORE_CONSTRAINT_MARKERS = [
    "仅作指代解析",
    "不得作为证据来源",
    "证据键必须来自本轮快照",
]

REQUIRED_FIELDS = {
    "prompt_id", "version", "file", "schema_version", "model_family",
    "status", "sha256", "changelog", "template_variables", "updated_at",
}


def _body_lines(path: Path) -> list[str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    i = 0
    while i < len(lines) and lines[i].startswith("#"):
        i += 1
    return lines[i:]


def _is_ordered_subsequence(needle: list[str], haystack: list[str]) -> bool:
    it = iter(haystack)
    return all(item in it for item in needle)


# ============================================================
# 1. 模板渲染
# ============================================================

class TestV7TemplateRendering:
    @pytest.mark.parametrize("name", ["qa_map", "qa_reduce"])
    def test_v7_variables_pass_whitelist(self, name):
        template = (PROMPTS_DIR / f"{name}.v7.md").read_text(encoding="utf-8")
        allowed = _MAP_VAR_NAMES if name == "qa_map" else _REDUCE_VAR_NAMES
        assert validate_variables(template, allowed=set(allowed)) == []

    def test_qa_map_v7_renders_with_context(self):
        template = (PROMPTS_DIR / "qa_map.v7.md").read_text(encoding="utf-8")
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
        assert SAMPLE_CONTEXT in result
        assert "{conversation_context}" not in result
        assert "{user_question}" not in result

    def test_qa_reduce_v7_renders_with_context(self):
        template = (PROMPTS_DIR / "qa_reduce.v7.md").read_text(encoding="utf-8")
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

    @pytest.mark.parametrize("name", ["qa_map", "qa_reduce"])
    def test_v7_empty_context_renders_gate(self, name):
        """修复点锁定：首轮（空上下文）渲染时，生效闸门文本必须出现。"""
        template = (PROMPTS_DIR / f"{name}.v7.md").read_text(encoding="utf-8")
        if name == "qa_map":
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
        else:
            result = assemble_reduce_prompt(
                template,
                map_outputs=['{"answers": []}'],
                snapshot_id="snap_1",
                chunk_count=1,
                user_question="观众最关心什么",
                conversation_context="",
            )
        assert "{conversation_context}" not in result
        for marker in V7_GATE_MARKERS:
            assert marker in result, f"{name}.v7 空上下文渲染缺少生效闸门标记: {marker}"

    @pytest.mark.parametrize("name", ["qa_map", "qa_reduce"])
    def test_v7_keeps_core_constraints_with_conditional_prefix(self, name):
        content = (PROMPTS_DIR / f"{name}.v7.md").read_text(encoding="utf-8")
        for marker in V7_CORE_CONSTRAINT_MARKERS:
            assert marker in content, f"{name}.v7 缺少核心约束标记: {marker}"
        for marker in V7_GATE_MARKERS:
            assert marker in content, f"{name}.v7 缺少闸门/条件前缀标记: {marker}"


# ============================================================
# 2. v7 正文相对 v5 只增不减（v7 只改 v6 新增区块措辞，不动 v5 既有内容）
# ============================================================

class TestV7OnlyAddsVsV5:
    @pytest.mark.parametrize("name", ["qa_map", "qa_reduce"])
    def test_v7_body_keeps_all_v5_lines(self, name):
        v5 = _body_lines(PROMPTS_DIR / f"{name}.v5.md")
        v7 = _body_lines(PROMPTS_DIR / f"{name}.v7.md")
        missing = [ln for ln in v5 if not _is_ordered_subsequence([ln], v7)]
        assert _is_ordered_subsequence(v5, v7), (
            f"{name}.v7 相对 v5 删改了既有正文行（v7 不应动 v5 内容）: {missing[:5]}"
        )


# ============================================================
# 3. registry.yaml：v7 条目齐全 + sha256 一致 + v5 仍 active + v7 非 active
# ============================================================

class TestRegistryV7Entries:
    def _load_entries(self) -> list[dict]:
        data = yaml.safe_load(REGISTRY_YAML.read_text(encoding="utf-8"))
        return data["entries"]

    def _find(self, prompt_id: str, version: int) -> dict:
        matches = [e for e in self._load_entries()
                   if e["prompt_id"] == prompt_id and e["version"] == version]
        assert len(matches) == 1, f"registry 应有且仅有一条 {prompt_id} v{version}"
        return matches[0]

    @pytest.mark.parametrize("prompt_id", ["qa_map", "qa_reduce"])
    def test_v7_entry_fields_complete(self, prompt_id):
        entry = self._find(prompt_id, 7)
        assert REQUIRED_FIELDS <= set(entry.keys()), (
            f"{prompt_id} v7 缺字段: {REQUIRED_FIELDS - set(entry.keys())}"
        )
        assert entry["schema_version"] == f"{prompt_id}.v7"
        assert entry["model_family"] == "qwen"
        assert entry["changelog"].strip() != ""
        assert entry["updated_at"] == "2026-12-11"

    @pytest.mark.parametrize("prompt_id", ["qa_map", "qa_reduce"])
    def test_v7_sha256_matches_file(self, prompt_id):
        entry = self._find(prompt_id, 7)
        file_path = PROJECT_ROOT / entry["file"]
        assert file_path.exists(), f"{entry['file']} 不存在"
        assert entry["sha256"] == compute_file_sha256(file_path), (
            f"{prompt_id} v7 registry sha256 与文件内容不一致"
        )

    @pytest.mark.parametrize("prompt_id", ["qa_map", "qa_reduce"])
    def test_v7_template_variables_match_content(self, prompt_id):
        entry = self._find(prompt_id, 7)
        content = (PROJECT_ROOT / entry["file"]).read_text(encoding="utf-8")
        assert validate_variables(content, allowed=set(entry["template_variables"])) == []
        assert "conversation_context" in entry["template_variables"]

    @pytest.mark.parametrize("prompt_id", ["qa_map", "qa_reduce"])
    def test_v7_active_v5_deprecated(self, prompt_id):
        """DEV-39 切 v18 active 后：v18 为 active，v8/v7 均转 deprecated（仅改注册表指针，文件未动）。"""
        v7 = self._find(prompt_id, 7)
        v8 = self._find(prompt_id, 8)
        v18 = self._find(prompt_id, 18)
        assert v18["status"] == "active", f"{prompt_id} v18 应为 active"
        assert v8["status"] == "deprecated", f"{prompt_id} v8 应已转 deprecated"
        assert v7["status"] == "deprecated", f"{prompt_id} v7 应已转 deprecated"

    @pytest.mark.parametrize("prompt_id", ["qa_map", "qa_reduce"])
    def test_loader_returns_v7_active_and_can_load_v5_by_version(self, prompt_id):
        loader = PromptLoader(PROJECT_ROOT)
        active = loader.load(prompt_id)
        assert active.version == 18, "默认加载（active 指针）应为 v18"
        v5 = loader.load(prompt_id, version=5)
        assert v5.version == 5
        assert v5.content == (PROJECT_ROOT / f"prompts/{prompt_id}.v5.md").read_text(encoding="utf-8")
