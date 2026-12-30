"""RadarService：实时雷达轮询编排（FR-RT-001）。

职责：编排「取窗口内评论 → 热词提取（纯本地）→ 可选 LLM 情绪总结 → 落库」的完整流程。

设计原则：
  - BR-RT-001：仅 Session collecting 状态可执行（调用方需确认）
  - BR-RT-003：热词纯本地零成本（复用 domain.radar_stats）
  - BR-RT-004：情绪总结默认关闭，显式开启才调 LLM（控制成本）
  - BR-RT-005：雷达快照只读，不支持单条更新/删除
  - EXC-RT-003：LLM 调用失败不阻塞热词落库，llm_error 字段记录原因

依赖注入（构造时传入，便于测试替换）：
  - radar_repo: SqlRadarSnapshotRepository（落库）
  - session_repo: SqlSessionRepository（查 Session 是否存在）
  - comment_repo: SqlCommentRepository（查窗口内评论）
  - collection_app: CollectionAppService（查 Session 采集状态）
  - model_gateway: ModelGateway（可选，LLM 调用）
  - prompt_loader: PromptLoader（可选，情绪总结 prompt 加载）
"""
from __future__ import annotations

import json
import time
from typing import Any

from liveinsight.domain.radar_stats import extract_sliding_hotwords
from liveinsight.application.sentiment import SessionInsightSchema


# 情绪总结 prompt_id（复用 SentimentInsightService 的同一 prompt）
_PROMPT_ID = "session_insight"


class RadarService:
    def __init__(
        self,
        *,
        radar_repo: Any,
        session_repo: Any,
        comment_repo: Any,
        collection_app: Any | None = None,
        model_gateway: Any | None = None,
        prompt_loader: Any | None = None,
    ) -> None:
        self._radar = radar_repo
        self._session = session_repo
        self._comment = comment_repo
        self._collection = collection_app
        self._gw = model_gateway
        self._pl = prompt_loader

        # 运行状态：{session_id: {"window_seconds": int, "llm_enabled": bool, ...}}
        # 仅记录元信息，后台线程由 API 层管理
        self._active: dict[str, dict] = {}

    # ================================================================== 生命周期

    def start_radar(
        self,
        session_id: str,
        *,
        window_seconds: int = 300,
        llm_enabled: bool = False,
    ) -> dict:
        """开启某 Session 的雷达（记录状态；后台轮询由 API 层负责）。"""
        # 基本校验：Session 存在
        session = self._session.get(session_id)
        if session is None:
            raise ValueError(f"SESSION_NOT_FOUND: {session_id}")

        self._active[session_id] = {
            "window_seconds": window_seconds,
            "llm_enabled": llm_enabled,
            "started_at": time.time(),
        }
        return self._active[session_id]

    def stop_radar(self, session_id: str) -> None:
        """停止雷达（清理运行状态；快照保留供查看）。"""
        self._active.pop(session_id, None)

    def is_active(self, session_id: str) -> bool:
        """某 Session 雷达是否运行中。"""
        return session_id in self._active

    def cleanup_session(self, session_id: str) -> int:
        """Session 删除时调用：停雷达 + 级联清理快照（BR-RT-005）。"""
        self.stop_radar(session_id)
        return self._radar.delete_by_session(session_id)

    # ================================================================== 核心：单次轮询

    def poll_once(
        self,
        session_id: str,
        *,
        window_seconds: int = 300,
        llm_enabled: bool = False,
        session_is_collecting: bool = True,
    ) -> dict | None:
        """执行一次完整轮询（供后台线程或手动调用）。

        返回：本次快照数据（含 hotwords + 可选 sentiment）；
        如果 Session 非 collecting 状态或评论不足，返回 None / 简化结果。
        """
        # 前置校验：Session 存在
        session = self._session.get(session_id)
        if session is None:
            return None

        # BR-RT-001：非 collecting 状态拒绝
        if not session_is_collecting:
            return None

        now = time.time()
        window_start = now - window_seconds
        window_end = now

        # Step 1: 取窗口内评论
        comments = self._fetch_window_comments(session_id, window_start, window_end)
        comment_count = len(comments)

        # Step 2: 热词提取（纯本地）
        hotword_result = extract_sliding_hotwords(
            comments,
            window_start=window_start,
            window_end=window_end,
            top_n=15,
            max_comments_to_process=500,
        )
        hotwords = hotword_result["hotwords"]

        # Step 3: 可选 LLM 情绪总结（BR-RT-004 默认关闭）
        sentiment_score = None
        sentiment_label = None
        sentiment_summary = None
        llm_error = None

        if llm_enabled and self._gw is not None and self._pl is not None and comment_count > 0:
            try:
                sentiment_score, sentiment_label, sentiment_summary = (
                    self._call_llm_sentiment(comments, limit=50)
                )
            except Exception as e:
                llm_error = f"llm_call_error: {e}"

        # Step 4: 落库（radar_repo.create 内部已做 UNIQUE 幂等）
        snap_data = {
            "session_id": session_id,
            "window_start": hotword_result["window_start"],
            "window_end": hotword_result["window_end"],
            "comment_count": comment_count,
            "hotwords_json": json.dumps(hotwords, ensure_ascii=False),
            "sentiment_score": sentiment_score,
            "sentiment_label": sentiment_label,
            "sentiment_summary": sentiment_summary,
            "llm_error": llm_error,
        }
        self._radar.create(snap_data)

        return {
            "window_start": hotword_result["window_start"],
            "window_end": hotword_result["window_end"],
            "comment_count": comment_count,
            "truncated": hotword_result["truncated"],
            "hotwords": hotwords,
            "sentiment_score": sentiment_score,
            "sentiment_label": sentiment_label,
            "sentiment_summary": sentiment_summary,
            "llm_error": llm_error,
        }

    # ================================================================== 子步骤

    def _fetch_window_comments(
        self, session_id: str, window_start: float, window_end: float, limit: int = 500
    ) -> list[dict]:
        """从 comments 表取窗口内评论（occurred_at ∈ [window_start, window_end)）。"""
        try:
            rows = self._comment.fetch_range(session_id, window_start, window_end, limit=limit)
        except TypeError:
            # 部分 repo 签名不支持 limit 参数
            rows = self._comment.fetch_range(session_id, window_start, window_end)[:limit]
        return list(rows)

    def _call_llm_sentiment(
        self, comments: list[dict], *, limit: int = 50
    ) -> tuple[float | None, str | None, str | None]:
        """调 LLM 做情绪总结（简化版：只返回 score/label/summary，不含 highlights）。

        与 SentimentInsightService._summarize_via_llm 共用同一 prompt + Schema，
        但截断到更少评论（50条 vs 200条），控制 token 开销（AI-RT-001）。
        """
        # 截断：取最新 limit 条 + 前 4000 字符
        truncated = comments[-limit:] if len(comments) > limit else comments
        comments_text = "\n".join(
            f"[#{i}] {c.get('author_name_masked') or c.get('author_name', '?')}: {c.get('content', '')}"
            for i, c in enumerate(truncated, 1)
        )
        if len(comments_text) > 4000:
            comments_text = comments_text[:4000] + "\n...(truncated)"

        # 加载 prompt
        try:
            entry = self._pl.load(_PROMPT_ID)
            prompt_text = (entry.content or "").replace("{comments}", comments_text)
        except Exception as e:
            raise RuntimeError(f"prompt_load_error: {e}") from e

        # 调 LLM
        result = self._gw.call_structured(prompt_text, SessionInsightSchema,
                                          prompt_id=_PROMPT_ID, prompt_version=str(entry.version))

        if not result.success or result.parsed is None:
            raise RuntimeError(getattr(result, "error", "empty_response"))

        p = result.parsed
        return p.sentiment_score, p.sentiment_label, p.summary
