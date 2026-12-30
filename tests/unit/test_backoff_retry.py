"""DEV-27 T2（BUG-01）指数退避重试单元测试。

覆盖规格 §8.2：
  1. 可重试错误（RATE_LIMIT/SERVER_ERROR/TIMEOUT/NETWORK）2 失败 1 成功 → SUCCEEDED + retry_log
  2. 4 次全失败（1 初始 + 3 重试）→ FAILED + 全留痕
  3. AUTH/CONTRACT/BAD_REQUEST/NOT_FOUND 确定性错误零重试
  4. 429 + Retry-After: 5 → 等待 ≥ 5 秒
退避时间用 fake sleep 记录，不真等。
"""
from __future__ import annotations

import time

import pytest

from liveinsight.adapters.model_real import RealModelConfig, RealModelGateway
from liveinsight.domain.model_contract import (
    ModelCallResult,
    ModelErrorKind,
    RETRYABLE_ERROR_KINDS,
)


def _make_gateway() -> RealModelGateway:
    cfg = RealModelConfig(
        provider="dashscope",
        api_key="sk-test-key-xxxxx",
        base_url="https://fake.api/chat/completions",
        model_id="qwen3.8-flash",
    )
    return RealModelGateway(cfg)


def _fail(kind: ModelErrorKind, retry_after: float = 0.0) -> ModelCallResult:
    return ModelCallResult(
        success=False, parsed=None, error_kind=kind,
        attempts=1, duration_ms=0, model_id="qwen3.8-flash", fake=False,
        error_detail=f"{kind.value} test", retry_after_seconds=retry_after,
    )


def _ok() -> ModelCallResult:
    from liveinsight.domain.model_contract import ThemeMapOutput
    return ModelCallResult(
        success=True, parsed=ThemeMapOutput(themes=[]), error_kind=None,
        attempts=1, duration_ms=0, model_id="qwen3.8-flash", fake=False,
    )


@pytest.fixture()
def fake_sleep(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(time, "sleep", lambda s: sleeps.append(s))
    return sleeps


class TestBackoffRetry:
    def test_retryable_failures_then_success(self, fake_sleep):
        gw = _make_gateway()
        outcomes = [_fail(ModelErrorKind.RATE_LIMIT), _fail(ModelErrorKind.SERVER_ERROR), _ok()]
        gw._do_call = lambda *a, **k: outcomes.pop(0)  # type: ignore

        result = gw.call_structured("p", output_schema=object)  # schema 由 stub 忽略

        assert result.success is True
        assert result.attempts == 3
        assert len(result.retry_log) == 2
        # 退避 1s → 4s（±20% 抖动）
        assert len(fake_sleep) == 2
        assert 0.8 <= fake_sleep[0] <= 1.2
        assert 3.2 <= fake_sleep[1] <= 4.8

    def test_retry_exhausted_after_4_attempts(self, fake_sleep):
        gw = _make_gateway()
        gw._do_call = lambda *a, **k: _fail(ModelErrorKind.RATE_LIMIT)  # type: ignore

        result = gw.call_structured("p", output_schema=object)

        assert result.success is False
        assert result.error_kind == ModelErrorKind.RATE_LIMIT
        assert result.attempts == 4  # 1 初始 + 3 重试
        assert len(result.retry_log) == 4  # 全部失败尝试留痕（§8.2.2）
        assert len(fake_sleep) == 3

    def test_deterministic_errors_no_retry(self, fake_sleep):
        for kind in (
            ModelErrorKind.AUTH_ERROR,
            ModelErrorKind.CONTRACT_ERROR,
            ModelErrorKind.BAD_REQUEST,
            ModelErrorKind.NOT_FOUND,
        ):
            gw = _make_gateway()
            calls = {"n": 0}

            def stub(*a, **k):
                calls["n"] += 1
                return _fail(kind)

            gw._do_call = stub  # type: ignore
            result = gw.call_structured("p", output_schema=object)
            assert result.success is False
            assert result.attempts == 1, f"{kind} 不应重试"
            assert calls["n"] == 1

    def test_retry_after_header_takes_precedence(self, fake_sleep):
        gw = _make_gateway()
        outcomes = [_fail(ModelErrorKind.RATE_LIMIT, retry_after=5.0), _ok()]
        gw._do_call = lambda *a, **k: outcomes.pop(0)  # type: ignore

        result = gw.call_structured("p", output_schema=object)

        assert result.success is True
        assert fake_sleep[0] >= 5.0

    def test_retryable_set_matches_spec(self):
        assert RETRYABLE_ERROR_KINDS == {
            ModelErrorKind.RATE_LIMIT,
            ModelErrorKind.SERVER_ERROR,
            ModelErrorKind.TIMEOUT,
            ModelErrorKind.NETWORK_ERROR,
        }
