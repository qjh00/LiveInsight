"""radar_stats：实时雷达滑动窗口热词（Domain 层纯函数，零框架依赖）。

设计约束：
  1. 纯函数（输入决定输出；无全局状态、无 IO）
  2. 不调用任何大模型 / 外部服务（BR-RT-003 零成本）
  3. 只依赖 Python 标准库 + 复用 domain.keyword_stats.extract_keywords
  4. 对 None / 空输入安全返回空结果
  5. 时间范围过滤：occurred_at ∈ [window_start, window_end)

与 keyword_stats.extract_keywords 的关系：
  - 热词提取核心逻辑完全复用（2-gram + 停用词 + 频次排序）
  - 本层增加：时间范围过滤、max_comments_to_process 截断、窗口元数据包装
"""
from __future__ import annotations

from liveinsight.domain.keyword_stats import extract_keywords, _STOPWORDS


# ---- 雷达专属增强：单字停用词集合（用于过滤「的了」这类连续单字停用词二元组）----
# 从 keyword_stats._STOPWORDS 中提取长度为 1 的条目
_SINGLE_CHAR_STOPWORDS: set[str] = {w for w in _STOPWORDS if len(w) == 1}


def _is_all_single_char_stopwords(gram: str) -> bool:
    """判断一个 gram 的每个字是否都是单字停用词。
    例如：'的了' → True（'的' 和 '了' 都是单字停用词）；'发货' → False。
    """
    if not gram:
        return False
    return all(ch in _SINGLE_CHAR_STOPWORDS for ch in gram)


def extract_sliding_hotwords(
    comments: list[dict] | None,
    *,
    window_start: float,
    window_end: float,
    top_n: int = 15,
    max_comments_to_process: int = 500,
) -> dict:
    """从滑动窗口内评论提取热词。

    参数：
      - comments: 评论 dict 列表（每条含 content + occurred_at）
      - window_start: 滑动窗口起点（epoch 秒，包含）
      - window_end:   滑动窗口终点（epoch 秒，不包含）
      - top_n:        返回热词上限（默认 15）
      - max_comments_to_process: 最多处理多少条评论（防止窗口内评论过多）

    返回：{
        "window_start": float,      — 传入的窗口起点
        "window_end":   float,      — 传入的窗口终点
        "comment_count": int,       — 窗口内实际评论数（未截断前）
        "processed_count": int,     — 实际参与热词统计的条数（截断后）
        "truncated": bool,          — 是否触发了截断
        "hotwords": [               — Top N 热词（同 keyword_stats 返回格式）
            {"word": str, "count": int, "coverage": float, "related": [str]},
            ...
        ]
    }
    """
    # ---- 空输入快速返回 ----
    if not comments:
        return _empty_result(window_start, window_end)
    if top_n <= 0:
        r = _empty_result(window_start, window_end)
        return r

    # ---- 时间范围过滤：occurred_at ∈ [window_start, window_end) ----
    in_range: list[dict] = []
    for c in comments:
        ts = c.get("occurred_at") if isinstance(c, dict) else getattr(c, "occurred_at", None)
        if ts is None or not isinstance(ts, (int, float)):
            continue
        if window_start <= ts < window_end:
            in_range.append(c)

    comment_count = len(in_range)
    if comment_count == 0:
        r = _empty_result(window_start, window_end)
        r["comment_count"] = 0
        return r

    # ---- 截断（BR-RT-001 控制成本：防止过多评论拖慢）----
    truncated = comment_count > max_comments_to_process
    processed = in_range[:max_comments_to_process] if truncated else in_range

    # ---- 复用 keyword_stats 核心提取逻辑 ----
    raw_hotwords = extract_keywords(processed, top_n=top_n * 2)  # 多提一些留过滤余量

    # ---- 雷达专属增强过滤：跳过全由单字停用词组成的 gram（如「的了」「吗啊」）----
    hotwords = [
        hw for hw in raw_hotwords
        if not _is_all_single_char_stopwords(hw.get("word", ""))
    ][:top_n]

    return {
        "window_start": window_start,
        "window_end": window_end,
        "comment_count": comment_count,
        "processed_count": len(processed),
        "truncated": truncated,
        "hotwords": hotwords,
    }


def _empty_result(window_start: float, window_end: float) -> dict:
    """构造空结果（输入为空或无匹配评论）。"""
    return {
        "window_start": window_start,
        "window_end": window_end,
        "comment_count": 0,
        "processed_count": 0,
        "truncated": False,
        "hotwords": [],
    }
