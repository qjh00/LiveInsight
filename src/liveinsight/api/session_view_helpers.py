"""DEV-41 页面视图共用辅助（确定性，纯程序，不调用模型）。

- 主来源归类与并列优先级（R-41-06）
- 平台 / 数据类型白名单与创建时间自然日解析（R-41-06）
- 范围 / 证据时间格式化与快照证据视图（R-41-02、R-41-03）

供 routes_pages / routes_analyses / routes_qa / routes_compare 与单测共用。
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

SOURCE_TYPE_TO_CATEGORY = {
    "live_comment": "live",
    "csv_upload": "upload",
    "xlsx_upload": "upload",
    "json_upload": "upload",
    "mock": "mock",
}

PRIMARY_SOURCE_ORDER = ("live", "upload", "mock", "other")

PRIMARY_SOURCE_LABELS = {
    "live": "真实采集",
    "upload": "上传文件",
    "mock": "演示数据",
    "other": "其他来源",
    "none": "无数据",
}

SESSION_PLATFORMS = ("douyin", "kuaishou", "bilibili", "custom")
DATA_TYPES = ("live", "upload", "mock", "other", "none")

DATE_FILTER_ERROR = "日期格式应为 YYYY-MM-DD，且开始日期不能晚于结束日期；已忽略该时间条件"

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def source_category(source_type: str | None) -> str:
    """单条评论 source_type → 对外主来源类别。"""
    key = (source_type or "").strip()
    if not key:
        return "other"
    return SOURCE_TYPE_TO_CATEGORY.get(key, "other")


def primary_source_from_counts(counts: dict[str, int]) -> str:
    """按评论 source_type 计数计算主来源类别。

    - 数量最多者胜出；
    - 并列按 真实采集 > 上传文件 > 演示数据 > 其他来源；
    - 无评论 → none。
    """
    merged = {cat: 0 for cat in PRIMARY_SOURCE_ORDER}
    for source_type, n in (counts or {}).items():
        if not n:
            continue
        cat = source_category(source_type)
        if cat in merged:
            merged[cat] += int(n)
    best = "none"
    best_count = 0
    for cat in PRIMARY_SOURCE_ORDER:
        count = merged.get(cat, 0)
        if count > best_count:
            best, best_count = cat, count
    return best


def primary_source_label(category: str | None) -> str:
    return PRIMARY_SOURCE_LABELS.get(category or "", PRIMARY_SOURCE_LABELS["none"])


def format_created_date(ts: float | None) -> str:
    if ts is None:
        return "-"
    try:
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
    except Exception:
        return "-"


def format_evidence_time(ts: float | None) -> str:
    if ts is None:
        return "-"
    try:
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return "-"


def format_range_label(min_ts: float | None, max_ts: float | None) -> str:
    """实际评论起止时间：MM-DD HH:MM → MM-DD HH:MM（本地时区）。"""
    def _fmt(t: float) -> str:
        return datetime.fromtimestamp(t).strftime("%m-%d %H:%M")

    return f"{_fmt(min_ts)} → {_fmt(max_ts)}"


def _parse_date(value: str | None) -> datetime | None:
    raw = (value or "").strip()
    if not raw or not _DATE_RE.match(raw):
        return None
    try:
        return datetime.strptime(raw, "%Y-%m-%d")
    except ValueError:
        return None


def parse_filter_params(
    platform: str | None,
    date_from: str | None,
    date_to: str | None,
    data_type: str | None,
) -> dict:
    """解析并校验三处页面共用筛选参数（容错，不抛异常）。

    返回：
      platform / data_type: 白名单内值或 None（未知值忽略）
      date_from / date_to: 回显原始输入（trim 后）
      from_ts / to_ts: 本地自然日边界（左闭右开）；非法或倒置时为 None
      error: 统一提示文案或 None
    """
    platform_raw = (platform or "").strip().lower()
    platform_val = platform_raw if platform_raw in SESSION_PLATFORMS else None
    data_type_raw = (data_type or "").strip().lower()
    data_type_val = data_type_raw if data_type_raw in DATA_TYPES else None

    from_raw = (date_from or "").strip()
    to_raw = (date_to or "").strip()
    error = None
    from_ts = to_ts = None
    if from_raw or to_raw:
        d_from = _parse_date(from_raw) if from_raw else None
        d_to = _parse_date(to_raw) if to_raw else None
        invalid = (from_raw and d_from is None) or (to_raw and d_to is None)
        if not invalid and d_from is not None and d_to is not None and d_from > d_to:
            invalid = True
        if invalid:
            error = DATE_FILTER_ERROR
        else:
            if d_from is not None:
                from_ts = d_from.timestamp()
            if d_to is not None:
                to_ts = (d_to + timedelta(days=1)).timestamp()

    return {
        "platform": platform_val,
        "data_type": data_type_val,
        "date_from": from_raw,
        "date_to": to_raw,
        "from_ts": from_ts,
        "to_ts": to_ts,
        "error": error,
    }


def session_matches_candidate_filters(session, parsed: dict) -> bool:
    """DEV-43 R-43-03：仅依赖场次自身的筛选条件（平台 / 创建时间本地自然日）。

    与评论/主来源计数无关，可安全前置缩小候选集合；data_type 不在此判断。
    """
    platform = parsed.get("platform")
    if platform and (getattr(session, "platform", None) or "") != platform:
        return False
    from_ts = parsed.get("from_ts")
    to_ts = parsed.get("to_ts")
    created_at = getattr(session, "created_at", None)
    if from_ts is not None:
        if created_at is None or created_at < from_ts:
            return False
    if to_ts is not None:
        if created_at is None or created_at >= to_ts:
            return False
    return True


def candidate_sessions(sessions: list, parsed: dict) -> list:
    """按输入顺序保留命中平台/创建时间条件的候选场次（不改变排序语义）。"""
    return [s for s in sessions if session_matches_candidate_filters(s, parsed)]


def session_matches_filters(session, primary_map: dict[str, str], parsed: dict) -> bool:
    """单场次是否命中筛选条件（平台 / 创建时间本地自然日 / 主来源类别）。"""
    if not session_matches_candidate_filters(session, parsed):
        return False
    data_type = parsed.get("data_type")
    if data_type:
        sid = getattr(session, "session_id", "")
        if (primary_map.get(sid) or "none") != data_type:
            return False
    return True


def filter_sessions(sessions: list, primary_map: dict[str, str], parsed: dict) -> list:
    """按输入顺序保留命中筛选的场次（不改变原有排序语义）。"""
    return [s for s in sessions if session_matches_filters(s, primary_map, parsed)]


def resolve_snapshot_evidence(
    snapshot_repo, snapshot_id: str | None, keys: list[str]
) -> dict[str, dict]:
    """按 (snapshot_id, selection_key) 批量解析证据原文（一次查询）。

    缺失（无 snapshot_id 或快照/键不存在）不编造、不回退当前评论表。
    """
    if not snapshot_id or not keys:
        return {}
    resolved = snapshot_repo.resolve(snapshot_id, list(dict.fromkeys(keys)))
    out: dict[str, dict] = {}
    for key, sc in resolved.items():
        out[key] = {
            "selection_key": key,
            "author_name_masked": sc.author_name_masked or "匿名",
            "occurred_at_human": format_evidence_time(sc.occurred_at),
            "content": sc.content,
            "available": True,
            "unavailable_label": "",
        }
    return out


def resolve_snapshot_evidence_many(
    snapshot_repo, keys_by_snapshot: dict[str, list[str]]
) -> dict[str, dict[str, dict]]:
    """一次批量查询解析多个快照的指定 key；返回 {snapshot_id: {key: 视图}}。"""
    cleaned = {sid: keys for sid, keys in (keys_by_snapshot or {}).items() if sid and keys}
    if not cleaned:
        return {}
    resolved = snapshot_repo.resolve_many(cleaned)
    out: dict[str, dict[str, dict]] = {}
    for (snap_id, key), sc in resolved.items():
        out.setdefault(snap_id, {})[key] = {
            "selection_key": key,
            "author_name_masked": sc.author_name_masked or "匿名",
            "occurred_at_human": format_evidence_time(sc.occurred_at),
            "content": sc.content,
            "available": True,
            "unavailable_label": "",
        }
    return out


def citation_evidence_item(key: str, status: str | None, resolved: dict[str, dict]) -> dict:
    """单条引用的展示视图：有效且有原文 → 原文；合法但缺原文 → 暂不可用；非法 → 非法占位。"""
    if status != "valid":
        return {
            "selection_key": key,
            "status": status,
            "available": False,
            "unavailable_label": "原文不可用（非法引用）",
        }
    found = resolved.get(key)
    if found:
        return {"status": status, **found}
    return {
        "selection_key": key,
        "status": status,
        "available": False,
        "unavailable_label": "原文暂不可用",
    }
