"""JSON 导入适配器：字节流（UTF-8 JSON array）→ CommentEvent 列表 + 拒绝明细。

格式约定：顶层必须是 JSON array，每个元素必须是 object/dict。
必需字段：room_id / content / recv_at（与 CSV/Excel 共享 csv_rules 校验）。

JSON 里的数字直接是 Python int/float（不是 str），
但 validate_csv_row 用 .strip() 字符串方法——所以也需要统一转 str（同 Excel 修复策略）。
"""
from __future__ import annotations

import json as _json

from liveinsight.adapters.csv_adapter import (
    MAX_FILE_BYTES,
    MAX_ROWS,
    ParseResult,
)
from liveinsight.domain.csv_rules import RejectedRow, validate_csv_row


class JSONParseError(Exception):
    """整文件级错误。"""

    def __init__(self, error_code: str, detail: str):
        super().__init__(detail)
        self.error_code = error_code
        self.detail = detail


def _to_str(v):
    """与 xlsx_adapter 同构：把 JSON 值统一成 str（None → ""）。"""
    if v is None:
        return ""
    if isinstance(v, (int, float)):
        return str(int(v)) if isinstance(v, float) and v.is_integer() else str(v)
    if isinstance(v, bool):
        return str(v)
    return str(v)


def parse_json_bytes(
    data: bytes,
    *,
    source: str = "json",
    source_type: str = "json_upload",
) -> ParseResult:
    """解析 JSON 字节流。

    - 文件超限 / 非 JSON / 非数组  → raise JSONParseError（整文件失败）
    - 元素非 dict → 逐行拒绝（不中断）
    - 字段缺失 / 类型错误 → 复用 validate_csv_row 拒绝
    """
    if len(data) > MAX_FILE_BYTES:
        raise JSONParseError(
            "JSON_FILE_TOO_LARGE",
            f"文件 {len(data) / 1024 / 1024:.1f} MB 超过上限 10 MB",
        )

    # 1. JSON 语法解析
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise JSONParseError(
            "JSON_ENCODING_ERROR",
            f"JSON 必须是 UTF-8 编码: {exc}",
        ) from exc

    try:
        parsed = _json.loads(text)
    except _json.JSONDecodeError as exc:
        raise JSONParseError(
            "JSON_SYNTAX_ERROR",
            f"JSON 语法错误（第 {exc.lineno} 行，第 {exc.colno} 列）：{exc.msg}",
        ) from exc

    # 2. 顶层必须是数组
    if not isinstance(parsed, list):
        raise JSONParseError(
            "JSON_NOT_ARRAY",
            "JSON 顶层必须是数组（形如 [{...}, {...}]），不支持单个对象或其他格式",
        )

    # 3. 逐元素处理
    result = ParseResult()
    for idx, item in enumerate(parsed):
        # line_no = idx + 1（JSON 0-based → CSV 语义对齐：从 1 起计数）
        result.total_rows += 1
        if result.total_rows > MAX_ROWS:
            raise JSONParseError(
                "JSON_TOO_MANY_ROWS",
                f"JSON 超过 {MAX_ROWS} 条记录上限，请缩小后再导入",
            )

        if not isinstance(item, dict):
            result.rejections.append(RejectedRow(
                row_no=idx + 1,
                reason_code="JSON_ITEM_NOT_OBJECT",
                detail=f"第 {idx + 1} 条不是 JSON 对象（dict），而是 {type(item).__name__}",
                field=None,
                raw_excerpt_masked=f"type={type(item).__name__}",
            ))
            continue

        # 统一转成 str 后复用 CSV 校验
        row_dict = {k: _to_str(v) for k, v in item.items()}
        event, rej = validate_csv_row(
            row_dict, line_no=idx + 1, source=source, source_type=source_type,
        )
        if event:
            result.events.append(event)
        elif rej:
            result.rejections.append(rej)

    return result
