"""Excel (.xlsx) 适配器：字节流 → CommentEvent 列表 + 拒绝明细。

复用 csv_rules 的必需列校验 + 行级 validate_csv_row，与 CSV 解析器输出完全相同的 ParseResult。

MVP 简化策略：
  - 只读第一个工作表（openpyxl.Workbook.active）
  - 只支持 .xlsx（不支持旧格式 .xls，避免引入 xlrd 安全问题）
  - Excel 空单元格 → None → 统一转为空字符串后校验
  - 行号语义与 CSV 对齐：row 1 = 表头（line_no=1），首行数据 line_no=2

约束（与 CSV 共享）：
  - 文件大小上限 10 MB（MAX_FILE_BYTES，csv_adapter 已定义）
  - 行数上限 50,000（MAX_ROWS，csv_adapter 已定义）
  - 必需列 room_id/content/recv_at 严格匹配
"""
from __future__ import annotations

from liveinsight.adapters.csv_adapter import (
    CSVParseError,
    MAX_FILE_BYTES,
    MAX_ROWS,
    ParseResult,
)
from liveinsight.domain.csv_rules import (
    OPTIONAL_COLUMNS,
    REQUIRED_COLUMNS,
    validate_csv_row,
)


class XLSXParseError(Exception):
    """整文件级错误（CSVParseError 的 Excel 对应版本，独立类型方便上层区分）。"""

    def __init__(self, error_code: str, detail: str):
        super().__init__(detail)
        self.error_code = error_code
        self.detail = detail


def parse_xlsx_bytes(
    data: bytes,
    *,
    source: str = "xlsx",
    source_type: str = "xlsx_upload",
) -> ParseResult:
    """解析 Excel (.xlsx) 字节流。

    - 文件超限 → raise XLSXParseError
    - 非 xlsx 格式 → raise XLSXParseError
    - 表头缺失 → raise XLSXParseError
    - 逐行校验 → 合法加 events，非法加 rejections（不中断）
    """
    # 1. 文件大小硬上限
    if len(data) > MAX_FILE_BYTES:
        raise XLSXParseError(
            "XLSX_FILE_TOO_LARGE",
            f"文件 {len(data) / 1024 / 1024:.1f} MB 超过上限 10 MB，请缩小后再导入",
        )

    # 2. openpyxl 加载（只读 + data_only 避免公式求值开销）
    try:
        import openpyxl
        from io import BytesIO

        wb = openpyxl.load_workbook(
            BytesIO(data),
            read_only=True,
            data_only=True,
            # data_only=True 时公式单元格返回已计算值（若文件保存时无值则为 None）
        )
    except ImportError:
        raise XLSXParseError(
            "XLSX_DEPS_MISSING",
            "openpyxl 未安装。请先 pip install openpyxl>=3.1",
        )
    except Exception as exc:
        raise XLSXParseError(
            "XLSX_PARSE_FAILED",
            f"无法解析 Excel 文件（可能格式错误或已损坏）：{exc}",
        ) from exc

    ws = wb.active

    # 3. 读表头行（Excel row 1 = line_no 1）
    header_row = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), None)
    if header_row is None:
        raise XLSXParseError("XLSX_EMPTY_FILE", "Excel 文件为空（无表头行）")

    # 表头转小写 + strip（宽松兼容：去掉前后空格、大小写差异）
    headers = [str(h).strip().lower() if h is not None else "" for h in header_row]
    # 去掉全空表头（Excel 可能末尾有多余空列）
    while headers and headers[-1] == "":
        headers.pop()

    if not headers:
        raise XLSXParseError("XLSX_EMPTY_FILE", "Excel 文件表头为空")

    # 4. 必需列校验
    missing = REQUIRED_COLUMNS - set(headers)
    if missing:
        raise XLSXParseError(
            "XLSX_MISSING_COLUMNS",
            f"Excel 必需列缺失: {sorted(missing)}。必需列={sorted(REQUIRED_COLUMNS)}，可选列={sorted(OPTIONAL_COLUMNS)}",
        )

    # 5. 逐行处理（从 row 2 开始）
    result = ParseResult()

    for row_idx, row_values in enumerate(
        ws.iter_rows(min_row=2, values_only=True), start=2
    ):
        # 全空行跳过（与 CSV 一致：跳过且不计入 total_rows）
        if row_values is None or all(
            v is None or (isinstance(v, str) and v.strip() == "") for v in row_values
        ):
            continue

        result.total_rows += 1
        if result.total_rows > MAX_ROWS:
            raise XLSXParseError(
                "XLSX_TOO_MANY_ROWS",
                f"Excel 超过 {MAX_ROWS} 行上限，请缩小后再导入",
            )

        # 转为 dict（表头 → 值，统一转成字符串，None → ""）
        # 关键点：CSV 路径下所有值都是 str；Excel 里数字是 int/float，
        # validate_csv_row 用 .strip()，这里必须先统一 str() 才能让校验函数复用
        row_dict: dict[str, object] = {}
        for h, v in zip(headers, row_values):
            if h == "":
                continue
            if v is None:
                row_dict[h] = ""
            elif isinstance(v, (int, float)):
                # Excel 数字（int/float）→ 字符串表示
                # 整秒 epoch 不该有小数，但如果有也保留
                if isinstance(v, float) and v.is_integer():
                    row_dict[h] = str(int(v))
                else:
                    row_dict[h] = str(v)
            else:
                row_dict[h] = str(v)

        event, rej = validate_csv_row(
            row_dict, line_no=row_idx, source=source, source_type=source_type,
        )
        if event:
            result.events.append(event)
        elif rej:
            result.rejections.append(rej)

    return result
