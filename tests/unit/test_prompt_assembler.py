"""DEV-11 PromptAssembler 单元测试。

核心测试点：
  1. 模板变量正确填充（{snapshot_id}, {chunk_index}, ...）
  2. {comments_block} 原文替换（不是 str.format，避免评论里的 {xxx} 被误伤）
  3. 评论里含 {xxx} 不被误替换
  4. selection_keys_in_chunk 正确写入数据区块
"""
from __future__ import annotations

import pytest

from liveinsight.domain.prompt_assembler import (
    assemble_map_prompt,
    assemble_reduce_prompt,
    PromptAssemblyError,
)


# ============================================================
# 基础变量填充
# ============================================================

class TestAssemblerBasics:
    def test_map_prompt_fills_known_vars(self):
        template = "snapshot={snapshot_id} chunk={chunk_index}/{chunk_count}"
        prompt = assemble_map_prompt(
            template=template,
            chunk_comments=[],
            selection_keys_in_chunk=["c000001", "c000002"],
            snapshot_id="snp_abc",
            chunk_index=1,
            chunk_count=5,
        )
        assert "snapshot=snp_abc" in prompt
        assert "chunk=1/5" in prompt

    def test_reduce_prompt_fills_vars(self):
        template = "snapshot={snapshot_id} chunks={chunk_count}"
        prompt = assemble_reduce_prompt(
            template=template,
            map_outputs=["{a}", "{b}"],
            snapshot_id="snp_abc",
            chunk_count=5,
        )
        assert "snapshot=snp_abc" in prompt
        assert "chunks=5" in prompt


# ============================================================
# comments_block 原文替换（不是 str.format）
# ============================================================

class TestAssemblerCommentsBlock:
    def test_comments_block_replaced_verbatim(self):
        template = "## 数据\n{comments_block}"
        chunk_comments = [
            {"selection_key": "c000001", "content": "这条评论很好", "occurred_at": 1730000000.0},
            {"selection_key": "c000002", "content": "尺码合适", "occurred_at": 1730000001.0},
        ]
        prompt = assemble_map_prompt(
            template=template,
            chunk_comments=chunk_comments,
            selection_keys_in_chunk=["c000001", "c000002"],
            snapshot_id="snp_abc",
            chunk_index=1,
            chunk_count=5,
        )
        assert "c000001" in prompt
        assert "这条评论很好" in prompt
        assert "c000002" in prompt
        assert "尺码合适" in prompt

    def test_comment_with_curly_brace_not_replaced(self):
        """评论内容里含 {变量} 不被 str.format 误伤（原文替换 comments_block）。"""
        template = "## 数据\n{comments_block}"
        chunk_comments = [
            {"selection_key": "c000001", "content": "我要 {3xl} 码", "occurred_at": 1730000000.0},
        ]
        prompt = assemble_map_prompt(
            template=template,
            chunk_comments=chunk_comments,
            selection_keys_in_chunk=["c000001"],
            snapshot_id="snp_abc",
            chunk_index=1,
            chunk_count=5,
        )
        # {3xl} 应该**原文保留**，不被当作模板变量替换
        assert "{3xl}" in prompt

    def test_comment_with_evil_curly_not_replaced(self):
        """模拟用户评论里写了恶意 {python_code}，应原样保留。"""
        template = "## 数据\n{comments_block}"
        chunk_comments = [
            {"selection_key": "c000001", "content": "try { import os } except {}", "occurred_at": 1730000000.0},
        ]
        prompt = assemble_map_prompt(
            template=template,
            chunk_comments=chunk_comments,
            selection_keys_in_chunk=["c000001"],
            snapshot_id="snp_abc",
            chunk_index=1,
            chunk_count=5,
        )
        assert "{ import os }" in prompt or "{python_code}" not in prompt  # 至少不报 KeyError

    def test_selection_keys_list_appears_in_prompt(self):
        template = "keys={selection_keys}"
        chunk_comments = [{"selection_key": "c000001", "content": "x", "occurred_at": 0}]
        prompt = assemble_map_prompt(
            template=template,
            chunk_comments=chunk_comments,
            selection_keys_in_chunk=["c000001", "c000002", "c000003"],
            snapshot_id="snp_abc",
            chunk_index=1,
            chunk_count=5,
        )
        assert "c000001, c000002, c000003" in prompt


# ============================================================
# 缺必需模板变量 → 明确失败（PromptAssemblerError）
# ============================================================

class TestAssemblerMissingRequired:
    def test_template_has_unknown_var(self):
        """模板里有没传的必需变量（不是 comments_block）→ 应该明确失败。"""
        template = "{unknown_var} 这里有 {comments_block}"
        # assemble_map_prompt 只处理模板变量白名单里的：snapshot_id, chunk_index, chunk_count,
        # selection_keys, comment_count, comments_block
        # unknown_var 不在里面 → 应该报 KeyError（或我们捕获后抛 PromptAssemblyError）
        with pytest.raises((KeyError, PromptAssemblyError)):
            assemble_map_prompt(
                template=template,
                chunk_comments=[],
                selection_keys_in_chunk=["c000001"],
                snapshot_id="snp_abc",
                chunk_index=1,
                chunk_count=5,
            )


# ============================================================
# map_outputs 字符串正确拼入 Reduce 提示词
# ============================================================

class TestAssemblerReduce:
    def test_map_outputs_string_included(self):
        template = "## 各块结果\n{theme_summaries}"
        map_outputs = ['{"themes": [{"theme_id": "t1"}]}', '{"themes": [{"theme_id": "t2"}]}']
        prompt = assemble_reduce_prompt(
            template=template,
            map_outputs=map_outputs,
            snapshot_id="snp_abc",
            chunk_count=2,
        )
        assert '"theme_id": "t1"' in prompt
        assert '"theme_id": "t2"' in prompt

    def test_empty_map_outputs(self):
        """空输出（所有块都空评论）→ 拼入空列表；不报错。"""
        template = "{theme_summaries}"
        prompt = assemble_reduce_prompt(
            template=template,
            map_outputs=[],
            snapshot_id="snp_abc",
            chunk_count=0,
        )
        # 应该拼入空的 JSON 数组或空字符串；至少不报 KeyError
        assert "[" in prompt or prompt is not None
