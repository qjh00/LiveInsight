"""T2: 关键词与轻量趋势应用服务（编排层，无状态，无模型调用）。

职责：把仓储 + domain.keyword_stats 串成两个端点的业务链路。

与 AnalysisAppService / CompareAppService 的差异：
  - 纯读操作：不创建 run、不写 DB、不冻结快照、不调用模型
  - 结果实时反映数据库当前状态（可接受：关键词/趋势随新增评论自然更新）
  - GET 端点自动放行，无需令牌校验

输入输出：
  - 输入：session_id + 时间范围 + 参数（top_n / keywords / bucket_size）
  - 输出：Pydantic DTO（KeywordsResponse / TrendsResponse）
"""
from __future__ import annotations

from pydantic import BaseModel, Field

from liveinsight.domain.keyword_stats import (
    extract_keywords as _extract_keywords,
    extract_trends as _extract_trends,
)
from liveinsight.domain.session_rules import normalize_alias


# ============================================================
# Pydantic DTO（输出结构）
# ============================================================

class KeywordItem(BaseModel):
    """单个关键词条目。"""
    word: str
    count: int
    coverage: float = Field(ge=0.0, le=1.0)
    related: list[str] = Field(default_factory=list)


class KeywordsResponse(BaseModel):
    """关键词分析响应。"""
    session_id: str
    total_comments: int
    keywords: list[KeywordItem] = Field(default_factory=list)


class TrendBucket(BaseModel):
    """单个时间桶。"""
    bucket_start: float
    total_comments: int
    keyword_counts: dict[str, int] = Field(default_factory=dict)


class TrendsResponse(BaseModel):
    """趋势分析响应。"""
    session_id: str
    bucket_size_seconds: int
    total_buckets: int
    buckets: list[TrendBucket] = Field(default_factory=list)


# ============================================================
# 边界常量
# ============================================================

_MAX_TOP_N = 50           # 关键词返回上限
_MAX_KEYWORDS_IN_TREND = 5  # 趋势查询关键词数量上限
_COMMENT_FETCH_LIMIT = 5000  # 单场取评论上限（复用快照硬约束）


# ============================================================
# 应用服务
# ============================================================

class KeywordsAppService:
    """关键词与轻量趋势应用服务。

    依赖注入：
      - comment_repo: SqlCommentRepository（需提供 fetch_range 方法）
      - session_repo: SqlSessionRepository（需提供 get 方法）

    为什么不冻结快照：
      关键词/趋势是**纯统计**，不是基于 AI 推理的结论。
      如果用户在同一时间范围导入了更多评论，关键词确实应该更新。
      这与"证据校验必须基于快照"的硬约束不冲突。
    """

    def __init__(self, comment_repo, session_repo) -> None:
        self._comment_repo = comment_repo
        self._session_repo = session_repo

    # ----------------------------------------------------------
    # 关键词
    # ----------------------------------------------------------

    def get_keywords(
        self,
        session_id: str,
        from_at: float | None = None,
        to_at: float | None = None,
        top_n: int = 20,
    ) -> KeywordsResponse:
        """获取 Top N 关键词。

        参数：
          - session_id: 场次 ID（真实 ID 或别名）
          - from_at / to_at: 时间范围（左闭右开）；None 表示整场
          - top_n: 返回上限（默认 20，上限 50，≤0 返回空）

        异常：
          - ValueError: session 不存在
        """
        # 1. session 存在性校验（DEV-46 R-46-06：支持真实 ID 或别名）
        session = self._resolve_session(session_id)
        real_sid = session.session_id

        # 2. 取评论（复用 5000 条上限硬约束）
        comments = self._comment_repo.fetch_range(
            session_id=real_sid,
            from_at=from_at,
            to_at=to_at,
            limit=_COMMENT_FETCH_LIMIT,
        )

        # 3. 截断 top_n
        effective_top = min(max(top_n, 0), _MAX_TOP_N)
        if effective_top == 0 or not comments:
            return KeywordsResponse(
                session_id=real_sid,
                total_comments=len(comments),
                keywords=[],
            )

        # 4. 统计
        kw_raw = _extract_keywords(comments, top_n=effective_top)
        keywords = [KeywordItem(**k) for k in kw_raw]

        return KeywordsResponse(
            session_id=real_sid,
            total_comments=len(comments),
            keywords=keywords,
        )

    # ----------------------------------------------------------
    # 趋势
    # ----------------------------------------------------------

    def get_trends(
        self,
        session_id: str,
        from_at: float | None = None,
        to_at: float | None = None,
        keywords: list[str] | None = None,
        bucket_size: int | None = None,
    ) -> TrendsResponse:
        """获取关键词时间趋势。

        参数：
          - session_id: 场次 ID
          - from_at / to_at: 时间范围
          - keywords: 要追踪的关键词列表（上限 5 个）
          - bucket_size: 分桶粒度（秒）；None → 自动计算

        异常：
          - ValueError: session 不存在
        """
        # 1. session 存在性校验（DEV-46 R-46-06：支持真实 ID 或别名）
        session = self._resolve_session(session_id)
        real_sid = session.session_id

        # 2. 截断关键词数量
        kw_list = keywords or []
        effective_kw = kw_list[:_MAX_KEYWORDS_IN_TREND]

        # 3. 取评论
        comments = self._comment_repo.fetch_range(
            session_id=real_sid,
            from_at=from_at,
            to_at=to_at,
            limit=_COMMENT_FETCH_LIMIT,
        )

        # 4. 统计
        if not comments or not effective_kw:
            return TrendsResponse(
                session_id=real_sid,
                bucket_size_seconds=bucket_size or 300,
                total_buckets=0,
                buckets=[],
            )

        result = _extract_trends(
            comments, keywords=effective_kw, bucket_size=bucket_size
        )

        buckets = [TrendBucket(**b) for b in result["buckets"]]

        return TrendsResponse(
            session_id=real_sid,
            bucket_size_seconds=result["bucket_size_seconds"],
            total_buckets=result["total_buckets"],
            buckets=buckets,
        )

    def _resolve_session(self, session_id: str):
        """按真实 ID 或别名解析场次；均不存在抛 ValueError（与旧口径一致）。"""
        ref = (session_id or "").strip()
        session = self._session_repo.get(ref) if ref else None
        if session is None and ref:
            norm = normalize_alias(ref)
            if norm:
                get_by_alias = getattr(self._session_repo, "get_by_alias", None)
                candidate = get_by_alias(norm) if get_by_alias is not None else None
                # 防测试替身/异常实现误命中：必须是真的别名会话对象
                cid = getattr(candidate, "session_id", None)
                calias = getattr(candidate, "alias", None)
                if (
                    candidate is not None
                    and isinstance(cid, str)
                    and isinstance(calias, str)
                    and normalize_alias(calias) == norm
                ):
                    session = candidate
        if session is None:
            raise ValueError(f"场次不存在: {session_id}")
        return session
