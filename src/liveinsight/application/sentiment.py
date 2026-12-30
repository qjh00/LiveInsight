"""SentimentInsightService：Session 级热词提取 + 情绪总结（FR-COL-002）。

两阶段：
  1. extract_hotwords(session_id) —— 从评论里提取高频词（本地分词，不调 LLM）
  2. summarize_session(session_id) —— 调 LLM 做情绪判断 + 2-3 句总结 + 3 个亮点

设计原则：
  - 热词提取本地做（轻量、确定性），情绪标签可选加（LLM 每个 term 贴正/负/中性）
  - 情绪总结单轮 LLM 调用（不是 Map/Reduce），输出严格 JSON schema
  - 评论截断：前 200 条 或 前 4000 字符，避免 token 爆炸
  - 任何 LLM 错误降级：insights.error 字段记录失败原因，不阻塞主流程
"""
from __future__ import annotations

import json
import re
import time
from collections import Counter
from pydantic import BaseModel, Field
from typing import Any

# ---------------------------------------------------------------- LLM 输出 schema

class SessionInsightSchema(BaseModel):
    sentiment_score: float | None = Field(description="-1.0~1.0, 负数消极 正数积极", ge=-1.0, le=1.0)
    sentiment_label: str = Field(description="positive / negative / mixed / neutral")
    summary: str = Field(description="2-3 句中文总结，100 字以内", max_length=160)
    highlights: list[str] = Field(description="2-3 个亮点", min_length=2, max_length=3)


# ---------------------------------------------------------------- 停用词 + 分词

# 极简停用词表（中文常见口语/语气词/弹幕高频垃圾词）
_STOPWORDS_CN = set("""
的 了 是 在 我 有 和 就 不 人 都 一 一个 上 也 很 到 说 要 去 你 会 着 没有 看 好
自己 这 他 她 它 们 那 些 什么 怎么 为什么 因为 所以 但是 如果 虽然 然后 哈哈 哈哈哈
666 233 wuawua awsl yyds 卧槽 牛 牛啊 牛批 牛逼 草 艹 妈的 鸡 巴 靠 哦 啊 哈 嘿 嗯 唔 呀 哟
嘿嘿 嗯嗯 哈哈哈哈 哈哈哈呀 哈哈哈啊 哈哈哈哈哈哈 6 66 66666 打 call 支持 顶
""".split())

_STOPWORDS_EN = set("""
the a an of to in is it you that and for are this was with be on at by from
as or an but if will we your can my i they he she me not 哈哈 666 wow nice
""".split())


def _tokenize(text: str) -> list[str]:
    """轻量中文分词（二元组 + 英文单词 split）。

    不引入 jieba 等依赖：
      - 英文单词: re.findall(r"[a-zA-Z]{2,}", ...)
      - 中文二元组: 连续 2 个中文字符 → 加入 Counter；3 个 → 同时加二元组 + 三元组
      - 过滤停用词 + 单字 + 纯数字
    """
    if not text:
        return []
    tokens: list[str] = []

    # 英文单词
    for w in re.findall(r"[a-zA-Z]{2,}", text):
        wl = w.lower()
        if wl not in _STOPWORDS_EN:
            tokens.append(wl)

    # 中文二元组
    for m in re.finditer(r"[\u4e00-\u9fff]{2,}", text):
        seg = m.group()
        n = len(seg)
        for i in range(n - 1):
            bigram = seg[i:i + 2]
            if bigram not in _STOPWORDS_CN and not re.match(r"^[0-9]+$", bigram):
                tokens.append(bigram)

    return tokens


# ---------------------------------------------------------------- Service

class SentimentInsightService:
    """热词 + 情绪分析应用服务。

    构造时注入依赖（comment_repo 读评论；prompt_loader + model_gateway 调 LLM；insight_repo + hotword_repo 落库）。
    """

    def __init__(
        self,
        *,
        comment_repo: Any,     # SqlCommentRepository
        insight_repo: Any,      # SqlSessionInsightRepository
        hotword_repo: Any,      # SqlHotwordRepository
        model_gateway: Any | None = None,    # ModelGateway Protocol
        prompt_loader: Any | None = None,    # PromptLoader
        prompt_id: str = "session_insight",
    ) -> None:
        self._comment = comment_repo
        self._insight = insight_repo
        self._hotword = hotword_repo
        self._gw = model_gateway
        self._pl = prompt_loader
        self._prompt_id = prompt_id

    # ================================================================== 主入口

    def analyze_session(self, session_id: str, *, top_n: int = 15) -> dict:
        """一个 session 的完整分析。

        返回 {hotwords: [...], insight: {...}, errors: [...]}
        errors 记录 LLM 失败的原因（如果有），不影响热词本地分析。
        """
        comments = self._fetch_comments(session_id)
        result: dict = {
            "session_id": session_id,
            "comment_count": len(comments),
            "hotwords": [],
            "insight": None,
            "errors": [],
        }

        if len(comments) == 0:
            return result

        # Step 1: 热词（本地，确定性）
        try:
            hotwords = self._extract_hotwords(comments, top_n=top_n)
            self._hotword.bulk_insert(session_id, hotwords)
            result["hotwords"] = hotwords
        except Exception as e:
            result["errors"].append(f"hotwords: {e}")

        # Step 2: 情绪总结（LLM，可失败降级）
        try:
            insight = self._summarize_via_llm(session_id, comments)
            result["insight"] = insight
        except Exception as e:
            result["errors"].append(f"insight: {e}")

        return result

    # ================================================================== 子步骤

    def _fetch_comments(self, session_id: str, limit: int = 200) -> list[dict]:
        """读评论（按 occurred_at 升序）。"""
        # fetch_range 签名：(session_id, start_ts, end_ts, limit)
        try:
            rows = self._comment.fetch_range(session_id, None, None, limit=limit)
        except TypeError:
            rows = self._comment.fetch_range(session_id, None, None)[:limit]
        return rows

    def _extract_hotwords(self, comments: list[dict], *, top_n: int) -> list[dict]:
        """本地分词 + 停用词过滤 + 取 top_n。

        返回 [{term, frequency}]。情绪标签不在这里贴（可选 LLM 每个词单独评估）。
        """
        counter: Counter = Counter()
        for c in comments:
            content = c.get("content", "")
            counter.update(_tokenize(content))

        top = counter.most_common(top_n)
        return [{"term": t, "frequency": f} for t, f in top if f >= 1]

    def _summarize_via_llm(self, session_id: str, comments: list[dict]) -> dict | None:
        """调 LLM 做情绪总结，结果落 session_insights 表。

        任何异常都捕获，写入 insights.error 字段但不 raise。
        """
        if self._gw is None or self._pl is None:
            return None

        # 截断：前 200 条 + 前 4000 字符
        truncated = comments[:200]
        comments_text = "\n".join(
            f"[#{i}] {c.get('author_name_masked') or c.get('author_name', '?')}: {c.get('content', '')}"
            for i, c in enumerate(truncated, 1)
        )
        if len(comments_text) > 4000:
            comments_text = comments_text[:4000] + "\n...(truncated)"

        # 加载 prompt
        try:
            entry = self._pl.load(self._prompt_id)
            prompt_version = entry.version
            model_id = entry.model_family or "unknown"
            prompt_text = entry.content or ""
            # 填模板变量
            prompt_text = prompt_text.replace("{comments}", comments_text)
        except Exception as e:
            self._insight.upsert(
                session_id,
                prompt_id=self._prompt_id, prompt_version="unknown", model_id="unknown",
                sentiment_score=None, sentiment_label=None, summary=None, highlights_json=None,
                error=f"prompt_load_error: {e}",
            )
            return None

        # 调 LLM
        try:
            result = self._gw.call_structured(
                prompt_text,
                SessionInsightSchema,
                prompt_id=self._prompt_id,
                prompt_version=prompt_version,
            )
        except Exception as e:
            self._insight.upsert(
                session_id,
                prompt_id=self._prompt_id, prompt_version=prompt_version, model_id=model_id,
                sentiment_score=None, sentiment_label=None, summary=None, highlights_json=None,
                error=f"llm_call_error: {e}",
            )
            return None

        if not result.success or result.parsed is None:
            self._insight.upsert(
                session_id,
                prompt_id=self._prompt_id, prompt_version=prompt_version, model_id=model_id,
                sentiment_score=None, sentiment_label=None, summary=None, highlights_json=None,
                error=f"llm_response_error: {getattr(result, 'error', 'empty_response')}",
            )
            return None

        p = result.parsed
        highlights_json = json.dumps(p.highlights, ensure_ascii=False) if p.highlights else None
        insight_id = self._insight.upsert(
            session_id,
            prompt_id=self._prompt_id,
            prompt_version=str(prompt_version),
            model_id=model_id,
            sentiment_score=p.sentiment_score,
            sentiment_label=p.sentiment_label,
            summary=p.summary,
            highlights_json=highlights_json,
            error=None,
        )
        return {
            "insight_id": insight_id,
            "sentiment_score": p.sentiment_score,
            "sentiment_label": p.sentiment_label,
            "summary": p.summary,
            "highlights": p.highlights,
        }
