"""领域层确定性规则单元测试：归一化、去重键、脱敏、PII 标记。"""
from __future__ import annotations

import re

from liveinsight.domain.identity import (
    dedup_key,
    detect_pii,
    mask_author_name,
    normalize_content,
)


class TestNormalizeContent:
    def test_none_returns_empty(self):
        assert normalize_content(None) == ""

    def test_fullwidth_to_halfwidth(self):
        # 全角字母/空格 → 半角
        assert normalize_content("ＡＢＣ") == "ABC"

    def test_collapse_whitespace(self):
        assert normalize_content("  a   b  ") == "a b"

    def test_strip_leading_trailing(self):
        assert normalize_content("\t hello \n") == "hello"

    def test_empty_after_normalize(self):
        assert normalize_content("   ") == ""


class TestDedupKey:
    def test_with_message_id_uses_m_prefix(self):
        key = dedup_key("room_1", "msg_123", "u1", "hello", 1000.0)
        assert key == "m:room_1:msg_123"

    def test_without_message_id_uses_h_prefix_with_digest_and_second_bucket(self):
        key = dedup_key("room_1", None, "u1", "hello", 1000.7)
        # h:{channel}:{author}:{sha256[:16]}:{floor(occurred_at)}
        assert re.fullmatch(r"h:room_1:u1:[0-9a-f]{16}:1000", key), key

    def test_missing_author_id_uses_empty(self):
        key = dedup_key("room_1", None, None, "hello", 1000.0)
        assert re.fullmatch(r"h:room_1::[0-9a-f]{16}:1000", key), key

    def test_same_second_same_content_same_user_collapses(self):
        a = dedup_key("room_1", None, "u1", "hello", 1000.1)
        b = dedup_key("room_1", None, "u1", "hello", 1000.9)
        assert a == b  # 同秒桶 → 去重相同

    def test_different_content_different_key(self):
        a = dedup_key("room_1", None, "u1", "hello", 1000.0)
        b = dedup_key("room_1", None, "u1", "world", 1000.0)
        assert a != b

    def test_fullwidth_content_normalized_before_dedup(self):
        # 全角内容归一化后与半角去重键相同
        a = dedup_key("room_1", None, "u1", "hello", 1000.0)
        b = dedup_key("room_1", None, "u1", "ｈｅｌｌｏ", 1000.0)
        assert a == b


class TestMaskAuthorName:
    def test_format_user_plus_hex(self):
        masked = mask_author_name("alice")
        assert re.fullmatch(r"用户[0-9A-F]{4}", masked), masked

    def test_different_names_different_suffix(self):
        assert mask_author_name("alice") != mask_author_name("bob")

    def test_empty_returns_default(self):
        assert mask_author_name(None) == "用户0000"
        assert mask_author_name("") == "用户0000"


class TestDetectPii:
    def test_phone_detected(self):
        assert "phone" in detect_pii("电话 13812345678 联系")

    def test_email_detected(self):
        assert "email" in detect_pii("邮箱 a@b.com")

    def test_plain_text_no_flags(self):
        assert detect_pii("正常评论内容") == []

    def test_none_no_flags(self):
        assert detect_pii(None) == []
