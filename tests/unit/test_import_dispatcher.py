"""分派器 dispatch_parse 单元测试（DEV-IMP-R1）。

覆盖三级路由：扩展名优先 → content-type 兜底 → 启发式检测。
所有文件 bytes 在内存中构造，不依赖外部文件。
"""
from __future__ import annotations

import csv
import io
import json

import openpyxl
import pytest

from liveinsight.adapters.csv_adapter import ParseResult
from liveinsight.adapters.import_dispatcher import (
    SUPPORTED_EXTENSIONS,
    UnsupportedFormatError,
    dispatch_parse,
)


# ============================================================
# bytes 构造工具（与各适配器测试同构）
# ============================================================

def _make_csv_bytes() -> bytes:
    """最小合法 CSV：表头 + 2 行有效数据。"""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["room_id", "content", "recv_at", "msg_id", "user_id", "nickname"])
    w.writerow(["room_1", "hello", "1700000000", "m1", "u1", "n1"])
    w.writerow(["room_1", "world", "1700000001", "m2", "u2", "n2"])
    return buf.getvalue().encode("utf-8")


def _make_xlsx_bytes() -> bytes:
    """最小合法 XLSX：表头 + 2 行有效数据。"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["room_id", "content", "recv_at", "msg_id", "user_id", "nickname"])
    ws.append(["room_1", "hello", 1_700_000_000, "m1", "u1", "n1"])
    ws.append(["room_1", "world", 1_700_000_001, "m2", "u2", "n2"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _make_json_bytes() -> bytes:
    """最小合法 JSON 数组：2 条对象。"""
    return json.dumps([
        {"room_id": "room_1", "content": "hello", "recv_at": 1_700_000_000,
         "msg_id": "m1", "user_id": "u1", "nickname": "n1"},
        {"room_id": "room_1", "content": "world", "recv_at": 1_700_000_001,
         "msg_id": "m2", "user_id": "u2", "nickname": "n2"},
    ]).encode("utf-8")


def _minimal_csv_header_only() -> bytes:
    """只有表头、没有数据行的 CSV。"""
    return b"room_id,content,recv_at,msg_id,user_id,nickname\n"


# ============================================================
# 扩展名优先路由（R1-01 / R1-02 / R1-03）
# ============================================================

class TestDispatchByExtension:
    def test_csv_extension(self):
        """R1-01：.csv → CSV 解析器，events[0].source == 'csv'。"""
        result = dispatch_parse(_make_csv_bytes(), file_name="comments.csv")
        assert isinstance(result, ParseResult)
        assert len(result.events) == 2
        assert result.events[0].source == "csv"
        assert result.events[0].source_type == "csv_upload"

    def test_xlsx_extension(self):
        """R1-02：.xlsx → XLSX 解析器。"""
        result = dispatch_parse(_make_xlsx_bytes(), file_name="comments.xlsx")
        assert isinstance(result, ParseResult)
        assert len(result.events) == 2
        assert result.events[0].source == "xlsx"
        assert result.events[0].source_type == "xlsx_upload"

    def test_json_extension(self):
        """R1-03：.json → JSON 解析器。"""
        result = dispatch_parse(_make_json_bytes(), file_name="comments.json")
        assert isinstance(result, ParseResult)
        assert len(result.events) == 2
        assert result.events[0].source == "json"
        assert result.events[0].source_type == "json_upload"

    def test_extension_case_insensitive(self):
        """文件扩展名大小写不敏感（.CSV / .XLSX / .JSON 都应识别）。"""
        result = dispatch_parse(_make_csv_bytes(), file_name="COMMENTS.CSV")
        assert result.events[0].source == "csv"

    def test_extension_overrides_content_type(self):
        """扩展名优先于 content-type：.json 文件即使 content-type 是 text/csv 也应走 JSON 解析。"""
        result = dispatch_parse(
            _make_json_bytes(),
            file_name="data.json",
            content_type="text/csv",
        )
        assert result.events[0].source == "json"


# ============================================================
# content-type 兜底路由（R1-04）
# ============================================================

class TestDispatchByContentType:
    def test_xlsx_content_type(self):
        """R1-04：无扩展名但 content-type 含 spreadsheetml → XLSX。"""
        result = dispatch_parse(
            _make_xlsx_bytes(),
            file_name="upload",
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        assert result.events[0].source == "xlsx"

    def test_xlsx_content_type_short(self):
        """content-type 含 'xlsx' 关键字也应识别。"""
        result = dispatch_parse(
            _make_xlsx_bytes(),
            file_name="upload",
            content_type="application/xlsx",
        )
        assert result.events[0].source == "xlsx"

    def test_json_content_type(self):
        """content-type 含 json → JSON。"""
        result = dispatch_parse(
            _make_json_bytes(),
            file_name="upload",
            content_type="application/json",
        )
        assert result.events[0].source == "json"

    def test_csv_content_type(self):
        """content-type 含 csv 或 text/plain → CSV。"""
        result = dispatch_parse(
            _make_csv_bytes(),
            file_name="upload",
            content_type="text/plain",
        )
        assert result.events[0].source == "csv"


# ============================================================
# 启发式检测（R1-05 / R1-06）
# ============================================================

class TestDispatchHeuristic:
    def test_json_array_prefix(self):
        """R1-06：字节以 '[' 开头且是合法 JSON → 走 JSON 解析。"""
        result = dispatch_parse(_make_json_bytes())
        assert result.events[0].source == "json"

    def test_csv_comma_detection(self):
        """R1-05：字节含逗号但不触发 JSON → 走 CSV 解析。"""
        result = dispatch_parse(_make_csv_bytes())
        assert result.events[0].source == "csv"

    def test_json_object_prefix_but_not_array(self):
        """字节以 '{' 开头（JSON 对象）但不是数组 → JSON 解析器抛 JSON_NOT_ARRAY。"""
        with pytest.raises(Exception) as exc:
            dispatch_parse(b'{"room_id": "x", "content": "hi"}')
        # 可以是 JSONParseError（JSON_NOT_ARRAY）或 UnsupportedFormatError
        # 关键是：不应静默通过
        assert exc.value is not None


# ============================================================
# 不支持格式（R1-07）
# ============================================================

class TestDispatchUnsupportedFormat:
    def test_binary_garbage(self):
        """R1-07：纯二进制、无扩展名、无 content-type → UnsupportedFormatError。"""
        with pytest.raises(UnsupportedFormatError) as exc:
            dispatch_parse(b"\x00\x01\x02\xff\xfe")
        assert ".csv" in str(exc.value)
        assert ".xlsx" in str(exc.value)
        assert ".json" in str(exc.value)

    def test_unknown_extension(self):
        """扩展名未知且不触发启发式检测 → UnsupportedFormatError。"""
        with pytest.raises(UnsupportedFormatError):
            dispatch_parse(b"hello world", file_name="data.bin")


# ============================================================
# force_source_type 覆盖（R1-08）
# ============================================================

class TestDispatchForceSourceType:
    def test_force_overrides_source(self):
        """R1-08：force_source_type 传入 → source 被覆盖为 'custom'，source_type 覆盖。"""
        result = dispatch_parse(
            _make_xlsx_bytes(),
            file_name="comments.xlsx",
            force_source_type="mock_replay",
        )
        assert result.events[0].source == "custom"
        assert result.events[0].source_type == "mock_replay"
        # 但仍然走 xlsx 解析器（数据正确）
        assert len(result.events) == 2

    def test_force_without_extension(self):
        """无扩展名 + force_source_type → 仍能正确路由并覆盖 source/source_type。"""
        result = dispatch_parse(
            _make_csv_bytes(),
            force_source_type="douyin_api",
        )
        assert result.events[0].source == "custom"
        assert result.events[0].source_type == "douyin_api"


# ============================================================
# 分派器与适配器的错误边界
# ============================================================

class TestDispatchErrorBoundary:
    def test_csv_missing_columns_passthrough(self):
        """扩展名路由到 CSV，但 CSV 解析器内部因缺必需列抛错 → 错误透传。"""
        with pytest.raises(Exception) as exc:
            dispatch_parse(b"room_id,msg_id\nr1,m1\n", file_name="bad.csv")
        # CSVParseError 应该被抛出（error_code 含 CSV_MISSING_COLUMNS）
        assert "CSV_MISSING_COLUMNS" in str(exc.value) or getattr(exc.value, "error_code", "") == "CSV_MISSING_COLUMNS"

    def test_xlsx_not_xlsx_bytes_under_xlsx_extension(self):
        """扩展名 .xlsx 但实际是文本 → XLSX 解析器抛 XLSX_PARSE_FAILED。"""
        with pytest.raises(Exception) as exc:
            dispatch_parse(b"this is not xlsx", file_name="data.xlsx")
        assert "XLSX_PARSE_FAILED" in str(exc.value) or getattr(exc.value, "error_code", "") == "XLSX_PARSE_FAILED"


# ============================================================
# 常量暴露验证
# ============================================================

class TestDispatcherConstants:
    def test_supported_extensions_three_formats(self):
        assert SUPPORTED_EXTENSIONS == {".csv", ".xlsx", ".json"}
