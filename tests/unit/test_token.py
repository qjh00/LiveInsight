"""令牌生成与校验单元测试。"""
import pytest

from liveinsight.adapters.security.token import (
    generate_token,
    token_is_provided,
    tokens_equal,
)


class TestGenerateToken:
    def test_每次生成不同(self):
        a = generate_token()
        b = generate_token()
        assert a != b

    def test_生成格式为非空字符串(self):
        t = generate_token()
        assert isinstance(t, str)
        assert len(t) > 0
        # urlsafe_base64 只包含字母、数字、-_
        import string

        assert all(c in string.ascii_letters + string.digits + "-_" for c in t)

    def test_同一实例两次生成不同(self):
        # secrets.token_urlsafe 应每次独立
        tokens = {generate_token() for _ in range(10)}
        assert len(tokens) == 10


class TestTokensEqual:
    def test_相同令牌匹配(self):
        t = generate_token()
        assert tokens_equal(t, t) is True

    def test_不同令牌不匹配(self):
        assert tokens_equal(generate_token(), generate_token()) is False

    def test_任一为None返回False(self):
        t = generate_token()
        assert tokens_equal(None, t) is False
        assert tokens_equal(t, None) is False
        assert tokens_equal(None, None) is False

    def test_空串不匹配(self):
        assert tokens_equal("", "abc") is False
        assert tokens_equal("abc", "") is False

    def test_部分匹配也不通过(self):
        t = generate_token()
        # 替换末位字符必须与原末位不同（防 t 末位恰为 "X" 时误还原成同一令牌的随机偶发）
        other = "X" if t[-1] != "X" else "Y"
        assert tokens_equal(t[:-1] + other, t) is False
        assert tokens_equal(t, t[:-1] + other) is False


class TestTokenProvided:
    def test_非空即提供(self):
        assert token_is_provided("abc") is True
        assert token_is_provided("  abc  ") is True

    def test_空值即未提供(self):
        assert token_is_provided(None) is False
        assert token_is_provided("") is False
        assert token_is_provided("   ") is False
