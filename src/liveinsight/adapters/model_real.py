"""真实模型网关适配器：支持 DashScope 原生 API + OpenAI 兼容模式。

设计目标：
  - 业务层（Pipeline）完全不关心底下是 Fake 还是 Real——只认 ModelGateway Protocol。
  - 默认走 DashScope 原生 API（官方推荐），也支持 OpenAI 兼容协议（换模型零改动）。
  - error_kind 分类复用 domain/model_contract.py 里已有的 classify_http_status / classify_exception。
  - 绝不内联密钥：API Key 从 Settings 读（环境变量或 .env），不写死在代码里。

用法（在 app.py create_app 里）：
  # Settings 里配了 MODEL_API_KEY → 自动走 Real；否则 Fake
  from liveinsight.adapters.model_real import RealModelGateway
  gw = RealModelGateway.from_settings(settings)
  pipeline = AnalysisPipeline(model_gateway=gw, settings=settings)

DashScope 原生 API 参考（官方文档 2026-12-02 更新）：
  - 纯文本：POST https://{WorkspaceId}.cn-beijing.maas.aliyuncs.com/api/v1/services/aigc/text-generation/generation
  - 多模态：POST https://{WorkspaceId}.cn-beijing.maas.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation
  - OpenAI 兼容：POST https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions
"""
from __future__ import annotations

import json
import random
import time
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel, ValidationError

from liveinsight.domain.model_contract import (
    ModelCallResult,
    ModelErrorKind,
    RETRYABLE_ERROR_KINDS,
    classify_exception,
    classify_http_status,
    extract_error_path,
    now_ms,
    redact_detail,
)

# DEV-27 T2（BUG-01）：指数退避（规格 §3.3 / K2）——1s → 4s → 16s，±20% 抖动，最多重试 3 次
RETRY_BACKOFF_DELAYS = (1.0, 4.0, 16.0)
RETRY_BACKOFF_JITTER = 0.2


# ============================================================
# 支持的配置（Settings 里配）
# ============================================================

class RealModelConfig:
    """真实模型配置容器（从 Settings 提取，避免传零散参数）。"""

    def __init__(
        self,
        provider: str,             # "dashscope" / "openai-compatible"
        api_key: str,
        base_url: str,             # DashScope: 包含 {WorkspaceId} 的完整 endpoint
        model_id: str,             # "qwen3.7-plus" / "qwen3.8-flash" / "gpt-4o-mini"
        temperature: float = 0.0, # 确定性输出（MVP 固定 0.0）
        max_tokens: int = 4096,
        timeout_seconds: float = 30.0,
        max_retries: int = 3,      # DEV-27 K2：可重试错误最多再试 3 次（1 初始 + 3 重试）
    ) -> None:
        self.provider = provider
        self.api_key = api_key
        # DEV-28（Token Plan 新调用方法）：允许配置 OpenAI 兼容 base URL（…/v1），
        # 自动补全 /chat/completions 端点后缀；传完整端点则原样使用。
        self.base_url = base_url.rstrip("/")
        if not self.base_url.endswith("/chat/completions"):
            self.base_url += "/chat/completions"
        self.model_id = model_id
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries

    @classmethod
    def from_settings(cls, settings) -> "RealModelConfig | None":
        """从 Settings 对象构造。返回 None 表示没有配任何真实模型参数 → 应用层走 Fake。

        Settings 里的字段名（已在 config.py 声明）：
          model_api_key: SecretStr | None     ← Pydantic 类型，用 .get_secret_value() 取值
          model_provider: str | None
          model_base_url: str | None
          model_name: str | None             ← 对应 RealModelConfig.model_id
          model_timeout: float               ← 对应 timeout_seconds
          model_temperature: float

        环境变量名 fallback（用户可能用百炼 SDK 标准名 DASHSCOPE_API_KEY）：
          优先顺序：settings.model_api_key（MODEL_API_KEY）→ os.environ["DASHSCOPE_API_KEY"]
        """
        import os

        # 1. 先从 Settings 读（字段 validation_alias="MODEL_API_KEY"）
        secret = getattr(settings, "model_api_key", None)
        api_key = None
        if secret is not None:
            api_key = secret.get_secret_value().strip() if hasattr(secret, "get_secret_value") else str(secret).strip()

        # 2. Fallback：读百炼 SDK 标准环境变量 DASHSCOPE_API_KEY
        if not api_key:
            api_key = (os.environ.get("DASHSCOPE_API_KEY") or "").strip()

        if not api_key:
            return None

        provider = getattr(settings, "model_provider", None) or os.environ.get("MODEL_PROVIDER") or "dashscope"
        base_url = (
            getattr(settings, "model_base_url", None)
            or os.environ.get("MODEL_BASE_URL")
            or _default_base_url(provider, api_key)
        )
        model_name = (
            getattr(settings, "model_name", None)
            or os.environ.get("MODEL_NAME")
            or "qwen3.7-plus"
        ).strip()
        timeout = getattr(settings, "model_timeout", 30.0) or float(os.environ.get("MODEL_TIMEOUT", 30.0))
        temperature = getattr(settings, "model_temperature", 0.0) or float(os.environ.get("MODEL_TEMPERATURE", 0.0))

        return cls(
            provider=provider,
            api_key=api_key,
            base_url=base_url,
            model_id=model_name,
            temperature=round(temperature, 2),
            timeout_seconds=float(timeout),
        )

    def __repr__(self) -> str:
        # 绝不泄露 API Key
        masked_key = self.api_key[:4] + "..." + self.api_key[-4:] if len(self.api_key) >= 8 else "****"
        return f"RealModelConfig(provider={self.provider}, model={self.model_id}, key={masked_key})"


def _default_base_url(provider: str, api_key: str) -> str:
    """根据 provider 返回默认 base_url。"""
    if provider == "dashscope":
        # Token Plan 专属 Key（sk-sp- 前缀）必须配套 Token Plan 网关，与按量网关完全隔离。
        # 显式配置 MODEL_BASE_URL 时优先使用显式值，这里是自动配对兜底。
        if api_key.startswith("sk-sp-"):
            return "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1/chat/completions"
        # DashScope 原生 API 需要 WorkspaceId。如果 key 开头是 "sk-"（百炼 API Key 格式），
        # 但用户没配 WorkspaceId → 降级走 OpenAI 兼容模式（不需要 WorkspaceId）。
        # 注意：真实生产应该显式配 WorkspaceId 走原生 API，这里是兜底。
        return "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
    if provider == "openai-compatible":
        return "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
    raise ValueError(f"不支持的 provider: {provider}")


# ============================================================
# RealModelGateway
# ============================================================

class RealModelGateway:
    """真实模型网关。业务层 Pipeline 不关心底下到底是 Fake 还是 Real。"""

    def __init__(self, config: RealModelConfig) -> None:
        self._cfg = config
        self.fake = False  # Pipeline 读取用（明确标记是真实模型结果）
        self._model_id = config.model_id  # 直接挂在实例上，Pipeline 用 getattr 读
        # PERF-OPT：单个 Client 实例复用连接池 + HTTP/2 + keep-alive
        self._client = httpx.Client(
            timeout=config.timeout_seconds,
            limits=httpx.Limits(
                max_connections=max(config.max_retries + 2, 5),
                max_keepalive_connections=5,
                keepalive_expiry=60,
            ),
            http2=False,  # HTTP/1.1 + keep-alive（避免额外 h2 依赖）
        )

    def close(self) -> None:
        try:
            self._client.close()
        except Exception:
            pass

    @classmethod
    def from_settings(cls, settings) -> "RealModelGateway | None":
        cfg = RealModelConfig.from_settings(settings)
        return cls(cfg) if cfg else None

    def call_structured(
        self,
        prompt_text: str,
        output_schema: type[BaseModel],
        *,
        chunk_no: int | None = None,
        chunk_count: int | None = None,
        prompt_id: str | None = None,
        prompt_version: int | None = None,
    ) -> ModelCallResult:
        """调真实 LLM → 返回结构化 ModelCallResult。

        签名严格对齐 ports/model_gateway.py 的 ModelGateway 协议（关键字元数据参数），
        不得少参——否则管线按协议传参会在真实装配时抛 TypeError。

        错误分类复用 classify_http_status / classify_exception。
        可重试错误（TIMEOUT / NETWORK_ERROR / SERVER_ERROR）自动再试 1 次。
        CONTRACT_ERROR（schema 不匹配）不重试。
        """
        t_start = now_ms()
        attempts = 0
        last_error_kind: ModelErrorKind | None = None
        last_error_detail: str = ""
        retry_after = 0.0
        retry_log: list[tuple] = []
        usage_total: dict | None = None  # DEV-28 REQ-28-02：跨重试累计 token 用量

        while True:
            attempts += 1
            try:
                result = self._do_call(prompt_text, output_schema)
                if result.usage:
                    usage_total = _merge_usage(usage_total, result.usage)
                # 成功 → 直接返回
                if result.success:
                    return ModelCallResult(
                        success=True,
                        parsed=result.parsed,
                        error_kind=None,
                        attempts=attempts,
                        duration_ms=now_ms() - t_start,
                        model_id=self._cfg.model_id,
                        fake=False,
                        retry_log=tuple(retry_log),
                        usage=usage_total,
                    )
                # 失败 → 记录状态，决定是否重试
                last_error_kind = result.error_kind
                last_error_detail = result.error_detail or ""
                retry_after = result.retry_after_seconds or 0.0
            except Exception as exc:
                last_error_kind = classify_exception(exc)
                last_error_detail = redact_detail(str(exc))
                retry_after = 0.0

            # DEV-27 T2：全部失败尝试留痕（§3.6：尝试序号 + 分类 + 脱敏摘要 + 时间戳）
            retry_log.append((
                attempts,
                (last_error_kind or ModelErrorKind.UNKNOWN).value,
                last_error_detail,
                now_ms(),
            ))

            # 仅可重试错误退避重试（§3.3）；确定性错误（AUTH/CONTRACT/BAD_REQUEST 等）立即失败
            if last_error_kind not in RETRYABLE_ERROR_KINDS:
                break
            if attempts > self._cfg.max_retries:
                break

            delay = RETRY_BACKOFF_DELAYS[min(attempts - 1, len(RETRY_BACKOFF_DELAYS) - 1)]
            delay *= random.uniform(1 - RETRY_BACKOFF_JITTER, 1 + RETRY_BACKOFF_JITTER)
            if retry_after > 0:
                delay = max(delay, retry_after)  # 429 Retry-After 优先（§8.2.4）
            time.sleep(delay)

        # 所有重试用完 → 返回最终失败
        return ModelCallResult(
            success=False,
            parsed=None,
            error_kind=last_error_kind or ModelErrorKind.UNKNOWN,
            attempts=attempts,
            duration_ms=now_ms() - t_start,
            model_id=self._cfg.model_id,
            fake=False,
            error_detail=last_error_detail,
            retry_log=tuple(retry_log),
            usage=usage_total,
        )

    def _do_call(
        self, prompt_text: str, output_schema: type[BaseModel],
    ) -> "ModelCallResult":
        """单次调用（不含重试）。"""
        try:
            # PERF-OPT：复用 self._client 连接池（而非每次 httpx.post 新建连接）
            resp = self._client.post(
                self._cfg.base_url,
                headers={
                    "Authorization": f"Bearer {self._cfg.api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": self._cfg.model_id,
                    "messages": [{"role": "user", "content": prompt_text}],
                    "temperature": self._cfg.temperature,
                    "max_tokens": self._cfg.max_tokens,
                    "response_format": {"type": "json_object"},  # 强制 JSON 输出
                },
                timeout=self._cfg.timeout_seconds,
            )
        except httpx.TimeoutException as exc:
            return ModelCallResult(
                success=False, parsed=None, error_kind=ModelErrorKind.TIMEOUT,
                attempts=1, duration_ms=0, model_id=self._cfg.model_id, fake=False,
                error_detail=f"请求超时（{self._cfg.timeout_seconds}s）",
            )
        except httpx.NetworkError as exc:
            return ModelCallResult(
                success=False, parsed=None, error_kind=ModelErrorKind.NETWORK_ERROR,
                attempts=1, duration_ms=0, model_id=self._cfg.model_id, fake=False,
                error_detail=redact_detail(f"网络错误: {type(exc).__name__} {exc}"),
            )

        # HTTP 层错误
        if resp.status_code != 200:
            kind = classify_http_status(resp.status_code)
            # DEV-27 T2：解析 429 Retry-After（秒），退避等待优先采用
            retry_after = 0.0
            raw_ra = (resp.headers or {}).get("Retry-After", "") if hasattr(resp, "headers") else ""
            try:
                retry_after = max(0.0, float(raw_ra))
            except (TypeError, ValueError):
                retry_after = 0.0
            return ModelCallResult(
                success=False, parsed=None, error_kind=kind,
                attempts=1, duration_ms=0, model_id=self._cfg.model_id, fake=False,
                error_detail=redact_detail(f"HTTP {resp.status_code}: {resp.text}"),
                retry_after_seconds=retry_after,
            )

        # 解析响应 JSON
        try:
            payload = resp.json()
        except Exception:
            return ModelCallResult(
                success=False, parsed=None, error_kind=ModelErrorKind.UNKNOWN,
                attempts=1, duration_ms=0, model_id=self._cfg.model_id, fake=False,
                error_detail="响应无法解析为 JSON",
            )

        # DEV-28 REQ-28-02：usage 留痕（响应里的 token 用量；上游未返回 → None 缺省降级）
        usage = payload.get("usage") if isinstance(payload, dict) else None
        if not isinstance(usage, dict):
            usage = None

        # OpenAI 兼容格式取 content
        try:
            content = payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError):
            return ModelCallResult(
                success=False, parsed=None, error_kind=ModelErrorKind.UNKNOWN,
                attempts=1, duration_ms=0, model_id=self._cfg.model_id, fake=False,
                error_detail="响应缺少 choices[0].message.content",
                usage=usage,
            )

        # content 可能被 ```json ... ``` 包裹（LLM 调皮）→ 清洗
        content = _strip_markdown_code_fence(content)

        # Schema 校验
        try:
            parsed = output_schema.model_validate_json(content)
        except ValidationError as ve:
            # schema 不匹配 → CONTRACT_ERROR
            return ModelCallResult(
                success=False, parsed=None, error_kind=ModelErrorKind.CONTRACT_ERROR,
                attempts=1, duration_ms=0, model_id=self._cfg.model_id, fake=False,
                error_detail=f"Schema 不匹配于 {extract_error_path(ve.errors())}",
                usage=usage,
            )

        return ModelCallResult(
            success=True,
            parsed=parsed,
            error_kind=None,
            attempts=1,
            duration_ms=0,
            model_id=self._cfg.model_id,
            fake=False,
            error_detail="",
            usage=usage,
        )


# ============================================================
# 工具函数
# ============================================================

def _merge_usage(total: dict | None, u: dict) -> dict:
    """DEV-28 REQ-28-02：合并多次调用的 usage（token 用量）计数。"""
    out = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    for src in (total or {}, u or {}):
        for k in out:
            out[k] += int(src.get(k) or 0)
    return out

def _strip_markdown_code_fence(text: str) -> str:
    """LLM 经常把 JSON 输出包在 ```json ... ``` 里——剥掉。"""
    s = text.strip()
    if s.startswith("```json") or s.startswith("```JSON"):
        s = s[len("```json"):] if s.startswith("```json") else s[len("```JSON"):]
        if s.endswith("```"):
            s = s[:-3]
        s = s.strip()
    elif s.startswith("```"):
        s = s[3:]
        if s.endswith("```"):
            s = s[:-3]
        s = s.strip()
    return s
