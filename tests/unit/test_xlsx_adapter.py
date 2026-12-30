"""T1: Excel 解析器单元测试（用 openpyxl 在内存生成 .xlsx bytes，不依赖外部文件）。

覆盖：文件超限、必需列缺失、行级拒绝、空文件、正常解析、行号对齐、编码错误。
"""
from __future__ import annotations

import io

import openpyxl
import pytest

from liveinsight.adapters.csv_adapter import (
    CSVParseError,
    MAX_FILE_BYTES,
    MAX_ROWS,
    ParseResult,
)
from liveinsight.domain.csv_rules import REQUIRED_COLUMNS


# ============================================================
# fixture: 生成 xlsx bytes
# ============================================================

def _make_xlsx_bytes(headers: list[str], rows: list[list]) -> bytes:
    """在内存生成简单 xlsx 表格 → 返回 bytes。"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(headers)
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _default_headers() -> list[str]:
    return ["room_id", "content", "recv_at", "nickname", "user_id", "msg_id"]


def _valid_rows(n: int = 3, base_ts: float = 1_700_000_000.0) -> list[list]:
    return [
        [f"room_{i}", f"评论内容{i}", base_ts + i * 10, f"用户{i}", f"uid_{i:03d}", f"msg_{i}"]
        for i in range(n)
    ]


# ============================================================
# 导入解析器（模块在下方实现）
# ============================================================

from liveinsight.adapters.xlsx_adapter import (  # noqa: E402
    XLSXParseError,
    parse_xlsx_bytes,
)


# ============================================================
# 基础解析
# ============================================================

class TestXLSXParseBasic:
    def test_success(self):
        data = _make_xlsx_bytes(_default_headers(), _valid_rows(3))
        result = parse_xlsx_bytes(data)
        assert isinstance(result, ParseResult)
        assert result.total_rows == 3
        assert len(result.events) == 3
        assert len(result.rejections) == 0
        # CommentEvent 关键字段
        ev = result.events[0]
        assert ev.source == "xlsx"
        assert ev.channel_id.startswith("room_")
        assert ev.content == "评论内容0"
        assert ev.occurred_at == 1_700_000_000.0

    def test_default_source_type(self):
        data = _make_xlsx_bytes(_default_headers(), _valid_rows(1))
        result = parse_xlsx_bytes(data)
        assert result.events[0].source_type == "xlsx_upload"

    def test_custom_source_type(self):
        data = _make_xlsx_bytes(_default_headers(), _valid_rows(1))
        result = parse_xlsx_bytes(data, source_type="mock_replay")
        assert result.events[0].source_type == "mock_replay"

    def test_empty_sheet(self):
        data = _make_xlsx_bytes(_default_headers(), [])
        result = parse_xlsx_bytes(data)
        assert result.total_rows == 0
        assert result.events == []
        assert result.rejections == []

    def test_blank_rows_skipped(self):
        """全空行应被跳过（不计入 total_rows）。"""
        data = _make_xlsx_bytes(
            _default_headers(),
            _valid_rows(2) + [[None, None, None, None, None, None]] + _valid_rows(1, base_ts=1_700_000_100.0),
        )
        result = parse_xlsx_bytes(data)
        assert result.total_rows == 3
        assert len(result.events) == 3


# ============================================================
# 必需列校验（整文件级拒绝）
# ============================================================

class TestXLSXHeaders:
    def test_missing_required_column(self):
        headers = ["room_id", "content"]  # 缺 recv_at
        data = _make_xlsx_bytes(headers, [["room1", "hi"]])
        with pytest.raises(XLSXParseError) as exc:
            parse_xlsx_bytes(data)
        assert exc.value.error_code == "XLSX_MISSING_COLUMNS"
        # 必需列 recv_at 应该在错误详情里
        assert "recv_at" in exc.value.detail

    def test_all_required_present_no_optional(self):
        headers = list(REQUIRED_COLUMNS)  # {"room_id", "content", "recv_at"}
        # 但这样会缺 nickname/user_id → 行级拒绝（不是整文件拒绝）
        # 所以单独测行级拒绝


# ============================================================
# 行级拒绝
# ============================================================

class TestXLSXRowValidation:
    def test_room_id_empty_rejected(self):
        headers = _default_headers()
        rows = [["", "hi", 1_700_000_000, "nick", None, None]]
        data = _make_xlsx_bytes(headers, rows)
        result = parse_xlsx_bytes(data)
        assert len(result.rejections) == 1
        assert result.rejections[0].reason_code == "ROOM_ID_EMPTY"

    def test_recv_at_non_numeric_rejected(self):
        headers = _default_headers()
        rows = [["room1", "hi", "abc", "nick", None, None]]
        data = _make_xlsx_bytes(headers, rows)
        result = parse_xlsx_bytes(data)
        assert len(result.rejections) == 1
        assert result.rejections[0].reason_code == "TIME_PARSE_ERROR"

    def test_recv_at_out_of_range_rejected(self):
        headers = _default_headers()
        rows = [["room1", "hi", 9_999_999_999, "nick", None, None]]
        data = _make_xlsx_bytes(headers, rows)
        result = parse_xlsx_bytes(data)
        assert len(result.rejections) == 1
        assert result.rejections[0].reason_code == "TIME_OUT_OF_RANGE"

    def test_all_rows_rejected_but_file_ok(self):
        """所有行都被拒绝 → 文件不失败，只是 events 为空。"""
        headers = _default_headers()
        rows = [
            ["", "hi", 1_700_000_000, "nick", None, None],  # room_id 空
            ["room2", "", 1_700_000_000, "nick", None, None],  # content 空
        ]
        data = _make_xlsx_bytes(headers, rows)
        result = parse_xlsx_bytes(data)
        assert len(result.events) == 0
        assert len(result.rejections) == 2

    def test_mixed_valid_and_rejected(self):
        headers = _default_headers()
        rows = [
            ["room_v", "ok", 1_700_000_000, "nick", None, "msg1"],  # 合法
            ["room_r", "", 1_700_000_000, "nick", None, "msg2"],    # 拒绝
        ]
        data = _make_xlsx_bytes(headers, rows)
        result = parse_xlsx_bytes(data)
        assert len(result.events) == 1
        assert len(result.rejections) == 1

    def test_line_no_alignment(self):
        """Excel row 1 = 表头，数据从 row 2 开始 → RejectedRow.row_no 应与 CSV 一致。"""
        headers = _default_headers()
        rows = [
            ["room_v", "ok", 1_700_000_000, "nick", None, None],
            ["", "bad", 1_700_000_000, "nick", None, None],   # Excel row 3 → line_no=3
        ]
        data = _make_xlsx_bytes(headers, rows)
        result = parse_xlsx_bytes(data)
        assert result.rejections[0].row_no == 3  # 1-based，含表头


# ============================================================
# 文件级约束
# ============================================================

class TestXLSXFileConstraints:
    def test_file_too_large(self):
        """构造一个字节超过 MAX_FILE_BYTES 的 xlsx 假包（直接伪造 bytes）。"""
        big_bytes = b"x" * (MAX_FILE_BYTES + 1024)
        with pytest.raises(XLSXParseError) as exc:
            parse_xlsx_bytes(big_bytes)
        assert exc.value.error_code == "XLSX_FILE_TOO_LARGE"

    def test_too_many_rows(self):
        # 生成 MAX_ROWS+1 行的 xlsx
        rows = _valid_rows(MAX_ROWS + 10, base_ts=1_700_000_000.0)
        data = _make_xlsx_bytes(_default_headers(), rows)
        with pytest.raises(XLSXParseError) as exc:
            parse_xlsx_bytes(data)
        assert exc.value.error_code == "XLSX_TOO_MANY_ROWS"

    def test_bad_xlsx(self):
        """传入非 xlsx 格式 bytes（纯文本）。"""
        with pytest.raises(XLSXParseError) as exc:
            parse_xlsx_bytes(b"this is not an xlsx file at all")
        assert exc.value.error_code == "XLSX_PARSE_FAILED"


# ============================================================
# Excel 特有边界
# ============================================================

class TestXLSXSpecificEdgeCases:
    def test_none_values_in_cells(self):
        """openpyxl 空单元格返回 None → 转空字符串。

        注意：nickname 和 user_id 都为空会被 AUTHOR_MISSING 拒绝（预期行为）。
        这里给 user_id 填值，确保 nickname=None 时仍能通过校验。
        """
        headers = _default_headers()
        rows = [["room1", "content", 1_700_000_000, None, "uid1", None]]
        data = _make_xlsx_bytes(headers, rows)
        result = parse_xlsx_bytes(data)
        assert len(result.events) == 1
        ev = result.events[0]
        assert ev.author_id == "uid1"  # user_id 正确
        assert ev.author_name.startswith("用户-")  # nickname 为空时生成占位

    def test_numeric_recv_at(self):
        """Excel 里 recv_at 是数字，直接转 float 不应有问题。"""
        headers = _default_headers()
        rows = [["room1", "hi", 1_700_000_000.0, "nick", None, None]]
        data = _make_xlsx_bytes(headers, rows)
        result = parse_xlsx_bytes(data)
        assert result.events[0].occurred_at == 1_700_000_000.0

    def test_worksheet_not_first(self):
        """MVP 策略：只读第一个工作表。

        如果第二个才有数据、第一个是空的 → 会报 XLSX_EMPTY_FILE。
        这是有意的简化——MVP 不做多工作表支持。
        """
        wb = openpyxl.Workbook()
        ws_empty = wb.active
        ws_empty.title = "Sheet1"  # 默认第一个工作表，保持空
        ws_data = wb.create_sheet("Data")
        ws_data.append(_default_headers())
        ws_data.append(["room1", "hi", 1_700_000_000, "nick", "uid1", None])
        buf = io.BytesIO()
        wb.save(buf)

        with pytest.raises(XLSXParseError) as exc:
            parse_xlsx_bytes(buf.getvalue())
        assert exc.value.error_code == "XLSX_EMPTY_FILE"
