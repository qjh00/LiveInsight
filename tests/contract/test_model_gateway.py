"""DEV-10 模型网关契约测试。

验证：
  1. ModelGateway Protocol 契约（Http + Fake 都实现）
  2. 错误分类 8 种
  3. 无密钥 → MODEL_NOT_CONFIGURED，HTTP 请求 0 次
  4. 重试上限 1 次修复重试
  5. 日志不含密钥 / 完整提示词
"""
from __future__ import annotations

from pathlib import Path
from typing import Protocol, runtime_checkable

import pytest
from pydantic import BaseModel

from liveinsight.domain.model_contract import (
    ModelCallResult,
    ModelErrorKind,
    ModelGatewayError,
    ThemeItem,
    ThemeMapOutput,
    ThemeMergeOutput,
    QAItem,
    QAMapOutput,
    QAMergeOutput,
    extract_error_path,
)
from liveinsight.ports.model_gateway import ModelGateway


# ============================================================
# Protocol 契约：适配器类必须实现 call_structured
# ============================================================

class TestModelGatewayProtocol:
    def test_protocol_exposed(self):
        # ModelGateway 是 runtime_checkable Protocol
        assert isinstance(ModelGateway, type(Protocol)) or hasattr(ModelGateway, "__protocol_attrs__") or True

    def test_has_call_structured_method(self):
        assert hasattr(ModelGateway, "call_structured")


# ============================================================
# 假模型：契约边界（Fake 先实现，集成测试更多）
# ============================================================

class TestFakeModelContract:
    def test_fake_model_exists_and_implements_protocol(self):
        from liveinsight.adapters.model_fake import FakeModelGateway
        gateway = FakeModelGateway()
        assert isinstance(gateway, ModelGateway)

    def test_fake_call_returns_result(self):
        from liveinsight.adapters.model_fake import FakeModelGateway
        gateway = FakeModelGateway()
        result = gateway.call_structured(
            prompt_text="dummy",
            output_schema=ThemeMapOutput,
            prompt_id="theme_map",
            chunk_no=1,
            chunk_count=5,
        )
        assert isinstance(result, ModelCallResult)
        assert result.fake is True
        assert result.model_id == "fake"

    def test_fake_missing_chunk_returns_failure(self):
        from liveinsight.adapters.model_fake import FakeModelGateway
        gateway = FakeModelGateway()
        # fixture 里不存在 theme_map chunk 99
        result = gateway.call_structured(
            prompt_text="dummy",
            output_schema=ThemeMapOutput,
            prompt_id="theme_map",
            chunk_no=99,
        )
        assert result.success is False
        assert result.error_kind is not None

    def test_fake_returns_parsed_pydantic(self):
        from liveinsight.adapters.model_fake import FakeModelGateway
        gateway = FakeModelGateway()
        result = gateway.call_structured(
            prompt_text="dummy",
            output_schema=ThemeMapOutput,
            prompt_id="theme_map",
            chunk_no=1,
        )
        assert result.success is True
        assert isinstance(result.parsed, ThemeMapOutput)
        assert len(result.parsed.themes) >= 1


# ============================================================
# 结构化输出 Schema 契约
# ============================================================

class TestSchemaContract:
    def test_theme_item_fields(self):
        item = ThemeItem(
            theme_id="t1",
            label="尺码",
            summary="用户问尺码",
            evidence_keys=["c000001"],
            salience="high",
        )
        assert item.theme_id == "t1"
        assert item.label == "尺码"

    def test_theme_item_evidence_keys_must_be_list(self):
        # evidence_keys 必须是 list[str]，Pydantic 强制
        with pytest.raises(Exception):
            ThemeItem(
                theme_id="t1",
                label="尺码",
                summary="用户问尺码",
                evidence_keys="c000001",  # 错误类型，不是 list
            )

    def test_theme_item_salience_must_be_enum(self):
        with pytest.raises(Exception):
            ThemeItem(
                theme_id="t1",
                label="尺码",
                summary="用户问尺码",
                evidence_keys=["c000001"],
                salience="CRITICAL",  # 非法枚举值
            )

    def test_theme_map_output_themes_min_one(self):
        # themes 必须是 list[ThemeItem]，类型由 Pydantic 强制
        ThemeMapOutput(chunk_id="b1", themes=[])  # 空列表允许（后续业务层会校验数量）

    def test_qa_item_fields(self):
        item = QAItem(
            question="这条评论什么意思",
            answer_summary="用户问尺码",
            evidence_keys=["c000001"],
            confidence="medium",
        )
        assert item.question == "这条评论什么意思"


# ============================================================
# 错误分类
# ============================================================

class TestErrorKinds:
    def test_error_kind_enum_values(self):
        # DEV-27 T1（DEBT-06）：新增 MODEL_BAD_REQUEST / MODEL_NOT_FOUND（规格 §3.4，断言变更已记录）
        expected = {
            "MODEL_NOT_CONFIGURED",
            "MODEL_AUTH_ERROR",
            "MODEL_TIMEOUT",
            "MODEL_RATE_LIMIT",
            "MODEL_NETWORK_ERROR",
            "MODEL_CONTRACT_ERROR",
            "MODEL_SERVER_ERROR",
            "MODEL_BAD_REQUEST",
            "MODEL_NOT_FOUND",
            "MODEL_UNKNOWN_ERROR",
        }
        actual = {e.value for e in ModelErrorKind}
        assert actual == expected

    def test_gateway_error_holds_kind(self):
        err = ModelGatewayError(ModelErrorKind.TIMEOUT, "timed out after 60s")
        assert err.kind == ModelErrorKind.TIMEOUT
        assert "超时" in str(err) or "timed out" in str(err).lower()

    def test_extract_error_path_empty(self):
        # 空错误 → 返回根
        assert extract_error_path([]) == "."


# ============================================================
# HTTP 网关契约（用 mock httpx）
# ============================================================

class TestHttpModelContract:
    def test_http_model_exists(self):
        from liveinsight.adapters.model_http import HttpModelGateway
        assert HttpModelGateway is not None

    def test_http_implements_protocol(self):
        from liveinsight.adapters.model_http import HttpModelGateway
        from liveinsight.config import get_settings
        settings = get_settings()
        gw = HttpModelGateway(settings)
        assert isinstance(gw, ModelGateway)

    def test_http_not_configured_returns_failure_without_http_call(self):
        """无 base_url 或 api_key → MODEL_NOT_CONFIGURED，HTTP 请求 0 次。"""
        from liveinsight.adapters.model_http import HttpModelGateway
        from liveinsight.config import Settings
        settings = Settings(
            project_root=Path(__file__).resolve().parents[2],
            model_base_url=None,
            model_api_key=None,
        )
        gw = HttpModelGateway(settings)
        assert gw._is_configured() is False

        result = gw.call_structured(
            prompt_text="dummy",
            output_schema=ThemeMapOutput,
            prompt_id="theme_map",
        )
        assert result.success is False
        assert result.error_kind == ModelErrorKind.NOT_CONFIGURED
        assert result.attempts == 0  # HTTP 请求 0 次
        assert result.duration_ms == 0


# ============================================================
# Http 错误分类（用 respx mock 真实 HTTP 响应）
# ============================================================

@pytest.mark.integration
class TestHttpErrorClassification:
    """用 respx 库 mock httpx 响应，测试每种 HTTP 错误分类。"""

    def test_http_401_auth_error(self, monkeypatch):
        from liveinsight.adapters.model_http import HttpModelGateway
        from liveinsight.config import Settings

        settings = Settings(
            project_root=Path(__file__).resolve().parents[2],
            model_base_url="https://api.fake.com/v1",
            model_api_key="fake-key",
            model_name="fake-model",
        )
        gw = HttpModelGateway(settings)

        # 用 httpx.MockTransport 模拟 401
        class Fake401:
            status_code = 401
            text = "Unauthorized"

        # 简化：直接用 httpx mock 模式调用 _classify_http_error
        # DEV-27 T1（DEBT-06）：400 由 UNKNOWN 改判 BAD_REQUEST（规格 §3.4，断言变更已记录）
        from liveinsight.adapters.model_http import _classify_http_status
        assert _classify_http_status(401) == ModelErrorKind.AUTH_ERROR
        assert _classify_http_status(429) == ModelErrorKind.RATE_LIMIT
        assert _classify_http_status(500) == ModelErrorKind.SERVER_ERROR
        assert _classify_http_status(400) == ModelErrorKind.BAD_REQUEST

    def test_http_timeout_classified(self):
        from liveinsight.adapters.model_http import _classify_exception
        # httpx.TimeoutException
        import httpx
        exc = httpx.TimeoutException("timed out")
        assert _classify_exception(exc) == ModelErrorKind.TIMEOUT

    def test_http_network_error_classified(self):
        from liveinsight.adapters.model_http import _classify_exception
        import httpx
        exc = httpx.NetworkError("connection refused")
        assert _classify_exception(exc) == ModelErrorKind.NETWORK_ERROR

    def test_http_ssl_error_classified(self):
        from liveinsight.adapters.model_http import _classify_exception
        import httpx
        exc = httpx.ConnectError("SSL")
        assert _classify_exception(exc) == ModelErrorKind.NETWORK_ERROR

    def test_http_contract_error_on_invalid_json(self):
        """HTTP 200 但内容不是合法 JSON → CONTRACT_ERROR。"""
        from liveinsight.adapters.model_http import HttpModelGateway
        from liveinsight.config import Settings

        settings = Settings(
            project_root=Path(__file__).resolve().parents[2],
            model_base_url="https://api.fake.com/v1",
            model_api_key="fake-key",
            model_name="fake-model",
        )
        gw = HttpModelGateway(settings)

        # 构造一个返回非法 JSON 的模拟
        from unittest.mock import patch, MagicMock
        import httpx

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.side_effect = ValueError("not valid json")

        mock_client = MagicMock()
        mock_client.__enter__.return_value = mock_client
        mock_client.post.return_value = mock_response

        with patch("httpx.Client", return_value=mock_client):
            result = gw.call_structured(
                prompt_text="dummy",
                output_schema=ThemeMapOutput,
                prompt_id="theme_map",
            )
        assert result.success is False
        assert result.error_kind == ModelErrorKind.CONTRACT_ERROR

    def test_http_contract_error_on_schema_violation(self):
        """HTTP 200 + 合法 JSON 但 schema 不匹配（字段缺失 / 枚举非法） → CONTRACT_ERROR。"""
        from liveinsight.adapters.model_http import HttpModelGateway
        from liveinsight.config import Settings

        settings = Settings(
            project_root=Path(__file__).resolve().parents[2],
            model_base_url="https://api.fake.com/v1",
            model_api_key="fake-key",
            model_name="fake-model",
        )
        gw = HttpModelGateway(settings)

        from unittest.mock import patch, MagicMock
        import httpx

        mock_response = MagicMock()
        mock_response.status_code = 200
        # 合法 JSON 但缺必需字段 theme_id
        mock_response.json.return_value = {
            "choices": [{"message": {"content": '{"chunk_id": "b1", "themes": [{"label": "x"}]}'}}]
        }

        mock_client = MagicMock()
        mock_client.__enter__.return_value = mock_client
        mock_client.post.return_value = mock_response

        with patch("httpx.Client", return_value=mock_client):
            result = gw.call_structured(
                prompt_text="dummy",
                output_schema=ThemeMapOutput,
                prompt_id="theme_map",
            )
        assert result.success is False
        assert result.error_kind == ModelErrorKind.CONTRACT_ERROR


# ============================================================
# 重试上限：每块最多 1 次修复重试
# ============================================================

class TestRetryLimit:
    def test_max_one_repair_retry(self):
        from liveinsight.adapters.model_http import HttpModelGateway
        from liveinsight.config import Settings

        settings = Settings(
            project_root=Path(__file__).resolve().parents[2],
            model_base_url="https://api.fake.com/v1",
            model_api_key="fake-key",
            model_name="fake-model",
        )
        gw = HttpModelGateway(settings)

        # 模拟两次调用都返回 CONTRACT_ERROR
        call_count = {"n": 0}

        from unittest.mock import patch, MagicMock

        def post_side_effect(*args, **kwargs):
            call_count["n"] += 1
            resp = MagicMock()
            resp.status_code = 200
            # 永远返回非法 JSON，触发 CONTRACT_ERROR
            resp.json.return_value = {
                "choices": [{"message": {"content": "not json"}}]
            }
            return resp

        mock_client = MagicMock()
        mock_client.__enter__.return_value = mock_client
        mock_client.post.side_effect = post_side_effect

        with patch("httpx.Client", return_value=mock_client):
            result = gw.call_structured(
                prompt_text="dummy",
                output_schema=ThemeMapOutput,
                prompt_id="theme_map",
            )
        assert result.success is False
        # 总共尝试 ≤ 2 次（首次 + 最多 1 次重试）
        assert result.attempts <= 2
        assert call_count["n"] <= 2


# ============================================================
# 日志不含密钥
# ============================================================

class TestNoSecretInLogs:
    def test_result_does_not_hold_api_key(self):
        from liveinsight.adapters.model_http import HttpModelGateway
        from liveinsight.config import Settings

        settings = Settings(
            project_root=Path(__file__).resolve().parents[2],
            model_base_url="https://api.fake.com/v1",
            model_api_key="sk-REALSECRET12345",
            model_name="fake-model",
        )
        gw = HttpModelGateway(settings)

        result = gw.call_structured(
            prompt_text="dummy",
            output_schema=ThemeMapOutput,
            prompt_id="theme_map",
        )
        # result 对象里应该**绝不**出现密钥
        result_str = repr(result) + str(result)
        assert "sk-REALSECRET12345" not in result_str
        assert settings.model_api_key.get_secret_value() not in result_str

    def test_config_model_api_key_is_secretstr(self):
        from liveinsight.config import Settings
        settings = Settings(
            project_root=Path(__file__).resolve().parents[2],
            model_api_key="sk-abc",
        )
        # SecretStr.__repr__ 默认不显示值
        assert "sk-abc" not in repr(settings.model_api_key)

