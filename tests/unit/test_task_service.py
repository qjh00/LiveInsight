"""DEV-29 REQ-29-01：TaskService 任务服务单元测试（规格 §六，先红后绿）。

真实 Sql 仓储（临时文件 SQLite）+ 桩业务服务（Stub）：
只测任务服务门面逻辑——渠道事件去重、channel_tasks 记账、执行分发。
业务分析链路本身已被既有 664 用例覆盖，不在此重复。

注：规格 §六 的 test_get_task_items_and_reply 提升到集成层
（tests/integration/test_tasks_api.py）用全栈假模型覆盖，级别只升不降。
"""
from __future__ import annotations

import time
from types import SimpleNamespace

import logging

import pytest

from liveinsight.application.task_service import ChannelRef, TaskService

from tests.conftest import make_settings


# ============================================================
# 桩业务服务（只记录调用，不跑分析）
# ============================================================


class StubAnalysisApp:
    def __init__(self, run_repo) -> None:
        self._run_repo = run_repo
        self.submitted: list[str] = []
        self.executed: list[str] = []

    def submit_theme_analysis(self, session_id, from_at, to_at, request_id=None):
        from liveinsight.domain.models import Run
        from liveinsight.domain.run_state import make_run_id

        rid = make_run_id()
        self._run_repo.create(Run(
            run_id=rid, session_id=session_id, run_type="theme_analysis",
            status="queued", started_at=time.time(),
            from_at=from_at, to_at=to_at, request_id=request_id,
        ))
        self.submitted.append(rid)
        return rid

    def execute_run(self, run_id):
        self.executed.append(run_id)
        # 与真实执行一致：完成后运行进入终态（供幂等跳过断言）
        self._run_repo.update_status(run_id, "succeeded")

    def mark_run_failed(self, run_id, detail):
        pass


class StubQAApp:
    def __init__(self, run_repo) -> None:
        self._run_repo = run_repo
        self.executed: list[tuple] = []
        self.turn_no = 0

    def submit_qa(self, session_id, from_at, to_at, question, request_id=None):
        from liveinsight.domain.models import Run
        from liveinsight.domain.run_state import make_run_id

        rid = make_run_id()
        self.turn_no += 1
        self._run_repo.create(Run(
            run_id=rid, session_id=session_id, run_type="qa",
            status="queued", started_at=time.time(),
            from_at=from_at, to_at=to_at, request_id=request_id,
            thread_id="thr_stub0000001", turn_no=self.turn_no, question=question,
        ))
        return rid

    def execute_run(self, run_id, question=None):
        self.executed.append((run_id, question))
        # 与真实执行一致：完成后运行进入终态（供幂等跳过断言）
        self._run_repo.update_status(run_id, "succeeded")

    def mark_run_failed(self, run_id, detail):
        pass


# ============================================================
# 环境装配
# ============================================================


@pytest.fixture
def env(tmp_path):
    from liveinsight.adapters.db.channel_task_repository import (
        SqlChannelTaskRepository,
    )
    from liveinsight.adapters.db.engine import create_engine
    from liveinsight.adapters.db.models import metadata
    from liveinsight.adapters.db.repositories import (
        SqlCitationRepository,
        SqlConclusionRepository,
        SqlRunRepository,
        SqlSessionRepository,
    )
    from liveinsight.application.task_service import ChannelRef, TaskService
    from liveinsight.domain.models import Session

    settings = make_settings(tmp_path)
    # 生产路径由启动就绪检查建目录；单测直建引擎需自备 data/ 父目录
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    engine = create_engine(settings)
    metadata.create_all(bind=engine)

    run_repo = SqlRunRepository(engine)
    chan_repo = SqlChannelTaskRepository(engine)
    sess_repo = SqlSessionRepository(engine)
    now = time.time()
    sess_repo.create(Session(
        session_id="ses_unit_001", name="单测场次", platform="douyin",
        created_at=now, updated_at=now, alias="d12",
    ))

    analysis_app = StubAnalysisApp(run_repo)
    qa_app = StubQAApp(run_repo)
    svc = TaskService(
        run_repo=run_repo,
        conclusion_repo=SqlConclusionRepository(engine),
        citation_repo=SqlCitationRepository(engine),
        channel_task_repo=chan_repo,
        analysis_app=analysis_app,
        qa_app=qa_app,
        session_repo=sess_repo,
    )
    return SimpleNamespace(
        svc=svc, run_repo=run_repo, chan_repo=chan_repo,
        analysis_app=analysis_app, qa_app=qa_app, ChannelRef=ChannelRef,
    )


# ============================================================
# 用例
# ============================================================


def test_submit_theme_resolves_alias_to_session_id(env):
    """REQ-30-01：任务提交统一解析——别名引用归一（大小写不敏感）为真实 session_id 再提交。"""
    ack = env.svc.submit_theme_task(session_id="D12", from_at=None, to_at=None)
    run = env.run_repo.get(ack.task_id)
    assert run.session_id == "ses_unit_001", "落库必须是真实 session_id，不是别名"


def test_submit_qa_resolves_alias(env):
    ack = env.svc.submit_qa_task(
        session_id=" d12 ", from_at=None, to_at=None, question="观众关心什么？"
    )
    run = env.run_repo.get(ack.task_id)
    assert run.session_id == "ses_unit_001"


def test_submit_unknown_ref_raises_session_not_found(env):
    from liveinsight.application.sessions import SessionNotFoundError

    with pytest.raises(SessionNotFoundError):
        env.svc.submit_theme_task(session_id="不存在的别名", from_at=None, to_at=None)


# ============================================================
# DEV-31 T6：提交回执线程字段 + 任务视图快照缺失降级判据
# ============================================================


class TestTaskThreadInfo:
    def test_submit_qa_ack_carries_thread_fields(self, env):
        """QA 提交回执附带 turn_no/thread_continued（IM 回执文案标注用）。"""
        ack1 = env.svc.submit_qa_task(
            session_id="ses_unit_001", from_at=None, to_at=None, question="问题一",
        )
        assert ack1.turn_no == 1 and ack1.thread_continued is False

        ack2 = env.svc.submit_qa_task(
            session_id="ses_unit_001", from_at=None, to_at=None, question="问题二",
        )
        assert ack2.turn_no == 2 and ack2.thread_continued is True

    def test_get_task_marks_snapshot_degraded(self, env):
        """判据（§四）：追问 run 的 snapshot_id ≠ 线程首轮快照 ID → snapshot_degraded。"""
        from liveinsight.domain.models import Run

        now = time.time()
        for run_id, turn_no, snap in (
            ("run_t1", 1, "snap_a"),
            ("run_t2", 2, "snap_b"),
            ("run_t3", 3, "snap_a"),
        ):
            env.run_repo.create(Run(
                run_id=run_id, session_id="ses_unit_001", run_type="qa",
                status="succeeded", started_at=now,
                thread_id="thr_x", turn_no=turn_no, snapshot_id=snap,
            ))

        t2 = env.svc.get_task("run_t2")
        assert t2["thread"]["snapshot_degraded"] is True
        assert t2["thread"]["turn_no"] == 2
        assert t2["thread"]["thread_continued"] is True

        t3 = env.svc.get_task("run_t3")
        assert t3["thread"]["snapshot_degraded"] is False, "复用首轮快照不判降级"
        assert t3["thread"]["thread_continued"] is True


# ============================================================
# 任务流水（DEV-29 S5 REQ-29-05）：每任务四条记录
# ============================================================


def _task_events(caplog):
    return [r for r in caplog.records if r.name == "liveinsight.task"]


class TestTaskEvents:
    def test_task_four_events_in_order(self, env, caplog):
        """提交→执行→回复：task_submitted / task_started / task_finished / task_replied 顺序齐全。"""
        caplog.set_level(logging.INFO, logger="liveinsight.task")
        ack = env.svc.submit_theme_task(
            session_id="ses_unit_001", from_at=None, to_at=None,
            channel=ChannelRef(platform="feishu", event_id="ev1", chat_id="oc1", user_id="ou1"),
        )
        env.svc.execute_task(ack.task_id)
        env.svc.mark_reply(ack.task_id, True)
        records = _task_events(caplog)
        events = [r.message.split()[0] for r in records]
        assert events == ["task_submitted", "task_started", "task_finished", "task_replied"]
        assert all(ack.task_id in r.message for r in records)
        assert all(getattr(r, "task_id", None) == ack.task_id for r in records)

    def test_task_events_never_log_message_body(self, env, caplog):
        """日志纪律：任务流水不得记录问题/评论原文。"""
        caplog.set_level(logging.INFO, logger="liveinsight.task")
        question = "观众最关心尺码吗？XX机密问题原文XX"
        ack = env.svc.submit_qa_task(
            session_id="ses_unit_001", from_at=None, to_at=None, question=question,
        )
        env.svc.execute_task(ack.task_id, question=question)
        env.svc.mark_reply(ack.task_id, True)
        assert len(_task_events(caplog)) >= 3
        assert not any("机密问题原文" in r.message for r in _task_events(caplog))

    def test_reply_failed_emits_failed_event(self, env, caplog):
        """受控回复失败：send 抛异常 → 第四条为 task_reply_failed。"""
        caplog.set_level(logging.INFO, logger="liveinsight.task")
        ack = env.svc.submit_theme_task(
            session_id="ses_unit_001", from_at=None, to_at=None,
            channel=ChannelRef(platform="feishu", event_id="ev2", chat_id="oc1", user_id="ou1"),
        )
        env.svc.execute_task(ack.task_id)
        env.svc.mark_reply(ack.task_id, False, error_masked="send failed")
        events = [r.message.split()[0] for r in _task_events(caplog)]
        assert events[-1] == "task_reply_failed"

    def test_http_task_reply_skipped(self, env, caplog):
        """HTTP 直提（无渠道回复位置）：第四条记 task_reply_skipped，恒四条。"""
        caplog.set_level(logging.INFO, logger="liveinsight.task")
        ack = env.svc.submit_theme_task(session_id="ses_unit_001", from_at=None, to_at=None)
        env.svc.execute_task(ack.task_id)
        events = [r.message.split()[0] for r in _task_events(caplog)]
        assert events == ["task_submitted", "task_started", "task_finished", "task_reply_skipped"]

    def test_dedup_resubmission_does_not_duplicate_execute_events(self, env, caplog):
        """同一渠道事件重复提交：dedup 受理留痕一条 submitted，终态任务幂等跳过不重复记流水。"""
        caplog.set_level(logging.INFO, logger="liveinsight.task")
        ch = ChannelRef(platform="feishu", event_id="ev3", chat_id="oc1", user_id="ou1")
        ack1 = env.svc.submit_theme_task(session_id="ses_unit_001", from_at=None, to_at=None, channel=ch)
        env.svc.execute_task(ack1.task_id)
        env.svc.mark_reply(ack1.task_id, True)
        ack2 = env.svc.submit_theme_task(session_id="ses_unit_001", from_at=None, to_at=None, channel=ch)
        assert ack2.task_id == ack1.task_id and ack2.deduplicated
        env.svc.execute_task(ack2.task_id)  # 终态幂等：不再记 started/finished
        events = [r.message.split()[0] for r in _task_events(caplog)]
        assert events == [
            "task_submitted", "task_started", "task_finished", "task_replied", "task_submitted",
        ]


def test_submit_theme_records_channel_task(env):
    """带 channel 提交 theme：channel_tasks 落库（事件/回复位置/关联任务）。"""
    ch = env.ChannelRef(
        platform="lark", event_id="evt_001", chat_id="oc_001", user_id="ou_001",
    )
    ack = env.svc.submit_theme_task(
        session_id="ses_unit_001", from_at=None, to_at=None, channel=ch,
    )
    assert ack.task_id == env.analysis_app.submitted[0]
    assert ack.status == "queued"
    assert ack.deduplicated is False

    ct = env.chan_repo.get_by_event("lark", "evt_001")
    assert ct is not None, "channel_tasks 应落库"
    assert ct["run_id"] == ack.task_id
    assert ct["chat_id"] == "oc_001" and ct["user_id"] == "ou_001"
    assert ct["reply_status"] == "pending"


def test_duplicate_event_deduplicated(env):
    """同 (platform, event_id) 重复提交：复用同一任务，deduplicated=True，不重复建 run。"""
    ch = env.ChannelRef(
        platform="lark", event_id="evt_dup", chat_id="oc_001", user_id="ou_001",
    )
    ack1 = env.svc.submit_theme_task(
        session_id="ses_unit_001", from_at=None, to_at=None, channel=ch,
    )
    ack2 = env.svc.submit_theme_task(
        session_id="ses_unit_001", from_at=None, to_at=None, channel=ch,
    )
    assert ack2.task_id == ack1.task_id
    assert ack1.deduplicated is False
    assert ack2.deduplicated is True
    runs = env.run_repo.list_by_session("ses_unit_001")
    assert len(runs) == 1, f"重放事件不得新建 run，实际 {len(runs)} 条"


def test_execute_dispatches_by_run_type(env):
    """执行分发：theme → AnalysisAppService；qa → QAAppService（缺 question 拒绝）。"""
    ack_t = env.svc.submit_theme_task(
        session_id="ses_unit_001", from_at=None, to_at=None,
        channel=env.ChannelRef("lark", "evt_t", "oc", "ou"),
    )
    env.svc.execute_task(ack_t.task_id)
    assert env.analysis_app.executed == [ack_t.task_id]

    ack_q = env.svc.submit_qa_task(
        session_id="ses_unit_001", from_at=None, to_at=None,
        question="观众抱怨什么？",
        channel=env.ChannelRef("lark", "evt_q", "oc", "ou"),
    )
    with pytest.raises(ValueError):
        env.svc.execute_task(ack_q.task_id)  # qa 缺 question → 拒绝
    env.svc.execute_task(ack_q.task_id, question="观众抱怨什么？")
    assert env.qa_app.executed == [(ack_q.task_id, "观众抱怨什么？")]
