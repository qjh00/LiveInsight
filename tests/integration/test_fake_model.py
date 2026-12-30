"""DEV-10 假模型集成测试。

验证：
  1. 假模型正常返回 + 按 chunk_no 路由 fixture
  2. fixture 缺字段 → CONTRACT_ERROR
  3. fixture 多字段忽略（Pydantic 默认 extra="ignore"）
  4. fixture 非法枚举 → CONTRACT_ERROR
  5. fixture 超数量（10 个主题）→ 契约层不拦截（数量校验留业务层）
  6. fake=True 标记 + model_id="fake"
  7. fixture 文件不存在 → 明确错误
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import BaseModel, ValidationError

from liveinsight.adapters.model_fake import FakeModelGateway
from liveinsight.domain.model_contract import (
    ModelErrorKind,
    ThemeMapOutput,
    ThemeMergeOutput,
    QAMapOutput,
    QAMergeOutput,
)


PROJECT_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = PROJECT_ROOT / "tests" / "fixtures" / "fake_responses.json"


# ============================================================
# Fixture 文件存在性
# ============================================================

class TestFakeFixturesExist:
    def test_fixtures_file_exists(self):
        assert FIXTURES.exists(), f"假模型 fixture 文件必须存在: {FIXTURES}"

    def test_fixtures_valid_json(self):
        data = json.loads(FIXTURES.read_text(encoding="utf-8"))
        assert "theme_map" in data
        assert "theme_merge" in data
        assert "qa_map" in data
        assert "qa_reduce" in data


# ============================================================
# FakeModelGateway 正常路径
# ============================================================

class TestFakeModelHappyPath:
    def test_theme_map_chunk_1(self):
        gw = FakeModelGateway()
        result = gw.call_structured(
            prompt_text="",
            output_schema=ThemeMapOutput,
            prompt_id="theme_map",
            chunk_no=1,
            chunk_count=5,
        )
        assert result.success is True
        assert result.fake is True
        assert result.model_id == "fake"
        assert result.attempts == 1
        assert result.duration_ms >= 0
        assert isinstance(result.parsed, ThemeMapOutput)
        assert len(result.parsed.themes) >= 1
        # 每个主题至少有 theme_id / label / summary / evidence_keys
        for t in result.parsed.themes:
            assert t.theme_id.startswith("t")
            assert t.label
            assert t.summary
            assert isinstance(t.evidence_keys, list)
            assert len(t.evidence_keys) >= 1

    def test_theme_map_chunk_5(self):
        gw = FakeModelGateway()
        result = gw.call_structured(
            prompt_text="",
            output_schema=ThemeMapOutput,
            prompt_id="theme_map",
            chunk_no=5,
            chunk_count=5,
        )
        assert result.success is True
        assert isinstance(result.parsed, ThemeMapOutput)

    def test_theme_merge(self):
        gw = FakeModelGateway()
        result = gw.call_structured(
            prompt_text="",
            output_schema=ThemeMergeOutput,
            prompt_id="theme_merge",
        )
        assert result.success is True
        assert isinstance(result.parsed, ThemeMergeOutput)
        # theme_merge 应该有 5-8 个主题（MVP 硬约束）
        assert 5 <= len(result.parsed.themes) <= 8

    def test_qa_map_chunk_3(self):
        gw = FakeModelGateway()
        result = gw.call_structured(
            prompt_text="",
            output_schema=QAMapOutput,
            prompt_id="qa_map",
            chunk_no=3,
            chunk_count=5,
        )
        assert result.success is True
        assert isinstance(result.parsed, QAMapOutput)

    def test_qa_reduce(self):
        gw = FakeModelGateway()
        result = gw.call_structured(
            prompt_text="",
            output_schema=QAMergeOutput,
            prompt_id="qa_reduce",
        )
        assert result.success is True
        assert isinstance(result.parsed, QAMergeOutput)


# ============================================================
# 按 chunk_no 正确路由（块 1 ≠ 块 5）
# ============================================================

class TestChunkRouting:
    def test_chunk_1_differs_from_chunk_5(self):
        gw = FakeModelGateway()
        r1 = gw.call_structured("", ThemeMapOutput, prompt_id="theme_map", chunk_no=1)
        r5 = gw.call_structured("", ThemeMapOutput, prompt_id="theme_map", chunk_no=5)
        # fixture 内容不同 → 主题数量或 label 应该不同
        labels_1 = {t.label for t in r1.parsed.themes}
        labels_5 = {t.label for t in r5.parsed.themes}
        assert labels_1 != labels_5 or len(r1.parsed.themes) != len(r5.parsed.themes)


# ============================================================
# 异常 fixture：缺字段 → CONTRACT_ERROR
# ============================================================

class TestFakeModelMissingFields:
    def test_missing_theme_id(self, tmp_path):
        # 构造一个缺 theme_id 的坏 fixture
        bad_fixture = tmp_path / "bad_fixture.json"
        bad_fixture.write_text(json.dumps({
            "bad_theme": {
                "1": {
                    "chunk_id": "b1",
                    "themes": [
                        {
                            "label": "尺码",  # 缺 theme_id / summary / evidence_keys
                        }
                    ]
                }
            }
        }))
        gw = FakeModelGateway(fixtures_path=bad_fixture)
        result = gw.call_structured(
            prompt_text="",
            output_schema=ThemeMapOutput,
            prompt_id="bad_theme",
            chunk_no=1,
        )
        assert result.success is False
        assert result.error_kind == ModelErrorKind.CONTRACT_ERROR


# ============================================================
# 异常 fixture：非法枚举 → CONTRACT_ERROR
# ============================================================

class TestFakeModelIllegalEnum:
    def test_illegal_salience_enum(self, tmp_path):
        bad_fixture = tmp_path / "bad_fixture.json"
        bad_fixture.write_text(json.dumps({
            "bad_enum": {
                "1": {
                    "chunk_id": "b1",
                    "themes": [
                        {
                            "theme_id": "t1",
                            "label": "尺码",
                            "summary": "用户问尺码",
                            "evidence_keys": ["c000001"],
                            "salience": "CRITICAL",  # 非法枚举值
                        }
                    ]
                }
            }
        }))
        gw = FakeModelGateway(fixtures_path=bad_fixture)
        result = gw.call_structured(
            prompt_text="",
            output_schema=ThemeMapOutput,
            prompt_id="bad_enum",
            chunk_no=1,
        )
        assert result.success is False
        assert result.error_kind == ModelErrorKind.CONTRACT_ERROR


# ============================================================
# 异常 fixture：合法 JSON 但 schema 不匹配 → CONTRACT_ERROR
# ============================================================

class TestFakeModelSchemaMismatch:
    def test_theme_merge_schema_mismatch(self, tmp_path):
        bad_fixture = tmp_path / "bad_fixture.json"
        bad_fixture.write_text(json.dumps({
            "theme_merge": {
                "1": {
                    # ThemeMergeOutput 只有 themes 字段
                    "other_field": "unexpected"
                }
            }
        }))
        gw = FakeModelGateway(fixtures_path=bad_fixture)
        result = gw.call_structured(
            prompt_text="",
            output_schema=ThemeMergeOutput,
            prompt_id="theme_merge",
            chunk_no=1,
        )
        assert result.success is False
        assert result.error_kind == ModelErrorKind.CONTRACT_ERROR


# ============================================================
# 多字段 → 忽略（Pydantic extra="ignore"）
# ============================================================

class TestFakeModelExtraFieldsIgnored:
    def test_extra_fields_ignored(self, tmp_path):
        fixture = tmp_path / "good_with_extra.json"
        fixture.write_text(json.dumps({
            "extra_ok": {
                "1": {
                    "chunk_id": "b1",
                    "unknown_top_level": "ignored",
                    "themes": [
                        {
                            "theme_id": "t1",
                            "label": "尺码",
                            "summary": "用户问尺码",
                            "evidence_keys": ["c000001"],
                            "extra_field": "also ignored",
                        }
                    ]
                }
            }
        }))
        gw = FakeModelGateway(fixtures_path=fixture)
        result = gw.call_structured(
            prompt_text="",
            output_schema=ThemeMapOutput,
            prompt_id="extra_ok",
            chunk_no=1,
        )
        # 多字段被 Pydantic extra="ignore" 忽略 → 成功
        assert result.success is True
        assert isinstance(result.parsed, ThemeMapOutput)


# ============================================================
# Fixture 文件不存在 / 无效 JSON
# ============================================================

class TestFakeModelFixtureMissing:
    def test_fixtures_file_missing_returns_error(self, tmp_path):
        gw = FakeModelGateway(fixtures_path=tmp_path / "does_not_exist.json")
        result = gw.call_structured(
            prompt_text="",
            output_schema=ThemeMapOutput,
            prompt_id="theme_map",
            chunk_no=1,
        )
        assert result.success is False
        assert result.error_kind == ModelErrorKind.UNKNOWN or result.error_kind is not None

    def test_fixtures_invalid_json(self, tmp_path):
        bad = tmp_path / "bad.json"
        bad.write_text("not valid json")
        gw = FakeModelGateway(fixtures_path=bad)
        result = gw.call_structured(
            prompt_text="",
            output_schema=ThemeMapOutput,
            prompt_id="theme_map",
            chunk_no=1,
        )
        assert result.success is False
        assert result.error_kind is not None


# ============================================================
# theme_merge 应返回 5-8 个主题（覆盖数量约束）
# ============================================================

class TestThemeMergeCount:
    def test_theme_merge_count_between_5_and_8(self):
        gw = FakeModelGateway()
        result = gw.call_structured(
            prompt_text="",
            output_schema=ThemeMergeOutput,
            prompt_id="theme_merge",
        )
        # fixture 设计时就写 5-8 个
        assert result.success is True
        assert 5 <= len(result.parsed.themes) <= 8

