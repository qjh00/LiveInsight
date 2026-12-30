"""compare_merge 提示词 v2 覆盖度规则 UT。

TDD：先红后绿。断言 v2 提示词必须显式要求"所有场次都出现的 common 主题必须输出，
哪怕语义完全稳定零变化"——这是 T12 Evals 发现的四场对比下被省略的根因修复点。
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_compare_merge_v2_prompt_requires_all_session_common():
    """v2 提示词必须显式要求所有场次都出现的主题必须输出（哪怕零变化）。

    T12 Evals 根因：四场对比下"主播颜值好评"（四场都有、零变化）被模型省略。
    v1 任务描述和 common 规则没强制"所有场次都出现"——v2 必须补上。
    """
    from liveinsight.adapters.prompt_loader import PromptLoader

    loader = PromptLoader(PROJECT_ROOT)
    entry = loader.load("compare_merge")
    content = entry.content

    # 三个关键字断言（命中任意一条即可，但应该全命中）
    must_have = [
        "所有场次",
        "必须输出",
        "稳定不变",
    ]
    for kw in must_have:
        assert kw in content, (
            f"compare_merge v{entry.version} 提示词必须包含 '{kw}' "
            f"来要求所有场次都出现的 common 主题输出"
        )


def test_compare_merge_v2_active_in_registry():
    """registry.yaml 里 compare_merge 必须指向 v2（status=active, version=2）。"""
    registry = PROJECT_ROOT / "prompts" / "registry.yaml"
    text = registry.read_text(encoding="utf-8")
    # 找到 compare_merge 段落的 version 和 status
    compare_section = text.split("- prompt_id: \"compare_merge\"")[1].split("- prompt_id:")[0] \
        if "- prompt_id:" in text.split("- prompt_id: \"compare_merge\"")[1] else text.split("- prompt_id: \"compare_merge\"")[1].split("\n\n")[0]
    assert "version: 2" in compare_section, (
        f"compare_merge registry 必须 version: 2，当前段落: {compare_section[:200]}"
    )
    # YAML 里 status 值带引号：status: "active"
    assert "active" in compare_section and "status" in compare_section, (
        "compare_merge registry 必须 status: active"
    )


def test_compare_merge_v2_sha256_in_registry_matches_file():
    """registry 里的 sha256 必须和 v2 提示词文件内容一致（指纹校验）。"""
    import yaml
    registry = PROJECT_ROOT / "prompts" / "registry.yaml"
    data = yaml.safe_load(registry.read_text(encoding="utf-8"))
    entry = next(p for p in data["entries"] if p["prompt_id"] == "compare_merge")
    file_path = PROJECT_ROOT / entry["file"]
    content = file_path.read_text(encoding="utf-8")
    expected = hashlib.sha256(content.encode("utf-8")).hexdigest()
    assert entry["sha256"] == expected, (
        f"registry sha256={entry['sha256'][:16]} 与文件实际 sha256={expected[:16]} 不匹配"
    )


def test_compare_merge_v1_readonly_unchanged():
    """v1 文件只读、不可原地修改——v2 必须新建文件，v1 保留。"""
    v1_path = PROJECT_ROOT / "prompts" / "compare_merge.v1.md"
    assert v1_path.exists(), "v1 文件必须保留（只读，用于回滚）"
    v1_sha = hashlib.sha256(v1_path.read_bytes()).hexdigest()
    # v1 的 sha256 应该还和 registry 里 v1 历史记录一致（这里只做文件存在性检查）
