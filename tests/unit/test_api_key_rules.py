"""DEV-35 ENT-T1b：API Key 领域纯函数单元测试。

覆盖：
  - generate_api_key：li_ 前缀 + 随机串格式
  - hash_api_key：SHA-256(salt + key) 格式 + 每次生成不同 salt
  - verify_api_key：恒定时间比较 + salt 无关验证
  - derive_prefix：从明文 key 提取 li_xxxx 前缀
  - key_id / session_id 等标识生成
"""
from __future__ import annotations

import hmac
import re

import pytest

# SUT（被测模块，TDD Red 阶段尚不存在）
from liveinsight.domain import api_key_rules


# ============================================================
# generate_api_key
# ============================================================

def test_generate_api_key_format():
    key = api_key_rules.generate_api_key()
    assert key.startswith("li_")
    # 去掉前缀后应为 urlsafe base64（无斜杠、无加号、只有字母数字和减号下划线）
    body = key[3:]
    assert len(body) >= 32
    assert re.match(r"^[A-Za-z0-9_-]+$", body), f"非法字符: {body}"


def test_generate_api_key_uniqueness():
    """连续生成 100 个 key 应无重复。"""
    keys = {api_key_rules.generate_api_key() for _ in range(100)}
    assert len(keys) == 100


# ============================================================
# hash_api_key + verify_api_key（核心安全）
# ============================================================

def test_hash_and_verify_roundtrip():
    """明文 key 先 hash 再 verify 应 True。"""
    key = api_key_rules.generate_api_key()
    lookup_hash, salt, salted_hash = api_key_rules.hash_api_key(key)
    assert api_key_rules.verify_api_key(key, salted_hash, salt) is True


def test_verify_wrong_key_returns_false():
    wrong = "li_" + "a" * 32
    key = api_key_rules.generate_api_key()
    lookup_hash, salt, salted_hash = api_key_rules.hash_api_key(key)
    assert api_key_rules.verify_api_key(wrong, salted_hash, salt) is False


def test_hash_produces_different_salts_each_call():
    """相同 key 两次 hash 应得到不同 salt（防彩虹表）。"""
    key = api_key_rules.generate_api_key()
    l1, s1, h1 = api_key_rules.hash_api_key(key)
    l2, s2, h2 = api_key_rules.hash_api_key(key)
    assert s1 != s2  # salt 不同
    assert l1 == l2  # lookup_hash 相同（都是 SHA-256(plaintext)）
    # 但各自都能验证通过
    assert api_key_rules.verify_api_key(key, h1, s1) is True
    assert api_key_rules.verify_api_key(key, h2, s2) is True


def test_hash_output_is_hex():
    key = api_key_rules.generate_api_key()
    lookup_hash, salt, salted_hash = api_key_rules.hash_api_key(key)
    for v in (lookup_hash, salt, salted_hash):
        assert re.match(r"^[0-9a-f]+$", v), f"应为 hex: {v}"


def test_verify_empty_or_none_inputs():
    assert api_key_rules.verify_api_key("", "abc", "def") is False
    assert api_key_rules.verify_api_key(None, "abc", "def") is False
    assert api_key_rules.verify_api_key("li_test", "", "def") is False


# ============================================================
# derive_prefix（明文 key → 展示用前缀）
# ============================================================

def test_derive_prefix():
    key = "li_abcdefghijklmnopqrstuvwxyz012345"
    prefix = api_key_rules.derive_prefix(key)
    assert prefix.startswith("li_")
    assert len(prefix) <= 12


def test_derive_prefix_short_key():
    key = "li_abc"
    prefix = api_key_rules.derive_prefix(key)
    assert prefix == "li_abc"


# ============================================================
# identifier（key_id 生成）
# ============================================================

def test_generate_key_id_format():
    kid = api_key_rules.generate_key_id()
    assert kid.startswith("ak_")
    assert len(kid) == len("ak_") + 12  # 前缀 3 + uuid[:12] 12
