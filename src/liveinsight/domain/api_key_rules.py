"""API Key 领域纯函数（DEV-35 ENT-T1b）。

所有函数都是确定性的、无副作用的纯函数，可独立测试。
不依赖数据库、不依赖 HTTP、不写日志。

业务规则来源：
  BR-ENT-002：API Key 格式 li_ 前缀 + 随机串
  BR-ENT-003：SHA-256(salt + key) 存储，永不明文落库
  BR-ENT-004：恒定时间比较（hmac.compare_digest）防时序攻击
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid

_PREFIX = "li_"
_KEY_BODY_BYTES = 24  # token_urlsafe(24) → 32 字符（去掉 = 填充）
_SALT_BYTES = 16      # 16 字节盐 → 32 hex 字符


def generate_api_key() -> str:
    """生成新的 API Key：li_ + urlsafe base64 随机串。

    熵：24 字节 = 192 bit，足够对抗暴力猜测。
    """
    body = secrets.token_urlsafe(_KEY_BODY_BYTES)
    return f"{_PREFIX}{body}"


def generate_key_id() -> str:
    """生成内部 key_id：ak_ + uuid[:12]。"""
    return f"ak_{uuid.uuid4().hex[:12]}"


def hash_api_key(api_key: str) -> tuple[str, str, str]:
    """计算 API Key 的 (lookup_hash, salt, salted_hash)。

    - lookup_hash = SHA-256(api_key)          —— 用于查表（唯一索引），快速定位
    - salt = 随机 16 字节 hex                 —— 防彩虹表
    - salted_hash = SHA-256(salt + api_key)   —— 恒定时间验证

    两个 hash 都存库，lookup_hash 建唯一索引用于快速定位；
    salted_hash + salt 用于恒定时间 verify。
    """
    lookup_hash = hashlib.sha256(api_key.encode("utf-8")).hexdigest()
    salt = secrets.token_hex(_SALT_BYTES)
    salted_hash = hashlib.sha256((salt + api_key).encode("utf-8")).hexdigest()
    return lookup_hash, salt, salted_hash


def verify_api_key(api_key: str | None, salted_hash: str | None, salt: str | None) -> bool:
    """验证明文 API Key 是否匹配存储的 (salt, salted_hash)。

    使用 hmac.compare_digest 恒定时间比较，防时序攻击。
    """
    if not api_key or not salted_hash or not salt:
        return False
    computed = hashlib.sha256((salt + api_key).encode("utf-8")).hexdigest()
    return hmac.compare_digest(computed, salted_hash)


def derive_prefix(api_key: str) -> str:
    """从明文 key 提取展示用前缀（最多 12 字符，含 li_）。

    用于 API Key 列表界面展示，方便用户识别"哪个 key"但不暴露完整 key。
    """
    if len(api_key) <= 12:
        return api_key
    return api_key[:12]
