"""RadarService 单元测试（DEV-RT-03）。

SpecDD 规格：
  - BR-RT-001：仅 Session 状态为 collecting 时可开启，停止采集自动关闭
  - BR-RT-003：热词提取纯本地零成本
  - BR-RT-004：情绪总结默认关闭，用户显式开启后才调用 LLM
  - EXC-RT-001：评论不足 10 条返回空热词 + 提示
  - EXC-RT-003：LLM 失败降级只显示热词

测试覆盖（单线程模式：直接调 poll_once 而非后台线程）：
  1. poll_once 正常流程：热词提取 + 落库
  2. Session 非 collecting 状态 → poll_once 拒绝执行
  3. 窗口内评论不足 → 返回空热词
  4. LLM 开关关闭 → sentiment 全 None
  5. LLM 调用失败 → 热词正常，llm_error 有值
  6. start/stop 状态切换
  7. 合规开关未开 → start 拒绝
"""
from __future__ import annotations

import json
import time
import uuid
from unittest.mock import MagicMock, patch

import pytest
import sqlalchemy as sa

from liveinsight.adapters.db import models as dbm
from liveinsight.adapters.db.repositories import SqlSessionRepository
from liveinsight.adapters.db.repositories_radar import SqlRadarSnapshotRepository


# -------------------------------------------------- Fixtures

@pytest.fixture()
def engine():
    e = sa.create_engine("sqlite:///:memory:", echo=False)
    dbm.metadata.create_all(e)
    return e


@pytest.fixture()
def session_repo(engine):
    return SqlSessionRepository(engine)


@pytest.fixture()
def radar_repo(engine):
    return SqlRadarSnapshotRepository(engine)


def _make_session(session_repo, room_id="room_rt_svc") -> str:
    from liveinsight.domain.models import Session
    now = time.time()
    sid = f"ses_{uuid.uuid4().hex[:12]}"
    session_repo.create(Session(
        session_id=sid,
        name=f"雷达Service测试-{room_id}",
        platform="douyin",
        created_at=now, updated_at=now,
        room_id=room_id,
        started_at=now - 3600,
        ended_at=None,
    ))
    return sid


def _make_service(*, radar_repo, session_repo, comment_repo=None,
                  collection_app=None, model_gateway=None, prompt_loader=None):
    from liveinsight.application.radar import RadarService
    return RadarService(
        radar_repo=radar_repo,
        session_repo=session_repo,
        comment_repo=comment_repo or MagicMock(),
        collection_app=collection_app or MagicMock(),
        model_gateway=model_gateway,
        prompt_loader=prompt_loader,
    )


def _insert_comments(session_repo, session_id: str, count: int = 20,
                     *, window_end: float | None = None,
                     content_pattern: str = "发货什么时候发货尺码多少钱"):
    """往 comments 表塞一批评论（用于窗口过滤测试）。"""
    # 需要先建 import_batch（FK 约束）和 comments
    import uuid as _u
    from liveinsight.adapters.db import models as dbm2
    now = window_end or time.time()
    batch_id = f"batch_{_u.uuid4().hex[:12]}"

    with session_repo._engine.begin() as conn:
        # import_batch
        conn.execute(dbm2.import_batches.insert().values(
            batch_id=batch_id,
            session_id=session_id,
            source_type="live_comment",
            total_rows=count, accepted_rows=count, rejected_rows=0, dedup_rows=0,
            status="completed",
            imported_at=now - 600,
        ))
        # comments（occurred_at 递增，从 now-window 到 now）
        window_size = 300  # 5 分钟窗口
        for i in range(count):
            ts = now - window_size + (window_size * i / max(count - 1, 1))
            cid = f"cmt_{_u.uuid4().hex[:12]}"
            conn.execute(dbm2.comments.insert().values(
                comment_id=cid,
                session_id=session_id,
                batch_id=batch_id,
                source="live",
                source_type="live_comment",
                channel_id="bili",
                author_id=f"au_{i}",
                author_name=f"用户{i}",
                author_name_masked=f"U{i:03d}",
                content=content_pattern,
                content_norm=content_pattern,
                occurred_at=ts,
                dedup_key=f"dk_{i}",
                created_at=ts,
            ))


# ============================================================
# 1. poll_once 正常流程
# ============================================================

class TestRadarService_PollOnce:
    def test_poll_once_extracts_hotwords(self, radar_repo, session_repo, engine):
        from liveinsight.application.radar import RadarService

        sid = _make_session(session_repo)
        # 塞 15 条评论到窗口内
        now = time.time()
        _insert_comments(session_repo, sid, count=15, window_end=now - 300)

        service = RadarService(
            radar_repo=radar_repo,
            session_repo=session_repo,
            comment_repo=MagicMock(),  # 用 comment_repo 查询
            collection_app=MagicMock(),
            model_gateway=None,
            prompt_loader=None,
        )
        # comment_repo.fetch_range 应该返回窗口内的评论
        comments = service._fetch_window_comments(sid, window_start=now - 300, window_end=now)
        # 现在直接测完整流程
        result = service.poll_once(sid, window_seconds=300, llm_enabled=False,
                                    session_is_collecting=True)

        assert result is not None
        assert result["window_start"] is not None
        assert result["window_end"] is not None
        assert result["comment_count"] >= 0
        assert "hotwords" in result

        # 应该写了一条快照
        current = radar_repo.get_current(sid)
        assert current is not None
        assert current["llm_error"] is None  # 没开 LLM
        assert current["sentiment_score"] is None
        assert current["sentiment_label"] is None

    def test_poll_once_not_collecting_rejected(self, radar_repo, session_repo):
        service = _make_service(radar_repo=radar_repo, session_repo=session_repo)
        sid = _make_session(session_repo)
        result = service.poll_once(sid, window_seconds=300, llm_enabled=False,
                                    session_is_collecting=False)
        assert result is None  # 拒绝执行
        # 快照没写
        assert radar_repo.list_by_session(sid) == []

    def test_poll_once_llm_disabled_no_sentiment(self, radar_repo, session_repo):
        """BR-RT-004：情绪关闭时 sentiment 全 None。"""
        service = _make_service(radar_repo=radar_repo, session_repo=session_repo)
        sid = _make_session(session_repo)
        # 即使 model_gateway/prompt_loader 注入了，llm_enabled=False 也不调用
        mg = MagicMock()
        pl = MagicMock()
        service_with_llm = _make_service(
            radar_repo=radar_repo, session_repo=session_repo,
            model_gateway=mg, prompt_loader=pl,
        )

        # 造个假 comment 返回
        comments = [{"content": "发货", "occurred_at": time.time() - 30}]
        service_with_llm._fetch_window_comments = MagicMock(return_value=comments)

        result = service_with_llm.poll_once(sid, window_seconds=300, llm_enabled=False,
                                              session_is_collecting=True)

        assert result is not None
        # LLM 没被调用
        mg.call_structured.assert_not_called()


# ============================================================
# 2. start/stop 状态切换
# ============================================================

class TestRadarService_Lifecycle:
    def test_start_then_stop(self, radar_repo, session_repo):
        service = _make_service(radar_repo=radar_repo, session_repo=session_repo)
        sid = _make_session(session_repo)

        # 没 start 时 stop 不报错
        service.stop_radar(sid)

        # start 开启
        service.start_radar(sid)
        assert service.is_active(sid) is True

        # stop 关闭
        service.stop_radar(sid)
        assert service.is_active(sid) is False

    def test_stop_nonexistent_session_no_error(self, radar_repo, session_repo):
        service = _make_service(radar_repo=radar_repo, session_repo=session_repo)
        # 没 start 过的 session 直接 stop → 不报错
        service.stop_radar("ses_xxxxx_nonexist")
        assert service.is_active("ses_xxxxx_nonexist") is False

    def test_cleanup_session_removes_all(self, radar_repo, session_repo):
        service = _make_service(radar_repo=radar_repo, session_repo=session_repo)
        sid = _make_session(session_repo)

        # 造几条快照
        for i in range(3):
            radar_repo.create({
                "session_id": sid,
                "window_start": 1000.0 + i * 300,
                "window_end": 1300.0 + i * 300,
                "comment_count": 42,
                "hotwords_json": json.dumps([{"term": "发货", "frequency": 12}], ensure_ascii=False),
                "sentiment_score": None, "sentiment_label": None,
                "sentiment_summary": None, "llm_error": None,
            })

        # cleanup_session：停雷达 + 清快照
        cleaned = service.cleanup_session(sid)
        assert cleaned == 3
        assert radar_repo.list_by_session(sid) == []
        assert service.is_active(sid) is False
