"""DEV-32 T5：compare_merge 提示词注册表契约测试。

覆盖（与 test_prompt_registry 同口径）：
- compare_merge v1 可加载、status=active
- registry 登记的 sha256 与文件实际 SHA-256 一致（compute_file_sha256）
- 无密钥 / 绝对路径泄露（detect_secrets）
- 模板变量都在白名单（validate_variables 返回空）
- 内容对齐 CompareMergeOutput 输出契约（含 summary/items/category/evidence/session_id/selection_keys）
- category 枚举值齐全（common/appeared/disappeared/changed）
"""
from __future__ import annotations

from pathlib import Path

import pytest

from liveinsight.adapters.prompt_loader import PromptLoader
from liveinsight.domain.prompt_registry import (
    compute_file_sha256,
    detect_secrets,
    validate_variables,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class TestCompareMergeRegistry:
    def test_v2可加载且active(self):
        loader = PromptLoader(PROJECT_ROOT)
        entry = loader.load("compare_merge")
        assert entry.prompt_id == "compare_merge"
        assert entry.version == 2, "v2 是 active 指针（v1→v2 迭代 T12 覆盖度修复）"
        assert entry.status == "active"

    def test_sha256与文件一致(self):
        loader = PromptLoader(PROJECT_ROOT)
        entry = loader.load("compare_merge")
        actual = compute_file_sha256(PROJECT_ROOT / entry.file)
        assert entry.sha256 == actual, "registry 登记的 sha256 必须等于文件实际指纹"

    def test_无密钥或绝对路径泄露(self):
        loader = PromptLoader(PROJECT_ROOT)
        entry = loader.load("compare_merge")
        assert detect_secrets(entry.content) == []

    def test_模板变量都在白名单(self):
        loader = PromptLoader(PROJECT_ROOT)
        entry = loader.load("compare_merge")
        unknown = validate_variables(entry.content, allowed=set(entry.template_variables))
        assert unknown == [], f"compare_merge 含未知模板变量: {unknown}"

    def test_声明的模板变量包含session_summaries(self):
        loader = PromptLoader(PROJECT_ROOT)
        entry = loader.load("compare_merge")
        assert "session_summaries" in entry.template_variables

    def test_输出契约字段齐全(self):
        loader = PromptLoader(PROJECT_ROOT)
        content = loader.load("compare_merge").content
        for key in ("summary", "items", "category", "evidence", "session_id", "selection_keys"):
            assert key in content, f"提示词必须声明输出字段 {key}（对齐 CompareMergeOutput）"

    def test_category枚举值齐全(self):
        loader = PromptLoader(PROJECT_ROOT)
        content = loader.load("compare_merge").content
        for cat in ("common", "appeared", "disappeared", "changed"):
            assert cat in content, f"提示词必须覆盖 category 枚举值 {cat}"
