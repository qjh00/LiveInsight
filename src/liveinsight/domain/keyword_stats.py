"""T1: 关键词与轻量趋势统计（domain 层纯函数，零框架依赖）。

设计约束：
  1. 纯函数（输入决定输出；无全局状态、无 IO）
  2. 不调用任何大模型 / 外部服务
  3. 只依赖 Python 标准库（collections、re）
  4. 对 None / 空输入安全返回空结果

核心能力：
  - 停用词过滤：内置约 200 条中文无意义词（单字 + 常见双字）
  - 2-gram 抽取：从干净文本中滑窗
  - 关键词排序：按频次降序，返回 Top N + 覆盖率 + 关联词
  - 时间趋势：按自动分桶粒度统计指定关键词的时序热度

为什么选 2-gram：
  电商直播评论的高频特征是名词短语（"连衣裙""发货""尺码""多少钱"），
  2-gram 足以覆盖且零依赖 jieba 等重型分词库。
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict


# ============================================================
# 内置停用词表（约 180 条，单字 + 常见双字无意义词）
# ============================================================

_STOPWORDS: set[str] = {
    # --- 单字 ---
    "的", "了", "吗", "啊", "呢", "吧", "是", "在", "有", "我", "你",
    "他", "她", "它", "这", "那", "就", "都", "也", "还", "要", "会",
    "能", "可", "不", "没", "很", "好", "太", "真", "挺", "蛮", "那",
    "一", "一个", "一下", "一些", "一样", "什么", "怎么", "为什么",
    "吗", "呢", "啊", "吧", "哦", "噢", "嗯", "呃", "哈", "呀", "哇",
    "嗨", "嘿", "哼", "嘛", "啦", "啵", "呗", "啰", "嘛",
    "和", "跟", "与", "或", "及", "等", "等等",
    "但", "但是", "可", "可是", "不过", "然而", "只是", "虽然",
    "如果", "假如", "要是", "只要", "只有", "无论", "不管",
    "因为", "所以", "因此", "于是", "而且", "或者", "还是",
    "自己", "大家", "人家", "别人", "我们", "你们", "他们",
    "这个", "那个", "这些", "那些", "这样", "那样", "怎么样",
    "哪里", "哪儿", "这边", "那边", "这里", "那里",
    # --- 双字无意义 ---
    "可以", "能够", "应该", "需要", "想要", "打算", "准备",
    "已经", "正在", "将要", "刚刚", "马上", "立刻", "立即",
    "刚才", "之前", "之后", "期间", "时候", "时间",
    "现在", "以后", "以前", "曾经", "原来", "其实", "本来",
    "当然", "确实", "肯定", "一定", "也许", "可能", "大概",
    "知道", "明白", "清楚", "了解", "觉得", "认为", "希望",
    "看看", "说说", "听听", "试试", "想想", "问问", "找找",
    "好的", "好啊", "好呀", "好吗", "好了", "好哦",
    "是的", "对的", "行的", "可以", "没问题", "好的",
    "谢谢", "多谢", "感谢", "麻烦", "拜托", "请",
    "真的", "真的呀", "真的吗", "真的哦",
    # --- 纯数字/符号也视作停用 ---
    "0", "1", "2", "3", "4", "5", "6", "7", "8", "9",
}


# ============================================================
# 文本清洗
# ============================================================

# 保留范围：CJK 统一汉字 U+4E00-U+9FFF + 字母数字
# 其余全部替换为空串（去掉标点、emoji、特殊符号）
_CLEAN_RE = re.compile(r"[^\u4e00-\u9fff\w]")


def _clean_text(text: str) -> str:
    """清洗文本：去除标点、emoji、特殊符号，保留汉字 + 字母数字。"""
    if not text:
        return ""
    return _CLEAN_RE.sub("", text)


# ============================================================
# n-gram 抽取
# ============================================================

def _extract_ngrams(text: str, n: int = 2) -> list[str]:
    """从原始文本中自动清洗后滑窗抽取 n-gram。

    短于 n 的文本 → 空列表；清洗后为空 → 空列表。
    自动跳过停用词 gram。
    """
    cleaned = _clean_text(text)
    if not cleaned or len(cleaned) < n:
        return []
    grams: list[str] = []
    for i in range(len(cleaned) - n + 1):
        gram = cleaned[i : i + n]
        if gram in _STOPWORDS:
            continue
        grams.append(gram)
    return grams


# ============================================================
# 停用词加载
# ============================================================

def _load_stopwords() -> set[str]:
    """返回内置停用词集合（测试用；生产直接用模块级常量）。"""
    return set(_STOPWORDS)


# ============================================================
# 自动分桶粒度
# ============================================================

def _auto_bucket_size(range_seconds: float) -> int:
    """根据时间范围自动选分桶粒度（BR-KW-003）。

      ≤30 分钟 → 5 分钟桶  (300s)
      ≤3 小时  → 15 分钟桶 (900s)
      其他     → 30 分钟桶 (1800s)
    """
    if range_seconds <= 1800:
        return 300
    if range_seconds <= 10800:
        return 900
    return 1800


# ============================================================
# extract_keywords 主函数
# ============================================================

def extract_keywords(
    comments: list[dict] | None,
    top_n: int = 20,
) -> list[dict]:
    """从评论列表提取 Top N 关键词。

    参数：
      - comments: 评论 dict 列表，每条至少含 "content"（str）
                  也接受 CommentEvent dataclass（自动取 .content）
      - top_n: 返回上限（默认 20，上限 50，≤0 返回空）

    返回：[{"word": str, "count": int, "coverage": float, "related": [str]}]
          - coverage = 包含该词的评论数 / 总评论数
          - related = 该词共现最多的 3 个非停用词
    """
    if not comments or top_n <= 0:
        return []

    total = len(comments)
    # 词频计数 + 每篇评论出现哪些词（用于 coverage）
    gram_total: Counter[str] = Counter()
    gram_per_comment: list[set[str]] = []  # 每条评论出现过哪些 gram
    # 共现矩阵：gram → Counter{other_gram: count}
    cooccur: dict[str, Counter[str]] = defaultdict(Counter)

    for raw in comments:
        # 兼容 dict 和 dataclass（domain 层常见两种输入）
        content = (
            raw.get("content", "")
            if isinstance(raw, dict)
            else getattr(raw, "content", "")
        )
        cleaned = _clean_text(content)
        grams_in_comment = _extract_ngrams(cleaned, n=2)
        unique_grams = set(grams_in_comment)  # 去重（同一评论多次出现同一 gram 只算一次共现）

        gram_total.update(grams_in_comment)
        gram_per_comment.append(unique_grams)

        # 共现：两两 gram 在同一评论中
        gram_list = list(unique_grams)
        for i, g1 in enumerate(gram_list):
            for g2 in gram_list[i + 1 :]:
                cooccur[g1][g2] += 1
                cooccur[g2][g1] += 1

    if not gram_total:
        return []

    # coverage：每个 gram 出现在多少条独立评论中
    gram_coverage: dict[str, int] = defaultdict(int)
    for grams in gram_per_comment:
        for g in grams:
            gram_coverage[g] += 1

    # 排序：频次降序
    top_grams = gram_total.most_common(min(top_n * 5, len(gram_total)))

    result: list[dict] = []
    for gram, count in top_grams:
        if len(result) >= top_n:
            break
        cov = gram_coverage.get(gram, 0) / total
        # 取共现最多的 3 个非停用词
        related_cands = [
            w for w, _ in cooccur.get(gram, Counter()).most_common(5)
            if w not in _STOPWORDS and w != gram
        ][:3]
        result.append({
            "word": gram,
            "count": count,
            "coverage": round(cov, 4),
            "related": related_cands,
        })

    return result


# ============================================================
# extract_trends 主函数
# ============================================================

def extract_trends(
    comments: list[dict] | None,
    keywords: list[str] | None,
    bucket_size: int | None = None,
) -> dict:
    """统计指定关键词在各时间桶内的热度。

    参数：
      - comments: 评论列表（同 extract_keywords）；需含 occurred_at（epoch 秒）
      - keywords: 要追踪的关键词列表；空或 None → 返回空 buckets
      - bucket_size: 分桶粒度（秒）；None → 按评论时间跨度自动计算

    返回：{
        "bucket_size_seconds": int,
        "total_buckets": int,
        "buckets": [
            {"bucket_start": float, "total_comments": int,
             "keyword_counts": {kw: int, ...}},
            ...
        ]
    }
    """
    # --- 空输入快速返回 ---
    if not comments or not keywords:
        return {"bucket_size_seconds": bucket_size or 300,
                "total_buckets": 0, "buckets": []}

    # --- 提取时间戳 ---
    items: list[tuple[float, str]] = []  # (occurred_at, cleaned_content)
    for raw in comments:
        if isinstance(raw, dict):
            ts = raw.get("occurred_at")
            content = raw.get("content", "")
        else:
            ts = getattr(raw, "occurred_at", None)
            content = getattr(raw, "content", "")
        if ts is None or not isinstance(ts, (int, float)):
            continue
        items.append((float(ts), _clean_text(content)))

    if not items:
        return {"bucket_size_seconds": bucket_size or 300,
                "total_buckets": 0, "buckets": []}

    # --- 按时间排序 ---
    items.sort(key=lambda x: x[0])

    # --- 计算分桶粒度 ---
    if bucket_size is None:
        range_s = items[-1][0] - items[0][0] if len(items) > 1 else 1.0
        bucket_size = _auto_bucket_size(range_s)
    bucket_size = max(bucket_size, 60)  # 下限 60 秒，避免过细碎

    # --- 关键词集合（clean 后的版本）---
    clean_kw = [_clean_text(k) for k in keywords]
    # 过滤空关键词
    kw_set = [k for k in clean_kw if k]
    if not kw_set:
        return {"bucket_size_seconds": bucket_size,
                "total_buckets": 0, "buckets": []}

    # --- 分桶统计 ---
    first_ts = items[0][0]
    last_ts = items[-1][0]
    # 第一个桶起点：向下取整到 bucket_size
    first_bucket = (first_ts // bucket_size) * bucket_size
    # 最后一个桶：向上取整覆盖最后一条
    last_bucket = ((last_ts // bucket_size) + 1) * bucket_size

    # 初始化桶
    bucket_map: dict[float, dict] = {}
    t = first_bucket
    while t < last_bucket:
        bucket_map[t] = {
            "bucket_start": t,
            "total_comments": 0,
            "keyword_counts": {kw: 0 for kw in kw_set},
        }
        t += bucket_size

    # --- 填入评论 ---
    for ts, content in items:
        bucket_start = (ts // bucket_size) * bucket_size
        if bucket_start not in bucket_map:
            continue
        bucket = bucket_map[bucket_start]
        bucket["total_comments"] += 1
        for kw in kw_set:
            if kw in content:
                bucket["keyword_counts"][kw] += 1

    buckets = sorted(bucket_map.values(), key=lambda b: b["bucket_start"])

    return {
        "bucket_size_seconds": bucket_size,
        "total_buckets": len(buckets),
        "buckets": buckets,
    }
