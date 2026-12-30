"""T3: 文件格式分派器 —— 根据扩展名/content-type 自动路由到对应解析器。

签名与 CSV/XLSX/JSON 适配器完全一致（都返回 ParseResult）。
"""
from __future__ import annotations

import os

from liveinsight.adapters.csv_adapter import (
    CSVParseError,
    MAX_FILE_BYTES,
    MAX_ROWS,
    ParseResult,
    parse_csv_bytes,
)
from liveinsight.adapters.json_adapter import JSONParseError, parse_json_bytes
from liveinsight.adapters.xlsx_adapter import XLSXParseError, parse_xlsx_bytes


# 扩展名 → source / source_type / 解析器 三元组（按扩展名优先匹配）
_SUPPORTED_EXTS = {
    ".csv":    ("csv",  "csv_upload",      parse_csv_bytes),
    ".xlsx":   ("xlsx", "xlsx_upload",     parse_xlsx_bytes),
    ".json":   ("json", "json_upload",     parse_json_bytes),
}

SUPPORTED_EXTENSIONS = set(_SUPPORTED_EXTS.keys())


class UnsupportedFormatError(Exception):
    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


def dispatch_parse(
    file_bytes: bytes,
    *,
    file_name: str | None = None,
    content_type: str | None = None,
    force_source_type: str | None = None,
) -> ParseResult:
    """根据文件扩展名或 content-type 选择解析器。

    判定优先级：文件扩展名 > content-type 兜底 → UnsupportedFormatError。
    force_source_type 可覆盖解析器默认的 source_type（同时覆盖 source 为 "custom"）。
    """
    # 1. 扩展名优先
    ext: str | None = None
    if file_name:
        ext = os.path.splitext(file_name.lower())[1]

    if ext and ext in _SUPPORTED_EXTS:
        source, default_stype, parser = _SUPPORTED_EXTS[ext]
        if force_source_type:
            source = "custom"
            stype = force_source_type
        else:
            stype = default_stype
        return parser(file_bytes, source=source, source_type=stype)

    # 2. content-type 兜底
    if content_type:
        ct_lower = content_type.lower()
        if "spreadsheetml" in ct_lower or "xlsx" in ct_lower:
            return parse_xlsx_bytes(file_bytes, source=("custom" if force_source_type else "xlsx"),
                                    source_type=(force_source_type or "xlsx_upload"))
        if "json" in ct_lower:
            return parse_json_bytes(file_bytes, source=("custom" if force_source_type else "json"),
                                    source_type=(force_source_type or "json_upload"))
        if "csv" in ct_lower or "text/plain" in ct_lower:
            return parse_csv_bytes(file_bytes, source=("custom" if force_source_type else "csv"),
                                   source_type=(force_source_type or "csv_upload"))

    # 3. 尝试 JSON（纯文本可能是 JSON），再尝试 CSV
    if file_bytes.startswith(b"[") or file_bytes.startswith(b"{"):
        try:
            return parse_json_bytes(file_bytes, source=("custom" if force_source_type else "json"),
                                    source_type=(force_source_type or "json_upload"))
        except JSONParseError:
            pass

    if b"," in file_bytes[:200]:
        try:
            return parse_csv_bytes(file_bytes, source=("custom" if force_source_type else "csv"),
                                   source_type=(force_source_type or "csv_upload"))
        except CSVParseError:
            pass

    raise UnsupportedFormatError(
        f"不支持的文件格式。支持：{sorted(SUPPORTED_EXTENSIONS)}。"
        f"文件名={file_name!r}，content-type={content_type!r}",
    )
