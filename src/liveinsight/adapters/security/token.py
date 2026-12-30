"""一次性启动令牌：启动时生成、只存内存、重启失效。

这是方案 A+B 的最小实现：令牌不落文件/日志/数据库，
只通过控制台打印一次（启动时）。后续升级到 Cookie/CSRF 时，
令牌来源会变化，但本模块的生成与校验函数保持不变。

安全保证：
- 用 secrets.token_urlsafe（密码学安全随机源，不是 random）
- 令牌比较用 secrets.compare_digest（防止时序攻击）
"""
from __future__ import annotations

import secrets


def generate_token() -> str:
    """生成 24 字节 URL-safe 随机令牌（等价于 ~32 base64url 字符，熵 ~128 bit）。"""
    return secrets.token_urlsafe(24)


def tokens_equal(a: str | None, b: str | None) -> bool:
    """恒定时间比较两个令牌（防止时序攻击）。任一为 None 返回 False。"""
    if not a or not b:
        return False
    return secrets.compare_digest(a, b)


def token_is_provided(header_value: str | None) -> bool:
    """检查请求头是否携带了令牌（非空即可，不检查值本身）。"""
    return bool(header_value and header_value.strip())
