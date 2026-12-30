"""API 层依赖注入（FastAPI Depends）。

安全说明：中间件只拦截写方法（POST/PUT/PATCH/DELETE），所有 GET 无条件放行。
但某些 GET 端点虽然是"读"，返回的内容本身属于敏感状态（比如 Session 分享状态），
不应对外无条件暴露。这里提供一个应用层的"启动令牌强制校验"依赖，
让这类 GET 端点也能按需加鉴权。

设计思路：应用层加依赖注入 → 中间件继续只管方法 → 各端点按需叠加鉴权，
避免修改中间件的全局放行规则（会影响大量合法读端点的可用性）。
"""
from __future__ import annotations

from fastapi import Request

from liveinsight.adapters.security.token import tokens_equal
from liveinsight.errors import AppError


def require_boot_token(request: Request) -> None:
    """强制校验 X-Session-Token 请求头是否匹配当前启动令牌。

    与中间件逻辑相同（compare_digest 恒定时间比较），但独立于中间件，
    可按需加在任何端点上（包括 GET 读端点）。
    """
    expected = getattr(request.app.state, "boot_token", None)
    header = request.headers.get("x-session-token")

    if not header:
        raise AppError(
            "AUTH_TOKEN_MISSING",
            "缺少写操作令牌",
            stage="security",
            next_action="请使用启动时控制台打印的一次性令牌，作为 X-Session-Token 请求头",
            status_code=403,
        )

    if not tokens_equal(header, expected):
        raise AppError(
            "AUTH_TOKEN_INVALID",
            "令牌无效",
            stage="security",
            next_action="令牌仅在当次启动有效；如已重启应用，请使用新令牌",
            status_code=403,
        )
