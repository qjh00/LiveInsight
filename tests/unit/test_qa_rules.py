"""单轮问答问题校验单元测试（domain 层纯函数，零依赖）。

覆盖：
  - None / 空串 / 全空白 / 单字 → 拦截
  - 长度刚好 200 / 201 → 边界
  - 正常问题 → 放行
  - question_hash → 确定性 + 去空白后一致
"""
from __future__ import annotations

import pytest

from liveinsight.domain.qa_rules import (
    MAX_QUESTION_LENGTH,
    MIN_QUESTION_LENGTH,
    question_hash,
    validate_question,
)


class TestValidateQuestion_Basic:
    """基础输入校验。"""

    def test_none_rejected(self):
        assert validate_question(None) == "问题不能为空"

    def test_empty_string_rejected(self):
        assert validate_question("") == "问题不能为空（至少两个有效字符）"

    def test_all_whitespace_rejected(self):
        assert validate_question("   ") == "问题不能为空（至少两个有效字符）"

    def test_tabs_and_newlines_rejected(self):
        assert validate_question("\t\n  \t ") == "问题不能为空（至少两个有效字符）"

    def test_single_char_rejected(self):
        assert validate_question("?") == f"问题太短（至少 {MIN_QUESTION_LENGTH} 个字符）"

    def test_two_char_input_accepted(self):
        # 英文两字符 ≥ MIN=2，应合法
        assert validate_question("hi") is None


class TestValidateQuestion_Normal:
    """正常问题放行。"""

    def test_simple_question_accepted(self):
        assert validate_question("今天有优惠券吗？") is None

    def test_english_question_accepted(self):
        assert validate_question("What is the shipping time?") is None

    def test_with_leading_trailing_whitespace_stripped(self):
        # 去空白后有效 → 放行
        assert validate_question("  发货时间有什么问题  ") is None

    def test_min_length_exactly_two(self):
        assert validate_question("好吗") is None

    def test_chinese_with_english_mixed(self):
        assert validate_question("这款衣服适合 158cm 穿吗？") is None


class TestValidateQuestion_LengthBoundary:
    """长度边界测试。"""

    def test_exactly_max_length_accepted(self):
        # 构造一个长度恰好 200 的字符串
        text = "中" * MAX_QUESTION_LENGTH
        assert len(text) == MAX_QUESTION_LENGTH
        assert validate_question(text) is None

    def test_max_plus_one_rejected(self):
        text = "中" * (MAX_QUESTION_LENGTH + 1)
        assert validate_question(text) is not None
        assert "太长" in validate_question(text)  # type: ignore[operator]

    def test_max_length_without_punctuation_accepted(self):
        # 刚好 MAX 个英文字符
        text = "a" * MAX_QUESTION_LENGTH
        assert validate_question(text) is None


class TestQuestionHash:
    """问题哈希确定性。"""

    def test_same_input_same_hash(self):
        h1 = question_hash("发货时间")
        h2 = question_hash("发货时间")
        assert h1 == h2

    def test_different_input_different_hash(self):
        h1 = question_hash("发货时间")
        h2 = question_hash("价格问题")
        assert h1 != h2

    def test_whitespace_insensitive(self):
        # strip 后应该生成相同哈希
        h1 = question_hash("发货时间")
        h2 = question_hash("  发货时间  ")
        assert h1 == h2

    def test_hash_starts_with_q_prefix(self):
        h = question_hash("发货时间")
        assert h.startswith("q:")

    def test_hash_length_is_26(self):
        # "q:" (2) + 24 hex chars = 26
        h = question_hash("任意问题")
        assert len(h) == 26

    def test_empty_string_hashes_still(self):
        # 空串也能生成哈希（validate 会拦，但 hash 本身不拦）
        h = question_hash("")
        assert h.startswith("q:")
        assert len(h) == 26
