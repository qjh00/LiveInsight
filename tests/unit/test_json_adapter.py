"""T2: JSON 导入适配器单元测试（数组格式 + 必需字段校验 + CSV 规则复用）。"""
from __future__ import annotations

import json

import pytest

from liveinsight.adapters.csv_adapter import (
    MAX_FILE_BYTES,
    MAX_ROWS,
    ParseResult,
)
from liveinsight.adapters.json_adapter import (
    JSONParseError,
    parse_json_bytes,
)
from liveinsight.domain.csv_rules import REQUIRED_COLUMNS


def _default_record(i: int, base_ts: float = 1_700_000_000.0) -> dict:
    return {
        "room_id": f"room_{i}",
        "content": f"评论内容{i}",
        "recv_at": base_ts + i * 10,
        "nickname": f"用户{i}",
        "user_id": f"uid_{i:03d}",
        "msg_id": f"msg_{i}",
    }


def _valid_json(n: int = 3) -> bytes:
    records = [_default_record(i) for i in range(n)]
    return json.dumps(records).encode("utf-8")


# ============================================================
# 基础解析
# ============================================================

class TestJSONParseBasic:
    def test_success(self):
        result = parse_json_bytes(_valid_json(3))
        assert isinstance(result, ParseResult)
        assert result.total_rows == 3
        assert len(result.events) == 3
        assert len(result.rejections) == 0

    def test_default_source_type(self):
        result = parse_json_bytes(_valid_json(1))
        assert result.events[0].source == "json"
        assert result.events[0].source_type == "json_upload"

    def test_custom_source_type(self):
        result = parse_json_bytes(_valid_json(1), source_type="mock")
        assert result.events[0].source_type == "mock"

    def test_empty_array(self):
        result = parse_json_bytes(b"[]")
        assert result.total_rows == 0
        assert result.events == []
        assert result.rejections == []

    def test_empty_json_object_not_array(self):
        """JSON 必须是数组，单个对象 → 拒绝。"""
        with pytest.raises(JSONParseError) as exc:
            parse_json_bytes(b'{"room_id": "x"}')
        assert exc.value.error_code == "JSON_NOT_ARRAY"


# ============================================================
# JSON 语法错误
# ============================================================

class TestJSONSyntaxErrors:
    def test_invalid_json(self):
        with pytest.raises(JSONParseError) as exc:
            parse_json_bytes(b"{not valid json")
        assert exc.value.error_code == "JSON_SYNTAX_ERROR"

    def test_trailing_comma(self):
        """尾部逗号 JSON 不合法（Python 标准库 json 拒绝）。"""
        with pytest.raises(JSONParseError) as exc:
            parse_json_bytes(b'[{"room_id":"x"},]')
        assert exc.value.error_code == "JSON_SYNTAX_ERROR"

    def test_bytes_not_utf8(self):
        with pytest.raises(JSONParseError):
            parse_json_bytes(b'\xff\xfe\x00\x00')  # UTF-16 LE BOM


# ============================================================
# 行级校验（与 CSV 一致）
# ============================================================

class TestJSONRowValidation:
    def test_missing_room_id_rejected(self):
        data = json.dumps([{
            "content": "hi", "recv_at": 1_700_000_000,
            "nickname": "u", "msg_id": "m",
        }]).encode()
        result = parse_json_bytes(data)
        assert len(result.rejections) == 1
        assert result.rejections[0].reason_code == "ROOM_ID_EMPTY"

    def test_missing_recv_at_rejected(self):
        data = json.dumps([{
            "room_id": "r", "content": "hi",
            "nickname": "u", "msg_id": "m",
        }]).encode()
        result = parse_json_bytes(data)
        assert len(result.rejections) == 1
        # recv_at 缺失 → 空字符串 → TIME_PARSE_ERROR（复用 CSV 校验语义）
        assert result.rejections[0].reason_code in ("TIME_MISSING", "TIME_PARSE_ERROR")

    def test_recv_at_string_accepted(self):
        """JSON 里 recv_at 可以是数字或字符串（校验函数都能处理）。"""
        data = json.dumps([_default_record(0)]).encode()
        result = parse_json_bytes(data)
        assert len(result.events) == 1

    def test_all_rows_rejected(self):
        data = json.dumps([
            {"content": "hi", "recv_at": 1_700_000_000},  # 缺 room_id
            {"room_id": "r", "content": "hi"},            # 缺 recv_at
        ]).encode()
        result = parse_json_bytes(data)
        assert len(result.events) == 0
        assert len(result.rejections) == 2

    def test_line_no_alignment(self):
        """JSON 从 0-based index 转成 1-based line_no（与 CSV 一致，从 1 起）。"""
        data = json.dumps([
            {"content": "hi", "recv_at": 1_700_000_000},  # index 0 → line_no 1，拒绝
            _default_record(0),                           # index 1 → line_no 2，通过
        ]).encode()
        result = parse_json_bytes(data)
        assert result.rejections[0].row_no == 1
        assert len(result.events) == 1


# ============================================================
# 文件级约束
# ============================================================

class TestJSONFileConstraints:
    def test_file_too_large(self):
        with pytest.raises(JSONParseError) as exc:
            parse_json_bytes(b"x" * (MAX_FILE_BYTES + 1024))
        assert exc.value.error_code == "JSON_FILE_TOO_LARGE"

    def test_too_many_rows(self):
        rows = [_default_record(i) for i in range(MAX_ROWS + 10)]
        data = json.dumps(rows).encode()
        with pytest.raises(JSONParseError) as exc:
            parse_json_bytes(data)
        assert exc.value.error_code == "JSON_TOO_MANY_ROWS"

    def test_record_not_dict(self):
        data = json.dumps(["not_a_dict", "another_string"]).encode()
        result = parse_json_bytes(data)
        # 每个非 dict 都应该被拒绝（整文件不中断，逐行校验）
        assert len(result.rejections) == 2

    def test_non_object_rejections_use_domain_type(self):
        """BUG-QA-004：拒绝项必须与 CSV 一样是 RejectedRow，供仓储读取属性。"""
        from liveinsight.domain.csv_rules import RejectedRow

        data = json.dumps([_default_record(0), "not_a_dict", 42]).encode()
        result = parse_json_bytes(data)

        assert len(result.events) == 1
        assert len(result.rejections) == 2
        assert all(isinstance(item, RejectedRow) for item in result.rejections)
        assert [(item.row_no, item.reason_code) for item in result.rejections] == [
            (2, "JSON_ITEM_NOT_OBJECT"),
            (3, "JSON_ITEM_NOT_OBJECT"),
        ]
