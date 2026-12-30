"""RAG 检索规则领域层（纯函数，零框架依赖）。

职责：
  1. 从文本中提取 2-gram 关键词（纯 Python，零模型调用）
  2. BM25 打分（纯数学公式，不依赖 SQLite FTS5）
  3. Jaccard 相似度重排（set 操作）
  4. 排序、去重、截断（控制 prompt 膨胀）
  5. 文本截断（历史结论文本超长保护）
  6. 外部 Session key 检测（证据硬拦截辅助）

不负责：SQL 查询、HTTP 调用、数据库读写（application 层 rag_retriever 负责）。

核心不变量：
  - 检索范围严格按调用方传入过滤，不擅自扩展（BR-RAG-001）
  - 所有数据结构都是 frozen dataclass，便于测试和并发安全
  - 零外部依赖：只用 Python 标准库 collections、re、math
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field


# ============================================================
# 中文无意义停用词表（2-gram 关键词提取用）
# ============================================================
# 只列高频无意义中文单字 + 常见双字组合，不引入 jieba 等重型依赖
_STOPWORDS_SINGLE = frozenset(
    "的了是在和也就都不我你他她它我们你们他们她们它们"
    "这那这个那个一些什么怎么怎么样如何可以可能必须"
    "被把让给对向于与因所以但是而且或者还有以及"
    "啊哦呃嗯吧啦呢呀哎喂"
    "1234567890"
)

_STOPWORDS_BIGRAM = frozenset([
    "这个", "那个", "这些", "那些", "什么", "怎么", "如何", "怎样",
    "可以", "可能", "必须", "应该", "需要", "能够",
    "还是", "但是", "而且", "或者", "还有", "以及",
    "因为", "所以", "虽然", "不过", "只是", "就是",
    "大家", "我们", "你们", "他们", "她们",
    "觉得", "认为", "感觉", "希望", "想要",
    "一下", "一点", "一些", "一会儿",
    "直播", "主播", "大家好", "感谢", "谢谢",
    "今天", "明天", "后天", "昨天", "刚才",
    "知道", "看到", "说到", "说到", "问到",
    "真的", "确实", "到底", "究竟",
])


# ============================================================
# frozen dataclass 数据结构
# ============================================================

@dataclass(frozen=True)
class RAGRetrievalResult:
    """单条检索结果。"""
    session_id: str
    room_id: str
    theme_label: str
    summary: str          # 已截断的历史结论摘要
    evidence_count: int
    run_id: str
    # 内部排序用分数（非序列化字段）
    bm25_score: float = 0.0
    jaccard_score: float = 0.0

    @property
    def combined_score(self) -> float:
        """BM25 + Jaccard 综合分（权重各 0.5）。"""
        return self.bm25_score * 0.5 + self.jaccard_score * 0.5


@dataclass(frozen=True)
class RAGContext:
    """注入 prompt 的历史上下文容器。"""
    items: tuple[RAGRetrievalResult, ...]
    total_history_sessions: int
    retrieval_latency_ms: float


# ============================================================
# R1-R3: 关键词提取
# ============================================================

def extract_keywords(text: str, min_len: int = 2, max_len: int = 4) -> list[str]:
    """从文本中提取关键词（2-gram 为主，兼顾 3-gram、4-gram）。

    规则：
      - 先用正则提取中文字符串（连续 ≥2 个汉字）
      - 再提取英文单词和数字
      - 对中文段生成所有 2~4 gram
      - 过滤停用词
      - 去重 + 按频次排序取 top

    返回 list[str]（去重，按频次降序）。空输入 → []。
    """
    if not text or not text.strip():
        return []

    # 提取连续中文段
    chinese_segments = re.findall(r"[\u4e00-\u9fff]{2,}", text)
    # 提取英文/单词
    english_segments = re.findall(r"[a-zA-Z]{3,}", text)

    gram_counter: Counter[str] = Counter()

    for seg in chinese_segments:
        n = len(seg)
        # 生成所有连续 gram
        for window_size in range(min_len, min(max_len + 1, n + 1)):
            for i in range(n - window_size + 1):
                gram = seg[i:i + window_size]
                # 过滤停用词（单字停用词在 gram 内部不影响；停用双字整体过滤）
                if gram in _STOPWORDS_BIGRAM:
                    continue
                # 整个 gram 不应全部由单字停用词组成
                if all(ch in _STOPWORDS_SINGLE for ch in gram):
                    continue
                gram_counter[gram] += 1

    for seg in english_segments:
        seg_lower = seg.lower()
        if seg_lower in _STOPWORDS_BIGRAM:
            continue
        gram_counter[seg_lower] += 1

    # 去重 + 按频次降序，最多返回 15 个
    if not gram_counter:
        return []

    return [word for word, _ in gram_counter.most_common(15)]


# ============================================================
# R4-R6: BM25 打分
# ============================================================

def bm25_score(
    query_terms: list[str],
    doc_terms: list[str],
    avgdl: float,
    N: int,
    df_map: dict[str, int],
    k1: float = 1.2,
    b: float = 0.75,
) -> float:
    """标准 BM25 打分（纯数学公式）。

    参数：
      query_terms: 查询词列表（用户问题提取的关键词）
      doc_terms: 文档词列表（历史结论文本分词）
      avgdl: 所有历史文档平均长度
      N: 历史文档总数
      df_map: 每个查询词的文档频率（多少个文档包含该词）
      k1, b: BM25 标准参数（默认值通用场景够用）

    返回 BM25 分数。所有查询词都不在文档里 → 0.0。
    """
    if not query_terms or not doc_terms:
        return 0.0

    doc_counter = Counter(doc_terms)
    dl = len(doc_terms)
    score = 0.0

    for qt in query_terms:
        f = doc_counter.get(qt, 0)  # query term 在文档中的词频
        if f == 0:
            continue  # 该词不贡献

        df = df_map.get(qt, 0)
        # IDF = ln((N - df + 0.5) / (df + 0.5) + 1)
        idf = math.log((N - df + 0.5) / (df + 0.5) + 1)

        # TF normalization = f * (k1 + 1) / (f + k1 * (1 - b + b * dl / avgdl))
        tf_norm = f * (k1 + 1.0) / (f + k1 * (1.0 - b + b * dl / max(avgdl, 0.1)))

        score += idf * tf_norm

    return score


# ============================================================
# R7-R9: Jaccard 相似度
# ============================================================

def jaccard_similarity(set_a: set, set_b: set) -> float:
    """Jaccard 相似度 = |A ∩ B| / |A ∪ B|。

    两个都是空集 → 0.0（防除零）。
    """
    if not set_a or not set_b:
        return 0.0
    intersection = len(set_a & set_b)
    union = len(set_a | set_b)
    if union == 0:
        return 0.0
    return intersection / union


# ============================================================
# R10-R11: 文本截断
# ============================================================

def truncate_summary(text: str, max_len: int = 200) -> str:
    """硬截断历史结论文本。

    - 长度 ≤ max_len → 原样返回
    - 长度 > max_len → 截断到 max_len - 3，末尾加 '...'
    - max_len < 10 → 直接返回空字符串（不做无意义截断）
    """
    if not text:
        return ""
    if max_len < 10:
        return ""
    if len(text) <= max_len:
        return text
    return text[: max_len - 3] + "..."


# ============================================================
# R12-R13: 排序去重截断
# ============================================================

def rank_and_dedupe(
    candidates: list[RAGRetrievalResult],
    top_k: int = 5,
    per_run_limit: int = 2,
) -> list[RAGRetrievalResult]:
    """对候选结果排序 + 同 run_id 去重 + top_k 截断。

    规则：
      - 先按 combined_score 降序排列
      - 同 run_id 的多个候选 → 每组只保留 per_run_limit 条最高分
      - 最后只取 top_k 条
      - 空输入 → []
    """
    if not candidates:
        return []

    # 按综合分降序
    sorted_candidates = sorted(
        candidates,
        key=lambda c: c.combined_score,
        reverse=True,
    )

    # 同 run_id 组内限数
    run_count: Counter[str] = Counter()
    deduped: list[RAGRetrievalResult] = []
    for c in sorted_candidates:
        current_count = run_count.get(c.run_id, 0)
        if current_count >= per_run_limit:
            continue
        run_count[c.run_id] = current_count + 1
        deduped.append(c)

    # top_k 截断
    return deduped[:top_k]


# ============================================================
# R14: 空上下文构建
# ============================================================

def build_empty_rag_context() -> RAGContext:
    """构建空的 RAG 上下文（无历史时的占位）。"""
    return RAGContext(
        items=tuple(),
        total_history_sessions=0,
        retrieval_latency_ms=0.0,
    )


# ============================================================
# R15: 外部 Session key 检测
# ============================================================

_SELECTION_KEY_RE = re.compile(r"^c\d{6}$")


def external_key_detection(key: str, current_selection_keys: set[str]) -> bool:
    """判断 key 是否来自外部 Session（非当前快照）。

    规则：
      - key 属于 current_selection_keys → False（不是外部）
      - key 格式合法（c+6位数字）但不在当前集合 → True（外部 Session）
      - key 格式非法 → False（让现有 FORMAT_INVALID 处理，不重复标记）

    此函数为证据硬拦截提供辅助判断；真正的拦截逻辑在 EvidenceService 中。
    """
    if key in current_selection_keys:
        return False
    if _SELECTION_KEY_RE.match(key):
        return True
    return False
