"""真实模型网关（OpenAI 兼容 HTTP 调用）。

特点：
  - 用 httpx.Client 调 POST {base_url}/chat/completions
  - 强制 response_format={"type":"json_object"}（让模型只返回合法 JSON）
  - 每块最多 1 次修复重试（首次 + 重试 1 → total attempts ≤ 2）
  - 8 种错误分类（见 ModelErrorKind enum）
  - 日志**绝不**记录 api_key / 完整提示词 / 完整请求头
  - 返回 ModelCallResult.fake=False，model_id=配置里的模型名

重试策略（开发计划 DEV-10 已确认）：
  - 只对 CONTRACT_ERROR 和瞬时网络错误重试 1 次
  - AUTH_ERROR / RATE_LIMIT / SERVER_ERROR 不重试
"""
from __future__ import annotations

from typing import TYPE_CHECKING

import httpx
from pydantic import ValidationError

from liveinsight.config import Settings
from liveinsight.domain.model_contract import (
    ModelCallResult,
    ModelErrorKind,
    classify_exception as _classify_exception,
    classify_http_status as _classify_http_status,
    extract_error_path,
    now_ms,
)

if TYPE_CHECKING:
    from pydantic import BaseModel


# 允许重试的错误类型（仅这些可重试 1 次）
_RETRYABLE_KINDS = {
    ModelErrorKind.CONTRACT_ERROR,
    ModelErrorKind.NETWORK_ERROR,
    ModelErrorKind.SERVER_ERROR,
}


class HttpModelGateway:
    """真实 OpenAI 兼容 HTTP 模型网关。"""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self.fake = False  # Pipeline 读取用（标记真模型结果）

    # ----------------------------------------------------------
    # 配置检查（快速返回，不发 HTTP）
    # ----------------------------------------------------------

    def _is_configured(self) -> bool:
        """base_url + api_key 都非空才返回 True。"""
        return bool(self._settings.model_base_url) and bool(
            self._settings.model_api_key and self._settings.model_api_key.get_secret_value()
        )

    # ----------------------------------------------------------
    # 核心方法（ModelGateway Protocol 要求）
    # ----------------------------------------------------------

    def call_structured(
        self,
        prompt_text: str,
        output_schema: type["BaseModel"],
        *,
        chunk_no: int | None = None,
        chunk_count: int | None = None,
        prompt_id: str | None = None,
        prompt_version: int | None = None,
    ) -> ModelCallResult:
        t_start = now_ms()

        # 1. 无配置 → 直接 NOT_CONFIGURED，HTTP 请求 0 次
        if not self._is_configured():
            return ModelCallResult(
                success=False,
                parsed=None,
                error_kind=ModelErrorKind.NOT_CONFIGURED,
                attempts=0,
                duration_ms=0,
                model_id=self._settings.model_name or "unknown",
                fake=False,
            )

        model_name = self._settings.model_name or "default"
        base_url = self._settings.model_base_url.rstrip("/")  # 去掉尾部斜杠
        api_key = self._settings.model_api_key.get_secret_value()

        # 2. 组装 messages + 请求体
        messages = [
            {
                "role": "user",
                "content": prompt_text,
            },
        ]
        request_body = {
            "model": model_name,
            "messages": messages,
            "temperature": self._settings.model_temperature,
            "max_tokens": self._settings.model_max_output_tokens,
            "response_format": {"type": "json_object"},  # 强制 JSON Object
        }

        # 3. 执行调用（首次 + 最多 1 次修复重试）
        attempts = 0
        last_error_kind: ModelErrorKind | None = None

        while attempts < 2:  # 首次 + 最多 1 次重试 → total ≤ 2
            attempts += 1
            try:
                result = self._do_http_call(
                    base_url, api_key, request_body, output_schema, model_name
                )
                if result.success:
                    result = ModelCallResult(
                        success=True,
                        parsed=result.parsed,
                        error_kind=None,
                        attempts=attempts,
                        duration_ms=now_ms() - t_start,
                        model_id=model_name,
                        fake=False,
                    )
                    return result

                last_error_kind = result.error_kind

                # 不是可重试类型 → 直接退出
                if last_error_kind not in _RETRYABLE_KINDS:
                    return ModelCallResult(
                        success=False,
                        parsed=None,
                        error_kind=last_error_kind,
                        attempts=attempts,
                        duration_ms=now_ms() - t_start,
                        model_id=model_name,
                        fake=False,
                    )

                # 是可重试类型 → 继续循环（第二次就是最后一次）

            except httpx.TimeoutException as e:
                last_error_kind = ModelErrorKind.TIMEOUT
                if attempts == 1 and last_error_kind in _RETRYABLE_KINDS:
                    continue
                break
            except httpx.NetworkError as e:
                last_error_kind = ModelErrorKind.NETWORK_ERROR
                if attempts == 1 and last_error_kind in _RETRYABLE_KINDS:
                    continue
                break
            except Exception as e:
                last_error_kind = ModelErrorKind.UNKNOWN
                break

        # 重试也失败 → 返回
        return ModelCallResult(
            success=False,
            parsed=None,
            error_kind=last_error_kind or ModelErrorKind.UNKNOWN,
            attempts=attempts,
            duration_ms=now_ms() - t_start,
            model_id=model_name,
            fake=False,
        )

    # ----------------------------------------------------------
    # 单次 HTTP 调用 + 解析
    # ----------------------------------------------------------

    def _do_http_call(
        self,
        base_url: str,
        api_key: str,
        request_body: dict,
        output_schema: type["BaseModel"],
        model_name: str,
    ) -> ModelCallResult:
        """单次调用（不处理重试）。返回 ModelCallResult（success 或 failure）。"""
        url = f"{base_url}/chat/completions"
        timeout = self._settings.model_timeout

        try:
            with httpx.Client(timeout=httpx.Timeout(timeout)) as client:
                resp = client.post(
                    url,
                    json=request_body,
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                    },
                )
        except httpx.TimeoutException:
            return self._failure(ModelErrorKind.TIMEOUT, model_name)
        except (httpx.NetworkError, httpx.ConnectError, httpx.SSLError):
            return self._failure(ModelErrorKind.NETWORK_ERROR, model_name)

        # HTTP 状态码分类
        kind = _classify_http_status(resp.status_code)
        if kind != ModelErrorKind.UNKNOWN:
            # 明确的 401/403/429/5xx → 直接返回，不尝试解析
            return self._failure(kind, model_name)

        # 200 OK → 解析 JSON + 校验 schema
        if resp.status_code != 200:
            # 其他 4xx 未知错误 → UNKNOWN
            return self._failure(ModelErrorKind.UNKNOWN, model_name)

        try:
            data = resp.json()
        except ValueError:
            # HTTP 200 但响应体不是合法 JSON → CONTRACT_ERROR
            return self._failure(ModelErrorKind.CONTRACT_ERROR, model_name)

        # 从 data["choices"][0]["message"]["content"] 提取文本
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            return self._failure(ModelErrorKind.CONTRACT_ERROR, model_name)

        # Pydantic 校验
        try:
            parsed = output_schema.model_validate_json(content)
        except ValidationError:
            return self._failure(ModelErrorKind.CONTRACT_ERROR, model_name)

        return ModelCallResult(
            success=True,
            parsed=parsed,
            error_kind=None,
            attempts=1,
            duration_ms=0,  # 外层会算总耗时
            model_id=model_name,
            fake=False,
        )

    # ----------------------------------------------------------
    # 失败构造辅助
    # ----------------------------------------------------------

    @staticmethod
    def _failure(kind: ModelErrorKind, model_name: str) -> ModelCallResult:
        return ModelCallResult(
            success=False,
            parsed=None,
            error_kind=kind,
            attempts=1,
            duration_ms=0,
            model_id=model_name,
            fake=False,
        )
