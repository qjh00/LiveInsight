"""DEV-27 T1（DEBT-06）错误透明化单元测试。

覆盖规格 §8.3：
  1. 错误分类表补全（400/404/408/5xx/网络异常全映射，UNKNOWN 仅兜底）
  2. error_detail 脱敏（sk-/sk-sp-/Bearer/邮箱/手机号 → ***）
  3. error_detail 截断 ≤200 字符
  4. ModelCallResult 携带 error_detail 字段
"""
from __future__ import annotations

import httpx

from liveinsight.domain.model_contract import (
    ModelCallResult,
    ModelErrorKind,
    classify_exception,
    classify_http_status,
    redact_detail,
)


class TestErrorClassificationFull:
    """§8.3.1：分类表全映射，UNKNOWN 仅兜底。"""

    def test_4xx_specific_mapping(self):
        assert classify_http_status(400) == ModelErrorKind.BAD_REQUEST
        assert classify_http_status(401) == ModelErrorKind.AUTH_ERROR
        assert classify_http_status(403) == ModelErrorKind.AUTH_ERROR
        assert classify_http_status(404) == ModelErrorKind.NOT_FOUND
        assert classify_http_status(408) == ModelErrorKind.TIMEOUT
        assert classify_http_status(422) == ModelErrorKind.BAD_REQUEST
        assert classify_http_status(429) == ModelErrorKind.RATE_LIMIT

    def test_5xx_mapping(self):
        assert classify_http_status(500) == ModelErrorKind.SERVER_ERROR
        assert classify_http_status(502) == ModelErrorKind.SERVER_ERROR
        assert classify_http_status(503) == ModelErrorKind.SERVER_ERROR

    def test_unknown_only_fallback(self):
        # 3xx / 2xx / 非常规状态码才落 UNKNOWN
        assert classify_http_status(301) == ModelErrorKind.UNKNOWN
        assert classify_http_status(200) == ModelErrorKind.UNKNOWN

    def test_exception_mapping(self):
        assert classify_exception(httpx.TimeoutException("t")) == ModelErrorKind.TIMEOUT
        assert classify_exception(httpx.ConnectError("n")) == ModelErrorKind.NETWORK_ERROR


class TestErrorDetailRedaction:
    """§8.3.2/8.3.3/8.3.4：脱敏 + 截断。"""

    def test_mask_tokens(self):
        text = "auth failed with key sk-abc123XYZ and sk-sp-789def"
        out = redact_detail(text)
        assert "sk-abc123XYZ" not in out
        assert "sk-sp-789def" not in out
        assert "***" in out

    def test_mask_bearer_header(self):
        out = redact_detail("Authorization: Bearer sk-secret123")
        assert "sk-secret123" not in out
        assert "Bearer" not in out or "Bearer ***" in out or "***" in out

    def test_mask_email_and_phone(self):
        out = redact_detail("联系 user@example.com 或 13812345678 处理")
        assert "user@example.com" not in out
        assert "13812345678" not in out

    def test_truncate_to_200(self):
        out = redact_detail("x" * 500)
        assert len(out) <= 200

    def test_empty_and_none_safe(self):
        assert redact_detail("") == ""
        assert redact_detail("普通错误信息") == "普通错误信息"


class TestModelCallResultDetail:
    """§8.3.2：ModelCallResult 携带 error_detail。"""

    def test_error_detail_field_exists_with_default(self):
        r = ModelCallResult(
            success=False, parsed=None, error_kind=ModelErrorKind.RATE_LIMIT,
            attempts=1, duration_ms=0, model_id="qwen3.7-plus", fake=False,
        )
        assert r.error_detail == ""

    def test_error_detail_carried(self):
        r = ModelCallResult(
            success=False, parsed=None, error_kind=ModelErrorKind.BAD_REQUEST,
            attempts=1, duration_ms=0, model_id="qwen3.7-plus", fake=False,
            error_detail="400 参数错误",
        )
        assert r.error_detail == "400 参数错误"
