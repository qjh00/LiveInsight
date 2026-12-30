"""T2: KeywordsAppService 单元测试（mock 仓储 + 真实 domain 函数）。

覆盖：成功路径、session 不存在、空评论、参数边界、关键词数量上限。
"""
from __future__ import annotations

import time
from unittest.mock import MagicMock

import pytest

from liveinsight.application.keywords import (
    KeywordsAppService,
    KeywordsResponse,
    TrendsResponse,
)


# ============================================================
# fixtures
# ============================================================

def _fake_session(session_id: str = "ses_demo01abcdef"):
    """伪造 session 对象（只需 .session_id 属性）。"""
    s = MagicMock()
    s.session_id = session_id
    return s


def _fake_comments(n: int, prefix: str = "连衣裙好看", base_ts: float = 1_700_000_000.0):
    """伪造评论 dict 列表。"""
    return [
        {"content": f"{prefix}_{i}", "occurred_at": base_ts + i * 60}
        for i in range(n)
    ]


@pytest.fixture()
def comment_repo():
    return MagicMock()


@pytest.fixture()
def session_repo():
    return MagicMock()


@pytest.fixture()
def svc(comment_repo, session_repo):
    return KeywordsAppService(
        comment_repo=comment_repo,
        session_repo=session_repo,
    )


# ============================================================
# get_keywords
# ============================================================

class TestGetKeywords:
    def test_success(self, svc, comment_repo, session_repo):
        session_repo.get.return_value = _fake_session()
        comment_repo.fetch_range.return_value = _fake_comments(
            20, prefix="连衣裙好看"
        )

        resp = svc.get_keywords(
            session_id="ses_demo01abcdef",
            from_at=None,
            to_at=None,
            top_n=10,
        )

        assert isinstance(resp, KeywordsResponse)
        assert resp.session_id == "ses_demo01abcdef"
        assert resp.total_comments == 20
        assert len(resp.keywords) <= 10
        assert comment_repo.fetch_range.called

    def test_session_not_found(self, svc, session_repo):
        session_repo.get.return_value = None

        with pytest.raises(ValueError, match="场次不存在"):
            svc.get_keywords(
                session_id="ses_nonexist01abc",
                from_at=None, to_at=None, top_n=10,
            )

    def test_empty_range(self, svc, comment_repo, session_repo):
        session_repo.get.return_value = _fake_session()
        comment_repo.fetch_range.return_value = []

        resp = svc.get_keywords(
            session_id="ses_demo01abcdef",
            from_at=1_700_000_000.0,
            to_at=1_700_000_060.0,
        )

        assert resp.total_comments == 0
        assert resp.keywords == []

    def test_top_n_truncated(self, svc, comment_repo, session_repo):
        """top_n > 50 时截断到 50。"""
        session_repo.get.return_value = _fake_session()
        comment_repo.fetch_range.return_value = _fake_comments(200)

        resp = svc.get_keywords(
            session_id="ses_demo01abcdef",
            top_n=100,  # 请求 100，上限 50
        )

        assert len(resp.keywords) <= 50

    def test_top_n_zero(self, svc, comment_repo, session_repo):
        session_repo.get.return_value = _fake_session()
        comment_repo.fetch_range.return_value = _fake_comments(50)

        resp = svc.get_keywords(
            session_id="ses_demo01abcdef",
            top_n=0,
        )

        assert resp.keywords == []


# ============================================================
# get_trends
# ============================================================

class TestGetTrends:
    def test_success(self, svc, comment_repo, session_repo):
        session_repo.get.return_value = _fake_session()
        comment_repo.fetch_range.return_value = _fake_comments(
            50, prefix="连衣裙多少钱"
        )

        resp = svc.get_trends(
            session_id="ses_demo01abcdef",
            from_at=None,
            to_at=None,
            keywords=["连衣裙", "发货"],
        )

        assert isinstance(resp, TrendsResponse)
        assert resp.session_id == "ses_demo01abcdef"
        assert resp.total_buckets >= 1
        assert resp.bucket_size_seconds > 0
        assert len(resp.buckets) >= 1

    def test_session_not_found(self, svc, session_repo):
        session_repo.get.return_value = None

        with pytest.raises(ValueError, match="场次不存在"):
            svc.get_trends(
                session_id="ses_nonexist01abc",
                keywords=["连衣裙"],
            )

    def test_empty_keywords(self, svc, comment_repo, session_repo):
        session_repo.get.return_value = _fake_session()
        comment_repo.fetch_range.return_value = _fake_comments(10)

        resp = svc.get_trends(
            session_id="ses_demo01abcdef",
            keywords=[],
        )

        assert resp.buckets == []
        assert resp.total_buckets == 0

    def test_keywords_truncated(self, svc, comment_repo, session_repo):
        """关键词超过 5 个时截断。"""
        session_repo.get.return_value = _fake_session()
        comment_repo.fetch_range.return_value = _fake_comments(100)

        kw = [f"词{i}" for i in range(20)]
        resp = svc.get_trends(
            session_id="ses_demo01abcdef",
            keywords=kw,
        )
        # 服务层应截断关键词到 5 个
        if resp.buckets:
            first_bucket = resp.buckets[0]
            assert len(first_bucket.keyword_counts) <= 5

    def test_bucket_size_override(self, svc, comment_repo, session_repo):
        session_repo.get.return_value = _fake_session()
        comment_repo.fetch_range.return_value = _fake_comments(
            20, base_ts=1_700_000_000.0
        )

        resp = svc.get_trends(
            session_id="ses_demo01abcdef",
            keywords=["连衣裙"],
            bucket_size=600,  # 显式指定 10 分钟桶
        )

        assert resp.bucket_size_seconds == 600

    def test_empty_comments(self, svc, comment_repo, session_repo):
        session_repo.get.return_value = _fake_session()
        comment_repo.fetch_range.return_value = []

        resp = svc.get_trends(
            session_id="ses_demo01abcdef",
            keywords=["连衣裙"],
        )

        assert resp.buckets == []
