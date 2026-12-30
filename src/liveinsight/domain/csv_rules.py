"""CSV 行级校验规则（领域层，纯函数，零框架依赖）。

校验失败返回 (None, RejectedRow)；合法行返回 (CommentEvent, None)。
行号 1-based（用户可读），包含表头，所以第一行数据是 line_no=2。
"""
from __future__ import annotations

from dataclasses import dataclass

from liveinsight.domain.models import CommentEvent

# 必需列（严格匹配，列名错整文件拒绝）
REQUIRED_COLUMNS = frozenset({"room_id", "content", "recv_at"})
# 可选列（允许缺失）
OPTIONAL_COLUMNS = frozenset({"msg_id", "user_id", "nickname"})

# 时间合理范围（epoch 秒）
MIN_EPOCH = 0
MAX_EPOCH = 4102444800  # 2100-01-01


@dataclass(frozen=True)
class RejectedRow:
    """被拒绝的 CSV 行（领域值对象，可序列化存入 import_rejections）。"""
    row_no: int          # 1-based，含表头（首行数据 = 2）
    reason_code: str     # 稳定错误码，便于前端分类展示
    detail: str          # 人类可读的详细原因
    field: str | None = None
    raw_excerpt_masked: str | None = None  # 该行原始内容脱敏截取（≤100 字符）


# --------------------- 领域校验 ---------------------

def validate_csv_row(row: dict, *, line_no: int, source: str = "csv", source_type: str = "csv_upload") -> tuple[CommentEvent | None, RejectedRow | None]:
    """校验单行。返回 (CommentEvent, None) 或 (None, RejectedRow)。"""
    excerpt = _mask_excerpt(row)

    # 1. room_id 必需非空
    room_id = (row.get("room_id") or "").strip()
    if not room_id:
        return None, RejectedRow(line_no, "ROOM_ID_EMPTY", "room_id 列不能为空", "room_id", excerpt)

    # 2. content 必需非空（NFKC 归一化 + 去空白后 ≥ 1 字符）
    from liveinsight.domain.identity import normalize_content
    content_raw = row.get("content") or ""
    content = normalize_content(content_raw)
    if not content:
        return None, RejectedRow(line_no, "CONTENT_EMPTY", "content 列内容为空", "content", excerpt)

    # 3. recv_at 必需合法 epoch 秒
    recv_at_raw = row.get("recv_at") or ""
    try:
        recv_at = float(recv_at_raw.strip())
    except (ValueError, AttributeError):
        return None, RejectedRow(line_no, "TIME_PARSE_ERROR", f"recv_at 无法解析为数字: {recv_at_raw!r}", "recv_at", excerpt)
    if recv_at != recv_at:  # NaN check
        return None, RejectedRow(line_no, "TIME_PARSE_ERROR", "recv_at 是 NaN", "recv_at", excerpt)
    if recv_at < MIN_EPOCH or recv_at > MAX_EPOCH:
        return None, RejectedRow(line_no, "TIME_OUT_OF_RANGE", f"recv_at 超出合理范围（{MIN_EPOCH} ~ {MAX_EPOCH}）", "recv_at", excerpt)

    # 4. 作者信息至少一个（nickname 或 user_id）
    nickname = (row.get("nickname") or "").strip()
    user_id = (row.get("user_id") or "").strip() or None
    if not nickname and not user_id:
        return None, RejectedRow(line_no, "AUTHOR_MISSING", "nickname 和 user_id 至少提供一个（需能标识说话人）", "nickname", excerpt)
    author_name = nickname or f"用户-{user_id[:6] if user_id else 'anon'}"

    # 5. msg_id 可选（缺失时退化哈希去重，dedup_key 以 h: 开头）
    msg_id = (row.get("msg_id") or "").strip() or None

    event = CommentEvent(
        source=source,           # "csv"
        source_type=source_type, # "csv_upload" / "mock" / "replay"
        channel_id=room_id,
        author_id=user_id,
        author_name=author_name,
        content=content,
        occurred_at=recv_at,
        message_id=msg_id,
    )
    return event, None


def _mask_excerpt(row: dict, max_len: int = 100) -> str:
    """把单行原始字段拼成脱敏片段，最多 max_len 字符。"""
    try:
        parts = [f"{k}={v}" for k, v in row.items() if v is not None]
        raw = " | ".join(parts)
        if len(raw) > max_len:
            raw = raw[: max_len - 3] + "..."
        return raw
    except Exception:
        return None
