"""DEV-32 T5：compare_merge 提示词组装器单元测试。

覆盖：
- assemble_compare_prompt 正确填充 {compare_question} 与 {session_summaries} 数据块
- compare_question 可选（默认空串，不报错）
- 模板含未知变量 → PromptAssemblyError
- 数据块内容里的 {xxx} 不被当成模板变量误伤（与 comments_block 同口径）
- _format_session_summaries 纯函数格式化
"""
from __future__ import annotations

import pytest

from liveinsight.domain.prompt_assembler import (
    PromptAssemblyError,
    assemble_compare_prompt,
)


class TestAssembleComparePrompt:
    def test_渲染数据块与问题(self):
        template = "问题：{compare_question}\n## 数据\n{session_summaries}"
        sessions = [
            {
                "session_id": "ses_a",
                "session_name": "第一场",
                "themes": [
                    {"label": "尺码", "summary": "有评论问尺码", "selection_keys": ["c001", "c002"]},
                ],
            },
            {
                "session_id": "ses_b",
                "session_name": "第二场",
                "themes": [
                    {"label": "价格", "summary": "有评论问价格", "selection_keys": ["c003"]},
                ],
            },
        ]
        prompt = assemble_compare_prompt(template, sessions, compare_question="主题变化")
        assert "问题：主题变化" in prompt
        assert "ses_a" in prompt and "第一场" in prompt
        assert "ses_b" in prompt and "第二场" in prompt
        assert "尺码" in prompt and "c001" in prompt
        assert "价格" in prompt and "c003" in prompt
        # 占位符已被替换，不再残留
        assert "{session_summaries}" not in prompt
        assert "{compare_question}" not in prompt

    def test_问题可选_默认空不报错(self):
        template = "问题：{compare_question}\n{session_summaries}"
        prompt = assemble_compare_prompt(template, [])
        assert "问题：" in prompt  # 空串替换后只剩前缀

    def test_未知变量拒绝(self):
        template = "{evil_var}\n{session_summaries}"
        with pytest.raises(PromptAssemblyError):
            assemble_compare_prompt(template, [])

    def test_数据块里的花括号不被误伤(self):
        template = "{session_summaries}"
        sessions = [
            {
                "session_id": "ses_a",
                "session_name": "A",
                "themes": [
                    {"label": "x", "summary": "用户写了 {json_like} 文本", "selection_keys": []},
                ],
            }
        ]
        prompt = assemble_compare_prompt(template, sessions)
        # summary 里的 {json_like} 原样保留，不被当变量解析报错
        assert "{json_like}" in prompt

    def test_空场次列表渲染占位(self):
        template = "{session_summaries}"
        prompt = assemble_compare_prompt(template, [])
        assert prompt != "{session_summaries}"  # 已替换为占位文本
