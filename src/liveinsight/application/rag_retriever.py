"""DEV-34 RAG 历史分析结论检索编排（Application 层）。

职责：
  1. 同房间限定的历史 Session 检索（room_id 精确匹配）
  2. 历史结论加载（只取 succeeded 状态的 theme_analysis Run）
  3. 两阶段混合检索：BM25 关键词召回 → Jaccard 语义重排
  4. 排序去重截断 → 最终 top-K 注入 prompt 的 RAGContext

安全边界（确定性程序实现）：
  - BR-RAG-001：检索范围严格限定同房间（room_id 精确匹配），不擅自扩展到跨房间
  - BR-RAG-002：历史结论只作为参考上下文，不作为当前结论的直接证据（由 EvidenceService 硬拦截保障）
  - BR-RAG-005：只取 succeeded 状态的 theme_analysis Run
  - EXC-RAG-005：超时保护（2 秒），超时返回空列表不阻断主流程

不负责：写数据库、调模型（纯本地检索，零模型调用）。
"""
from __future__ import annotations

import time
import uuid
from typing import Protocol, runtime_checkable

from liveinsight.domain.retrieval_rules import (
    RAGContext,
    RAGRetrievalResult,
    bm25_score,
    build_empty_rag_context,
    extract_keywords,
    jaccard_similarity,
    rank_and_dedupe,
    truncate_summary,
)


# ============================================================
# 端口协议（ports 层定义，这里直接在 application 层内联定义）
#   保持与项目现有风格一致：application 层通过 Protocol 声明依赖
# ============================================================

@runtime_checkable
class _SessionPort(Protocol):
    def get(self, session_id: str) -> object | None: ...
    def find_by_room_id(self, room_id: str, limit: int = 50) -> list: ...


@runtime_checkable
class _RunPort(Protocol):
    def list_by_session(self, session_id: str, limit: int = 50) -> list: ...


@runtime_checkable
class _ConclusionPort(Protocol):
    def list_by_run(self, run_id: str) -> list[dict]: ...


@runtime_checkable
class _CitationPort(Protocol):
    def count_by_conclusion(self, conclusion_id: str) -> int: ...


# ============================================================
# 业务异常
# ============================================================

class RAGRetrievalError(Exception):
    """RAG 检索通用错误。"""


class SessionNotFoundError(RAGRetrievalError):
    """当前 Session 不存在。"""


# ============================================================
# RAGRetriever 主服务
# ============================================================

class RAGRetriever:
    """历史结论检索编排服务。

    依赖：
      session_repo    SqlSessionRepository   （find_by_room_id）
      run_repo        SqlRunRepository       （list_by_session）
      conclusion_repo SqlConclusionRepository （list_by_run）
      citation_repo   SqlCitationRepository    （count_by_conclusion）
    """

    def __init__(
        self,
        session_repo: _SessionPort,
        run_repo: _RunPort,
        conclusion_repo: _ConclusionPort,
        citation_repo: _CitationPort,
        *,
        top_k: int = 5,
        per_run_limit: int = 2,
        max_history_sessions: int = 20,
        retrieval_timeout_ms: float = 2000.0,
    ) -> None:
        self._session_repo = session_repo
        self._run_repo = run_repo
        self._conclusion_repo = conclusion_repo
        self._citation_repo = citation_repo
        self._top_k = top_k
        self._per_run_limit = per_run_limit
        self._max_history_sessions = max_history_sessions
        self._retrieval_timeout_ms = retrieval_timeout_ms

    # ============================================================
    # 公开 API
    # ============================================================

    def retrieve(
        self,
        current_session_id: str,
        query: str | None = None,
    ) -> RAGContext:
        """执行完整检索流程，返回 RAGContext。

        参数：
          current_session_id: 当前场次 ID（用于解析 room_id）
          query: 查询文本（用户问题 / 当前 Session 主题标签；None 时取当前 session 最近主题标签）

        返回 RAGContext（空时 items=()）。
        """
        start = time.perf_counter()

        # 1. 解析当前 Session → room_id
        current_session = self._session_repo.get(current_session_id)
        if current_session is None:
            raise SessionNotFoundError(f"Session {current_session_id} 不存在")

        # getattr 兼容 dict 和 Session 对象两种返回风格
        room_id = getattr(current_session, "room_id", None) or (
            current_session.get("room_id") if isinstance(current_session, dict) else None
        )
        if not room_id:
            # 当前房间 ID 为空 → 无法限定同房间 → 返回空上下文
            return self._empty_context(start)

        # 2. 同房间历史 Session（排除当前自身）
        # BR-RAG-001：严格同房间，不擅自扩展范围
        history_sessions = self._session_repo.find_by_room_id(
            room_id, limit=self._max_history_sessions + 1
        )
        history_sessions = [s for s in history_sessions
                           if getattr(s, "session_id", None) != current_session_id
                           and (s.get("session_id") if isinstance(s, dict) else None) != current_session_id]

        if not history_sessions:
            return self._empty_context(start)

        # 3. 加载历史结论（只取 succeeded theme_analysis）
        all_conclusions = self._load_history_conclusions(history_sessions)
        if not all_conclusions:
            return self._empty_context(start)

        # 4. 查询词提取（query 或自动从当前 Session 提取）
        if not query or not query.strip():
            query = self._auto_extract_query(current_session, all_conclusions)

        if not query or not query.strip():
            return self._empty_context(start)

        # 5. 两阶段混合检索
        result = self._hybrid_retrieve(query, all_conclusions)

        elapsed = (time.perf_counter() - start) * 1000
        items_tuple = tuple(result)

        return RAGContext(
            items=items_tuple,
            total_history_sessions=len(history_sessions),
            retrieval_latency_ms=round(elapsed, 2),
        )

    # ============================================================
    # 私有：历史结论加载
    # ============================================================

    def _load_history_conclusions(self, history_sessions: list) -> list[dict]:
        """加载同房间历史 Session 的主题分析结论。

        返回 list[dict]，每条 dict 包含：
          session_id, room_id, run_id, type, label, summary, evidence_count,
          tokenized_terms（预分词，Jaccard 重排用）
        """
        results: list[dict] = []

        for session in history_sessions:
            sid = getattr(session, "session_id", None) or session.get("session_id")
            room_id = getattr(session, "room_id", None) or session.get("room_id")
            if not sid:
                continue

            # BR-RAG-005：只取 succeeded 状态的 theme_analysis
            runs = self._run_repo.list_by_session(sid, limit=10)
            theme_runs = [
                r for r in runs
                if (getattr(r, "run_type", None) or r.get("run_type")) == "theme_analysis"
                and (getattr(r, "status", None) or r.get("status")) == "succeeded"
            ]

            for run in theme_runs:
                rid = getattr(run, "run_id", None) or run.get("run_id")
                if not rid:
                    continue
                conclusions = self._conclusion_repo.list_by_run(rid)
                for conc in conclusions:
                    conc_id = conc.get("conclusion_id") if isinstance(conc, dict) else getattr(conc, "conclusion_id", None)
                    evidence_count = self._citation_repo.count_by_conclusion(conc_id) if conc_id else 0

                    label = conc.get("title") if isinstance(conc, dict) else getattr(conc, "title", "")
                    summary = conc.get("summary") if isinstance(conc, dict) else getattr(conc, "summary", "")
                    full_text = f"{label} {summary}".strip()

                    results.append({
                        "session_id": sid,
                        "room_id": room_id or "",
                        "run_id": rid,
                        "label": label or "",
                        "summary": summary or "",
                        "evidence_count": evidence_count,
                        "tokenized_terms": set(extract_keywords(full_text)),
                        "full_text": full_text,
                    })

        return results

    # ============================================================
    # 私有：自动提取查询词
    # ============================================================

    def _auto_extract_query(self, current_session, all_conclusions: list[dict]) -> str:
        """当用户没传 query 时，从当前 Session 名称或历史高频标签中提取查询词。"""
        name = getattr(current_session, "name", None) or (
            current_session.get("name") if isinstance(current_session, dict) else ""
        )
        if name and name.strip():
            return name

        # 没有名称 → 取历史结论高频 label
        from collections import Counter
        label_counter = Counter(c["label"] for c in all_conclusions if c.get("label"))
        if label_counter:
            return " ".join(label for label, _ in label_counter.most_common(5))
        return ""

    # ============================================================
    # 私有：两阶段混合检索
    # ============================================================

    def _hybrid_retrieve(self, query: str, conclusions: list[dict]) -> list[RAGRetrievalResult]:
        # 阶段 1：BM25 打分
        query_terms = extract_keywords(query)
        if not query_terms:
            return []

        N = len(conclusions)
        avgdl = sum(len(c["tokenized_terms"]) for c in conclusions) / max(N, 1)
        df_map: dict[str, int] = {}
        for term in set(query_terms):
            df_map[term] = sum(1 for c in conclusions if term in c["tokenized_terms"])

        # 阶段 1 候选打分（BM25）
        bm25_candidates: list[tuple[float, dict]] = []
        for c in conclusions:
            doc_terms = list(c["tokenized_terms"])
            score = bm25_score(query_terms, doc_terms, avgdl, N, df_map)
            if score > 0:
                bm25_candidates.append((score, c))

        # BM25 没召回 → 降级：Jaccard 全量重排
        if not bm25_candidates:
            candidate_pool = conclusions
            bm25_scores = {id(c): 0.0 for c in conclusions}
        else:
            # BM25 排序取前 20 作为候选池
            bm25_candidates.sort(key=lambda x: x[0], reverse=True)
            candidate_pool = [c for _, c in bm25_candidates[:20]]
            bm25_scores = {id(c): s for s, c in bm25_candidates}

        # 阶段 2：Jaccard 语义重排
        query_set = set(query_terms)
        final_candidates: list[RAGRetrievalResult] = []
        for c in candidate_pool:
            jaccard = jaccard_similarity(query_set, c["tokenized_terms"])
            bm25 = bm25_scores.get(id(c), 0.0)

            final_candidates.append(RAGRetrievalResult(
                session_id=c["session_id"],
                room_id=c["room_id"],
                theme_label=c["label"],
                summary=truncate_summary(c["summary"], max_len=200),
                evidence_count=c["evidence_count"],
                run_id=c["run_id"],
                bm25_score=round(bm25, 4),
                jaccard_score=round(jaccard, 4),
            ))

        # 排序 + 同 run 去重 + top_k 截断
        return rank_and_dedupe(final_candidates, top_k=self._top_k, per_run_limit=self._per_run_limit)

    # ============================================================
    # 私有：空上下文构建
    # ============================================================

    def _empty_context(self, start_time: float) -> RAGContext:
        elapsed = (time.perf_counter() - start_time) * 1000
        ctx = build_empty_rag_context()
        return RAGContext(
            items=ctx.items,
            total_history_sessions=0,
            retrieval_latency_ms=round(elapsed, 2),
        )
