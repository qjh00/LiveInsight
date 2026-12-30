"""CSV 适配器：字节流 → CommentEvent 列表 + 拒绝明细。

逐行流式处理（不整文件解码），处理 BOM / UTF-8 / \r\n / 标准双引号 / 字段内换行。
严格匹配列名——必需列缺失整文件拒绝；非 UTF-8 整文件拒绝。
非法行不中断，记录 RejectedRow 返回上层决定。
"""
from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field

from liveinsight.domain.csv_rules import (
    OPTIONAL_COLUMNS,
    REQUIRED_COLUMNS,
    RejectedRow,
    validate_csv_row,
)
from liveinsight.domain.models import CommentEvent

# 文件大小 / 行数硬上限（架构 TB-04）
MAX_FILE_BYTES = 10 * 1024 * 1024   # 10 MB
MAX_ROWS = 50_000


@dataclass
class ParseResult:
    """CSV 解析结果。"""
    events: list[CommentEvent] = field(default_factory=list)
    rejections: list[RejectedRow] = field(default_factory=list)
    total_rows: int = 0


class CSVParseError(Exception):
    """整文件级别错误：编码、表头缺失、文件超限等。error_code 稳定字符串。"""

    def __init__(self, error_code: str, detail: str):
        super().__init__(detail)
        self.error_code = error_code
        self.detail = detail


def parse_csv_bytes(
    data: bytes,
    *,
    source: str = "csv",
    source_type: str = "csv_upload",
) -> ParseResult:
    """解析 CSV 字节流。

    - 文件超限 → raise CSVParseError（整文件拒绝）
    - 编码错 → raise CSVParseError
    - 表头缺失 → raise CSVParseError
    - 逐行校验 → 合法加 events，非法加 rejections（不中断）
    """
    # 1. 文件大小硬上限
    if len(data) > MAX_FILE_BYTES:
        raise CSVParseError(
            "CSV_FILE_TOO_LARGE",
            f"文件 {len(data) / 1024 / 1024:.1f} MB 超过上限 10 MB，请缩小后再导入",
        )

    # 2. UTF-8 解码（带 BOM 则用 utf-8-sig 自动剥离）
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise CSVParseError(
            "CSV_BAD_ENCODING",
            f"文件编码不是 UTF-8：{exc.reason}。请另存为 UTF-8（带或不带 BOM 均可）后重试",
        ) from exc

    # 3. csv.reader 标准双引号 / 字段内换行 / 逗号处理
    try:
        reader = csv.DictReader(io.StringIO(text, newline=""))
    except Exception as exc:
        raise CSVParseError("CSV_PARSE_FAILED", f"CSV 解析器初始化失败: {exc}") from exc

    # 4. 表头校验
    headers = set(reader.fieldnames or [])
    missing = REQUIRED_COLUMNS - headers
    if missing:
        raise CSVParseError(
            "CSV_MISSING_COLUMNS",
            f"CSV 必需列缺失: {sorted(missing)}。必需列={sorted(REQUIRED_COLUMNS)}，可选列={sorted(OPTIONAL_COLUMNS)}",
        )

    result = ParseResult()

    # 5. 逐行处理（跳过完全空行）
    for idx, row in enumerate(reader, start=2):  # line_no 1-based，含表头（= 1），首行数据 = 2
        result.total_rows += 1
        if result.total_rows > MAX_ROWS:
            raise CSVParseError(
                "CSV_TOO_MANY_ROWS",
                f"CSV 超过 {MAX_ROWS} 行上限，请缩小后再导入",
            )
        # 跳过完全空行（所有字段空白）
        if all((v is None or str(v).strip() == "") for v in row.values()):
            continue
        event, rej = validate_csv_row(row, line_no=idx, source=source, source_type=source_type)
        if event:
            result.events.append(event)
        elif rej:
            result.rejections.append(rej)

    return result
