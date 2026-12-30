"""统一安全中间件：写端点令牌校验 + Origin 白名单。

方案 A+B 最小实现。三层拦截，顺序从上到下：
1. 白名单跳过    → 放行（/health、openapi、docs、favicon）
2. 读方法跳过    → 放行（GET/HEAD/OPTIONS 不触发花钱/删数据）
3. 令牌校验      → POST/PUT/PATCH/DELETE 必须带 X-Session-Token
4. Origin 校验   → 若请求带 Origin/Referer，必须命中 allowed_origins

令牌来源：app.state.boot_token（启动时一次性生成，只存内存）。
后续升级 Cookie/CSRF 时，令牌来源变化但拦截逻辑不变。

不做：Cookie、CSRF 双提交、浏览器登录页——等有真实前端页面再叠加。
"""
from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

if TYPE_CHECKING:  # pragma: no cover - 避免运行时循环导入提示
    pass

logger = logging.getLogger("liveinsight.security")

# 永久白名单（不需要令牌、不需要 Origin 校验）
_WHITELIST_PATHS = frozenset({
    "/health",
    "/health/",
    "/openapi.json",
    "/docs",
    "/docs/",
    "/redoc",
    "/redoc/",
    "/favicon.ico",
})

# 读方法列表（不触发花钱/删数据，不需要令牌）
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _origin_from_url(url: str | None) -> str | None:
    """从完整 URL 里提取 scheme://host[:port] 部分（Origin 语义）。"""
    if not url:
        return None
    try:
        from urllib.parse import urlparse

        p = urlparse(url)
        if p.scheme and p.netloc:
            return f"{p.scheme}://{p.netloc}"
    except Exception:  # noqa: BLE001 - URL 解析失败时当作无 Origin
        return None
    return None


def _origin_allowed(origin: str | None, allowed: frozenset[str]) -> bool:
    if not origin:
        return True  # 本地 curl / HTTP 客户端通常不带 Origin，放行
    return origin in allowed


class SecurityMiddleware(BaseHTTPMiddleware):
    """方案 A+B 安全中间件：写端点必须带 X-Session-Token，且 Origin 必须命中白名单。"""

    def __init__(self, app, *, boot_token: str | None, allowed_origins: frozenset[str]):
        super().__init__(app)
        self._boot_token = boot_token
        self._allowed_origins = allowed_origins

    async def dispatch(self, request: Request, call_next) -> Response:
        path = request.url.path

        # 1. 白名单跳过
        if path in _WHITELIST_PATHS or path.startswith("/api/v1/health"):
            return await call_next(request)

        method = request.method.upper()

        # 2. 读方法跳过（不花钱、不删数据）
        if method in _SAFE_METHODS:
            return await call_next(request)

        # ---- 以下仅针对写方法（POST/PUT/PATCH/DELETE）----

        # DEV-35 ENT-T1：如果已经通过 API Key 鉴权（APIKeyMiddleware 先执行），
        # 跳过启动令牌检查——两层令牌是 OR 关系，有一个有效就行
        if getattr(request.state, "api_key_id", None):
            return await call_next(request)

        # 3. Origin 校验
        origin_header = request.headers.get("origin")
        referer_header = request.headers.get("referer")
        origin = _origin_from_url(origin_header) or _origin_from_url(referer_header)
        if origin and not _origin_allowed(origin, self._allowed_origins):
            logger.warning(
                "跨源写请求被拒",
                extra={"path": path, "origin": origin, "allowed": list(self._allowed_origins)},
            )
            return JSONResponse(
                status_code=403,
                content={
                    "code": "AUTH_ORIGIN_BLOCKED",
                    "message": "跨源请求被拒绝",
                    "stage": "security",
                    "next_action": "请只通过本机回环地址访问（http://127.0.0.1 或 http://localhost）",
                },
            )

        # 4. 令牌校验
        token_header = request.headers.get("x-session-token")
        from liveinsight.adapters.security.token import tokens_equal

        if not token_header:
            logger.warning(
                "写请求缺令牌",
                extra={"path": path, "method": method},
            )
            return JSONResponse(
                status_code=403,
                content={
                    "code": "AUTH_TOKEN_MISSING",
                    "message": "缺少写操作令牌",
                    "stage": "security",
                    "next_action": "请使用启动时控制台打印的一次性令牌，作为 X-Session-Token 请求头",
                },
            )

        if not tokens_equal(token_header, self._boot_token):
            logger.warning(
                "写请求令牌不匹配",
                extra={"path": path, "method": method},
            )
            return JSONResponse(
                status_code=403,
                content={
                    "code": "AUTH_TOKEN_INVALID",
                    "message": "令牌无效",
                    "stage": "security",
                    "next_action": "令牌仅在当次启动有效；如已重启应用，请使用新令牌",
                },
            )

        return await call_next(request)


# ============================================================
# DEV-35 ENT-T3：API 调用审计中间件
# ============================================================


class ApiAuditMiddleware(BaseHTTPMiddleware):
    """DEV-35 ENT-T3：记录每次 API 调用到 api_audit_logs。

    覆盖范围：所有 /api/v1/ 开头的请求（不论成功失败）。
    记录字段：api_key_id（如果有）/ method / path / status_code / duration_ms。
    model_id 和 error_code 需业务层补充（留 NULL）。
    """

    _SKIP_PREFIXES = frozenset({"/health", "/openapi", "/docs", "/redoc"})

    def __init__(self, app, *, get_audit_svc) -> None:
        super().__init__(app)
        self._get_svc = get_audit_svc

    async def dispatch(self, request: Request, call_next) -> Response:
        path = request.url.path
        if not path.startswith("/api/v1/"):
            return await call_next(request)
        if any(path.startswith(p) for p in self._SKIP_PREFIXES):
            return await call_next(request)

        start = time.time()
        api_key_id = getattr(request.state, "api_key_id", None)

        try:
            response = await call_next(request)
        except Exception as exc:
            # 异常也记录审计，标记 500
            self._write_audit(
                api_key_id=api_key_id,
                method=request.method,
                path=path,
                status_code=500,
                duration_ms=int((time.time() - start) * 1000),
                error_code="UNHANDLED_EXCEPTION",
            )
            raise

        self._write_audit(
            api_key_id=api_key_id,
            method=request.method,
            path=path,
            status_code=response.status_code,
            duration_ms=int((time.time() - start) * 1000),
        )
        return response

    def _write_audit(
        self, *, api_key_id, method, path, status_code, duration_ms, error_code=None
    ) -> None:
        """fire-and-forget：审计写失败不影响主链路。"""
        try:
            svc = self._get_svc()
            svc.log_audit(
                api_key_id=api_key_id or "anonymous",
                method=method,
                path=path,
                status_code=status_code,
                duration_ms=duration_ms,
                error_code=error_code,
            )
        except Exception:
            pass  # 审计降级不阻断主链路


class APIKeyMiddleware(BaseHTTPMiddleware):
    """DEV-35 ENT-T1：对外业务 API Key 鉴权中间件。

    策略：有启动令牌 → 放行给 SecurityMiddleware；没有启动令牌 → 强制 API Key。
    这样内部页面/渠道调用（带启动令牌）和对外 API 调用（带 API Key）自动分流。

    两层令牌分工：
      - 启动令牌（X-Session-Token）→ SecurityMiddleware 校验
      - API Key（Authorization: Bearer li_xxx）→ 本中间件校验
    """

    _SKIP_PREFIXES = frozenset({
        "/health", "/openapi", "/docs", "/redoc", "/favicon", "/static",
        "/s/", "/api/internal/",
    })

    def __init__(self, app, *, get_api_key_service, rate_limiter=None) -> None:
        super().__init__(app)
        self._get_svc = get_api_key_service
        self._limiter = rate_limiter

    async def dispatch(self, request: Request, call_next) -> Response:
        path = request.url.path
        method = request.method.upper()

        # 1. 永久白名单
        if any(path.startswith(p) for p in self._SKIP_PREFIXES):
            return await call_next(request)

        # 2. 非 /api/v1/ → 放行
        if not path.startswith("/api/v1/"):
            return await call_next(request)

        # 3. GET/HEAD/OPTIONS → 无条件放行（读端点不花钱）
        if method in {"GET", "HEAD", "OPTIONS"}:
            return await call_next(request)

        # 4. 带了启动令牌 → 放行给 SecurityMiddleware 校验启动令牌
        if request.headers.get("x-session-token"):
            return await call_next(request)

        # 5. 没有启动令牌 → 尝试 API Key
        auth = request.headers.get("authorization", "")
        if auth.startswith("Bearer "):
            plaintext = auth[len("Bearer "):].strip()
            if not plaintext:
                return JSONResponse(
                    status_code=401,
                    content={"code": "AUTH_API_KEY_INVALID", "message": "API Key 格式无效"},
                )
            svc = self._get_svc()
            ok = svc.verify_api_key(plaintext)
            if ok is None:
                return JSONResponse(
                    status_code=401,
                    content={
                        "code": "AUTH_API_KEY_INVALID",
                        "message": "API Key 无效、已禁用或已过期",
                    },
                )

            # 6. 速率限制（ENT-T2：内存滑动窗口兜底保护）
            request.state.api_key_id = ok.get("key_id")
            if self._limiter is not None:
                allowed, retry = self._limiter.try_consume(ok.get("key_id", "unknown"))
                if not allowed:
                    resp = JSONResponse(
                        status_code=429,
                        content={
                            "code": "RATE_LIMITED",
                            "message": "请求过快，请稍后再试",
                        },
                    )
                    if retry is not None:
                        resp.headers["Retry-After"] = str(int(retry) + 1)
                    return resp

            return await call_next(request)
        # 没带 Authorization → 放行给 SecurityMiddleware（返回 403 缺令牌）

        return await call_next(request)
