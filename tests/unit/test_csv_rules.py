"""CSV 解析与校验单元测试（领域层 + csv_adapter，零 DB）。"""
import csv as csv_module
import io

import pytest

from liveinsight.adapters.csv_adapter import (
    MAX_FILE_BYTES,
    MAX_ROWS,
    CSVParseError,
    parse_csv_bytes,
)
from liveinsight.domain.csv_rules import (
    REQUIRED_COLUMNS,
    validate_csv_row,
)


def _csv_bytes(rows: list[list[str]], header: list[str] | None = None) -> bytes:
    """把二维数组拼成 RFC 4180 CSV bytes。默认 header 包含 nickname（避免 AUTHOR_MISSING）。"""
    if header is None:
        header = ["room_id", "content", "recv_at", "msg_id", "user_id", "nickname"]
    buf = io.StringIO()
    w = csv_module.writer(buf, lineterminator="\n")
    w.writerow(header)
    for r in rows:
        w.writerow(r)
    return buf.getvalue().encode("utf-8")


# ================================================================
# csv_adapter 测试
# ================================================================

class TestParseCSV_Basic:
    def test_最小合法CSV(self):
        data = _csv_bytes([
            ["room888", "你好", "1733300000", "msg001", "u001", "小明"],
        ])
        result = parse_csv_bytes(data)
        assert len(result.events) == 1
        assert result.events[0].channel_id == "room888"
        assert result.events[0].occurred_at == 1733300000.0
        assert result.events[0].message_id == "msg001"
        assert result.total_rows == 1
        assert len(result.rejections) == 0

    def test_BOM被自动剥离(self):
        # BOM 必须是三个原始字节，不能用字符串字面量（那是 Unicode 码点）
        bom = bytes([0xEF, 0xBB, 0xBF])
        body = "room_id,content,recv_at,nickname\nroomX,hello,1733300000,小明\n".encode("utf-8")
        data = bom + body
        result = parse_csv_bytes(data)
        assert len(result.events) == 1
        assert result.events[0].channel_id == "roomX"

    def test_带CRLF换行(self):
        data = "room_id,content,recv_at,nickname\r\nroomX,hello,1733300000,小明\r\n".encode("utf-8")
        result = parse_csv_bytes(data)
        assert len(result.events) == 1

    def test_字段内逗号用双引号(self):
        data = _csv_bytes([
            ["room1", 'hello, world', "1733300000", "", "", "n"],
        ])
        result = parse_csv_bytes(data)
        assert len(result.events) == 1
        assert result.events[0].content == "hello, world"

    def test_字段内换行被归一化为空白折叠(self):
        """csv.reader 能读出字段内的 \n，但 normalize_content 会把它折叠成空格——这是正确行为，
        防止换行注入做伪结构化数据。"""
        buf = io.StringIO()
        w = csv_module.writer(buf, lineterminator="\n")
        w.writerow(["room_id", "content", "recv_at", "nickname"])
        w.writerow(["r1", "line1\nline2", "1733300000", "小明"])
        data = buf.getvalue().encode("utf-8")
        result = parse_csv_bytes(data)
        assert len(result.events) == 1
        # \n 被归一化成空格（NFKC + 空白折叠）
        assert "line1" in result.events[0].content
        assert "line2" in result.events[0].content

    def test_完全空行跳过(self):
        buf = io.StringIO()
        w = csv_module.writer(buf, lineterminator="\n")
        w.writerow(["room_id", "content", "recv_at", "nickname"])
        w.writerow(["r1", "hello", "1733300000", "A"])
        w.writerow(["", "", "", ""])  # 空行
        w.writerow(["r2", "hello2", "1733300001", "B"])
        data = buf.getvalue().encode("utf-8")
        result = parse_csv_bytes(data)
        assert len(result.events) == 2
        assert result.total_rows == 3  # 空行也计入 total_rows

    def test_混合合法和非法行(self):
        buf = io.StringIO()
        w = csv_module.writer(buf, lineterminator="\n")
        w.writerow(["room_id", "content", "recv_at", "nickname"])
        w.writerow(["r1", "hello", "1733300000", "A"])
        w.writerow(["", "bad", "1733300000", "B"])          # room_id 空
        w.writerow(["r2", "", "1733300000", "C"])          # content 空
        w.writerow(["r3", "ok", "999999999999", "D"])      # time 超限
        w.writerow(["r4", "ok", "1733300001", "E"])
        data = buf.getvalue().encode("utf-8")
        result = parse_csv_bytes(data)
        assert len(result.events) == 2
        assert len(result.rejections) == 3
        lines = sorted([r.row_no for r in result.rejections])
        assert lines == [3, 4, 5]
        reason_codes = {r.reason_code for r in result.rejections}
        assert reason_codes == {"ROOM_ID_EMPTY", "CONTENT_EMPTY", "TIME_OUT_OF_RANGE"}


class TestParseCSV_整文件拒绝:
    def test_必需列缺失(self):
        data = b"room_id,msg_id\nr1,m1\n"
        with pytest.raises(CSVParseError) as e:
            parse_csv_bytes(data)
        assert e.value.error_code == "CSV_MISSING_COLUMNS"
        assert "content" in e.value.detail and "recv_at" in e.value.detail

    def test_非UTF8拒绝(self):
        data = "room_id,content,recv_at,nickname\nroom1,你好,1733300000,小明\n".encode("gbk")
        with pytest.raises(CSVParseError) as e:
            parse_csv_bytes(data)
        assert e.value.error_code == "CSV_BAD_ENCODING"

    def test_文件超限拒绝(self):
        data = b"x" * (MAX_FILE_BYTES + 1)
        with pytest.raises(CSVParseError) as e:
            parse_csv_bytes(data)
        assert e.value.error_code == "CSV_FILE_TOO_LARGE"


# ================================================================
# domain.validate_csv_row 单元
# ================================================================

class TestValidateCSVRow_Domain:
    def test_最小合法(self):
        row = {"room_id": "r1", "content": "hi", "recv_at": "1733300000", "nickname": "A"}
        ev, rej = validate_csv_row(row, line_no=2)
        assert ev is not None
        assert rej is None
        assert ev.channel_id == "r1"
        assert ev.author_name == "A"

    def test_msg_id缺失_哈希去重(self):
        row = {"room_id": "r1", "content": "hi", "recv_at": "1733300000", "nickname": "A"}
        ev, rej = validate_csv_row(row, line_no=2)
        assert ev is not None
        assert ev.message_id is None
        from liveinsight.domain.identity import dedup_key
        dk = dedup_key(ev.channel_id, ev.message_id, ev.author_id, ev.content, ev.occurred_at)
        assert dk.startswith("h:")

    def test_msg_id存在_m前缀去重(self):
        row = {"room_id": "r1", "content": "hi", "recv_at": "1733300000", "msg_id": "m1", "nickname": "A"}
        ev, _ = validate_csv_row(row, line_no=2)
        from liveinsight.domain.identity import dedup_key
        dk = dedup_key(ev.channel_id, ev.message_id, ev.author_id, ev.content, ev.occurred_at)
        assert dk.startswith("m:")

    def test_author只有user_id_nickname为空时回填(self):
        row = {"room_id": "r1", "content": "hi", "recv_at": "1733300000", "user_id": "u123"}
        ev, rej = validate_csv_row(row, line_no=2)
        assert ev is not None
        assert ev.author_id == "u123"
        assert ev.author_name.startswith("用户-")

    def test_author全空拒绝(self):
        row = {"room_id": "r1", "content": "hi", "recv_at": "1733300000"}
        ev, rej = validate_csv_row(row, line_no=2)
        assert ev is None
        assert rej is not None
        assert rej.reason_code == "AUTHOR_MISSING"

    def test_content空字符串拒绝(self):
        row = {"room_id": "r1", "content": "", "recv_at": "1733300000", "nickname": "A"}
        ev, rej = validate_csv_row(row, line_no=2)
        assert rej is not None
        assert rej.reason_code == "CONTENT_EMPTY"

    def test_content全空白拒绝(self):
        row = {"room_id": "r1", "content": "   \n  ", "recv_at": "1733300000", "nickname": "A"}
        ev, rej = validate_csv_row(row, line_no=2)
        assert rej is not None
        assert rej.reason_code == "CONTENT_EMPTY"

    def test_时间NaN拒绝(self):
        row = {"room_id": "r1", "content": "hi", "recv_at": "nan", "nickname": "A"}
        ev, rej = validate_csv_row(row, line_no=2)
        assert rej is not None
        assert rej.reason_code == "TIME_PARSE_ERROR"

    def test_时间负数拒绝(self):
        row = {"room_id": "r1", "content": "hi", "recv_at": "-1", "nickname": "A"}
        ev, rej = validate_csv_row(row, line_no=2)
        assert rej is not None
        assert rej.reason_code == "TIME_OUT_OF_RANGE"

    def test_时间非数字拒绝(self):
        row = {"room_id": "r1", "content": "hi", "recv_at": "hello", "nickname": "A"}
        ev, rej = validate_csv_row(row, line_no=2)
        assert rej is not None
        assert rej.reason_code == "TIME_PARSE_ERROR"

    def test_rejected_row字段(self):
        row = {"room_id": "", "content": "hi", "recv_at": "1733300000", "nickname": "A"}
        _, rej = validate_csv_row(row, line_no=7)
        assert rej is not None
        assert rej.row_no == 7
        assert rej.reason_code == "ROOM_ID_EMPTY"
        assert rej.field == "room_id"
        assert rej.raw_excerpt_masked  # 有脱敏片段
