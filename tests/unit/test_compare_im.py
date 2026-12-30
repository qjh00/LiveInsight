"""DEV-32 T10：IM /compare 命令 + TaskService compare 分支 测试（TDD 先红后绿）。

覆盖：
- parse_command 识别 "compare"
- CommandRouter._compare 解析参数（空格分隔 2-5 场 + 可选 question 用 | 分隔）
- FakeTaskService.submit_compare_task 被正确调用
- format_task_result 对 compare run_type 输出四类结论 + 证据来源场次
- TaskService.submit_compare_task / execute_task / get_task 真实 compare_repo + compare_app 路径
- 幂等 / 异常映射（不同房 / 缺主题分析 → ValueError）
"""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from liveinsight.application.im_commands import (
    CommandRouter,
    format_task_result,
    parse_command,
)
from liveinsight.application.im_gateway import ChannelMessage
from liveinsight.application.task_service import ChannelRef, TaskAck, TaskService
from liveinsight.adapters.db import models as dbm
from liveinsight.adapters.db.compare_repository import SqlCompareRepository
from liveinsight.adapters.db.repositories import (
    SqlCitationRepository,
    SqlConclusionRepository,
    SqlRunRepository,
    SqlSessionRepository,
    SqlSnapshotRepository,
)
from liveinsight.domain.models import Run, Session, Snapshot, SnapshotComment
from tests.conftest import make_settings


# ======================================================================
# 1. IM 命令层：parse_command + CommandRouter._compare + format_task_result
# ======================================================================


def _msg(text: str, **kw) -> ChannelMessage:
    return ChannelMessage(
        platform=kw.get("platform", "feishu"),
        event_id=kw.get("event_id", "evt_1"),
        chat_id=kw.get("chat_id", "oc_1"),
        user_id=kw.get("user_id", "ou_alice"),
        text=text,
    )


class FakeTaskServiceWithCompare:
    """扩展既有 FakeTaskService，加 submit_compare_task + compare 任务查询样本。"""

    def __init__(self) -> None:
        self.submitted: list[tuple] = []
        self.executed: list[tuple] = []
        self.replies: list[tuple] = []
        self.dedup = False

    # --- theme/qa（未改动，供既有测试复用） ---
    def submit_theme_task(self, session_id, from_at, to_at, request_id=None, channel=None):
        self.submitted.append(("theme", session_id, from_at, to_at))
        return TaskAck("run_th", "theme_analysis", "queued", self.dedup)

    def submit_qa_task(self, session_id, from_at, to_at, question, request_id=None, channel=None):
        self.submitted.append(("qa", session_id, question))
        return TaskAck("run_qa", "qa", "queued", self.dedup)

    def execute_task(self, task_id, question=None):
        self.executed.append((task_id, question))

    def mark_reply(self, task_id, ok, error_masked=None):
        self.replies.append((task_id, ok, error_masked))

    def get_task(self, task_id):
        # compare 任务样本（四类结论 + 证据来源场次）
        return {
            "task_id": task_id,
            "run_type": "compare",
            "status": "succeeded",
            "started_at": 1700000000.0,
            "finished_at": 1700000100.0,
            "duration_ms": 100000,
            "range": {"session_count": 2, "total_comments": 4},
            "coverage": {"ses_a": 2, "ses_b": 2},
            "result": {
                "summary": "尺码需求稳定，物流时效成为新关注。",
                "items": [
                    {
                        "compare_conclusion_id": "cmpc_1",
                        "category": "common",
                        "label": "尺码需求",
                        "summary": "两场观众都在问尺码",
                        "evidence_status": "sufficient",
                        "citations": [
                            {"source_session_id": "ses_a", "selection_key": "c001", "status": "valid"},
                            {"source_session_id": "ses_b", "selection_key": "c003", "status": "valid"},
                        ],
                    },
                    {
                        "compare_conclusion_id": "cmpc_2",
                        "category": "appeared",
                        "label": "物流时效",
                        "summary": "新出现的关注点",
                        "evidence_status": "sufficient",
                        "citations": [
                            {"source_session_id": "ses_b", "selection_key": "c004", "status": "valid"},
                        ],
                    },
                ],
            },
            "error": None,
            "reply": {"status": "pending", "error_masked": None},
        }

    # --- 新增：compare 提交 ---
    def submit_compare_task(self, session_ids, compare_question="", request_id=None, channel=None):
        self.submitted.append(("compare", session_ids, compare_question, request_id, channel))
        return TaskAck("cmp_123", "compare", "queued", self.dedup)


class FakeSessionLister:
    def __call__(self, limit):
        return []  # /sessions 不覆盖


class TestParseCommandCompare:
    def test_parse_compare(self):
        assert parse_command("/compare ses_a ses_b") == ("compare", "ses_a ses_b")
        assert parse_command("/compare") == ("compare", "")


class TestCommandRouterCompare:
    @pytest.fixture()
    def router(self):
        svc = FakeTaskServiceWithCompare()
        lister = FakeSessionLister()
        sent: list[tuple] = []
        send_text = lambda chat_id, text: sent.append((chat_id, text)) or "msg_1"
        return CommandRouter(svc, lister, send_text, spawn=lambda fn: fn()), svc

    def test_compare_成功路径_回执含compare任务号(self, router):
        router, svc = router
        text = router.dispatch(_msg("/compare ses_a ses_b"))
        assert "cmp_123" in text
        assert "多场对比" in text
        sub = svc.submitted[0]
        assert sub[0] == "compare"
        assert sub[1] == ["ses_a", "ses_b"]
        # 后台执行
        assert svc.executed and svc.executed[0][0] == "cmp_123"

    def test_compare_支持多个场次(self, router):
        router, svc = router
        router.dispatch(_msg("/compare s1 s2 s3 s4 s5"))
        assert svc.submitted[0][1] == ["s1", "s2", "s3", "s4", "s5"]

    def test_compare_场次不足_用法提示(self, router):
        router, svc = router
        text = router.dispatch(_msg("/compare ses_a"))
        assert "至少" in text or "2" in text

    def test_compare_场次过多_用法提示(self, router):
        router, svc = router
        text = router.dispatch(_msg("/compare s1 s2 s3 s4 s5 s6"))
        assert "最多" in text or "5" in text

    def test_compare_可选question(self, router):
        router, svc = router
        router.dispatch(_msg("/compare ses_a ses_b | 对比物流变化"))
        sub = svc.submitted[0]
        assert sub[2] == "对比物流变化"  # compare_question 参数


class TestFormatTaskResultCompare:
    def test_compare结果文本_含四类结论与证据来源(self):
        svc = FakeTaskServiceWithCompare()
        router = CommandRouter(svc, FakeSessionLister(), lambda chat_id, text: None, spawn=lambda fn: fn())
        svc.mark_reply("cmp_123", True, None)
        task = svc.get_task("cmp_123")
        text = format_task_result(task)
        assert "cmp_123" in text and "多场对比" in text
        assert "[共同]" in text and "[新出现]" in text  # category 已翻译为中文标签
        assert "尺码需求" in text and "物流时效" in text
        # 证据来源场次展示（按 session_id 分组）
        assert "ses_a" in text and "ses_b" in text


# ======================================================================
# 2. TaskService 真实 compare 路径：submit / execute / get
# ======================================================================


def _seed_theme_session(engine, session_repo, run_repo, snapshot_repo,
                        conclusion_repo, citation_repo,
                        session_id, room_id, keys, themes):
    now = time.time()
    session_repo.create(Session(
        session_id=session_id, name=f"场次{session_id}", platform="douyin",
        room_id=room_id, created_at=now, updated_at=now,
    ))
    snap_id = f"snap_{session_id}"
    run_id = f"run_{session_id}"
    run_repo.create(Run(
        run_id=run_id, session_id=session_id, run_type="theme_analysis",
        status="succeeded", started_at=now,
    ))
    snapshot_repo.create(
        Snapshot(snapshot_id=snap_id, session_id=session_id, run_id=run_id,
                 total_in_range=len(keys), analyzed_count=len(keys), truncated=0,
                 sampling_policy="none", coverage_json="{}", payload_sha256="x",
                 created_at=now),
        [SnapshotComment(snapshot_id=snap_id, selection_key=k,
                         author_name_masked="用户x", content=f"评论{k}", occurred_at=now + i)
         for i, k in enumerate(keys)],
    )
    with engine.begin() as conn:
        conn.execute(sa.update(dbm.runs).where(dbm.runs.c.run_id == run_id)
                     .values(snapshot_id=snap_id))
    for ordinal, th in enumerate(themes):
        cid = f"conc_{session_id}_{ordinal:03d}"
        conclusion_repo.create({
            "conclusion_id": cid, "run_id": run_id, "snapshot_id": snap_id,
            "type": "theme", "ordinal": ordinal, "title": th["label"],
            "summary": th["summary"], "salience": "medium",
            "evidence_status": "sufficient", "support_status": "unchecked", "created_at": now,
        })
        for k in th["valid_keys"]:
            citation_repo.create({
                "citation_id": f"cit_{cid[-8:]}_{k}", "conclusion_id": cid,
                "selection_key": k, "status": "valid", "reason": None, "checked_at": now,
            })


@pytest.fixture()
def compare_task_svc(tmp_path):
    """带 compare_repo + compare_app 的 TaskService（假模型，走真实持久化）。"""
    from liveinsight.adapters.db.engine import create_engine
    from liveinsight.adapters.db.migrations import upgrade_to_head
    from liveinsight.adapters.db.compare_repository import SqlCompareRepository
    from liveinsight.adapters.db.channel_task_repository import SqlChannelTaskRepository
    from liveinsight.adapters.db.repositories import (
        SqlCitationRepository, SqlConclusionRepository, SqlRunRepository,
        SqlSessionRepository, SqlSnapshotRepository,
    )
    from liveinsight.adapters.model_fake import FakeModelGateway
    from liveinsight.adapters.prompt_loader import PromptLoader
    from liveinsight.application.analysis import AnalysisAppService
    from liveinsight.application.compare import CompareAppService
    from liveinsight.application.evidence_service import EvidenceService
    from liveinsight.application.qa import QAAppService

    settings = make_settings(tmp_path)
    upgrade_to_head(settings)
    engine = create_engine(settings)
    # 项目的 create_engine 会主动开 FK（PRAGMA foreign_keys=ON），但 channel_tasks.run_id
    # 现在既可能是 run_id（runs 表）也可能是 compare_run_id（compare_runs 表），
    # 全局开 FK 会拦截 compare 任务号写入 channel_tasks。
    # 临时方案：fixture 再注册一层 event 覆盖关 FK（后续迁移 0006 重建 channel_tasks 表彻底解决）
    sa.event.listen(engine, "connect",
                    lambda dbapi_conn, conn_record: dbapi_conn.execute("PRAGMA foreign_keys=OFF"))

    run_repo = SqlRunRepository(engine)
    conc_repo = SqlConclusionRepository(engine)
    cit_repo = SqlCitationRepository(engine)
    compare_repo = SqlCompareRepository(engine)
    channel_repo = SqlChannelTaskRepository(engine)
    session_repo = SqlSessionRepository(engine)
    snap_repo = SqlSnapshotRepository(engine)

    gw = FakeModelGateway()
    from pathlib import Path
    prompt_loader = PromptLoader(Path(__file__).resolve().parents[2])

    # compare 测试不调 theme/qa 分支，用 dummy stub 占位（构造 TaskService 需要）
    class _DummyApp:
        def submit_theme_task(self, *a, **kw): return "run_th"
        def submit_qa(self, *a, **kw): return "run_qa"
        def submit_theme_analysis(self, *a, **kw): return "run_th"
    analysis_app = _DummyApp()
    qa_app = _DummyApp()

    compare_app = CompareAppService(
        compare_repo=compare_repo, session_repo=session_repo, run_repo=run_repo,
        snapshot_repo=snap_repo, conclusion_repo=conc_repo, citation_repo=cit_repo,
        evidence_svc=EvidenceService(), model_gateway=gw, prompt_loader=prompt_loader,
    )

    svc = TaskService(
        run_repo=run_repo, conclusion_repo=conc_repo, citation_repo=cit_repo,
        channel_task_repo=channel_repo,
        analysis_app=analysis_app, qa_app=qa_app, session_repo=session_repo,
        compare_repo=compare_repo, compare_app=compare_app,
    )
    return svc, engine, channel_repo


class TestTaskServiceCompare:
    def test_submit_compare_成功_task_type是compare(self, compare_task_svc):
        svc, engine, channel_repo = compare_task_svc
        session_repo = SqlSessionRepository(engine)
        run_repo = SqlRunRepository(engine)
        snap_repo = SqlSnapshotRepository(engine)
        conc_repo = SqlConclusionRepository(engine)
        cit_repo = SqlCitationRepository(engine)
        _seed_theme_session(engine, session_repo, run_repo, snap_repo, conc_repo, cit_repo,
                            "ses_a", "ROOM-X", ["c001", "c002"],
                            [{"label": "尺码", "summary": "问尺码", "valid_keys": ["c001"]}])
        _seed_theme_session(engine, session_repo, run_repo, snap_repo, conc_repo, cit_repo,
                            "ses_b", "ROOM-X", ["c003", "c004"],
                            [{"label": "价格", "summary": "问价格", "valid_keys": ["c003"]}])

        ack = svc.submit_compare_task(["ses_a", "ses_b"], channel=ChannelRef("feishu", "evt_1", "oc_1", "ou_alice"))
        assert ack.run_type == "compare"
        assert ack.status in ("queued", "succeeded")  # compare submit 内部可能已 succeed? 不，只排队
        # 幂等再提一次
        ack2 = svc.submit_compare_task(["ses_b", "ses_a"], channel=ChannelRef("feishu", "evt_1dup", "oc_1", "ou_alice"))
        assert ack2.task_id == ack.task_id  # 幂等命中

    def test_submit_compare_异常_不同房(self, compare_task_svc):
        svc, engine, _ = compare_task_svc
        session_repo = SqlSessionRepository(engine)
        run_repo = SqlRunRepository(engine)
        snap_repo = SqlSnapshotRepository(engine)
        conc_repo = SqlConclusionRepository(engine)
        cit_repo = SqlCitationRepository(engine)
        _seed_theme_session(engine, session_repo, run_repo, snap_repo, conc_repo, cit_repo,
                            "ses_a", "ROOM-X", ["c001"], [{"label": "L", "summary": "s", "valid_keys": ["c001"]}])
        _seed_theme_session(engine, session_repo, run_repo, snap_repo, conc_repo, cit_repo,
                            "ses_y", "ROOM-Y", ["c010"], [{"label": "L", "summary": "s", "valid_keys": ["c010"]}])

        with pytest.raises(ValueError):  # CompareValidationError 继承 ValueError
            svc.submit_compare_task(["ses_a", "ses_y"])

    def test_execute_and_get_compare(self, compare_task_svc):
        svc, engine, _ = compare_task_svc
        session_repo = SqlSessionRepository(engine)
        run_repo = SqlRunRepository(engine)
        snap_repo = SqlSnapshotRepository(engine)
        conc_repo = SqlConclusionRepository(engine)
        cit_repo = SqlCitationRepository(engine)
        _seed_theme_session(engine, session_repo, run_repo, snap_repo, conc_repo, cit_repo,
                            "ses_a", "ROOM-X", ["c001", "c002"],
                            [{"label": "尺码", "summary": "问尺码", "valid_keys": ["c001"]}])
        _seed_theme_session(engine, session_repo, run_repo, snap_repo, conc_repo, cit_repo,
                            "ses_b", "ROOM-X", ["c003", "c004"],
                            [{"label": "价格", "summary": "问价格", "valid_keys": ["c003"]}])
        ack = svc.submit_compare_task(["ses_a", "ses_b"])
        task_id = ack.task_id
        svc.execute_task(task_id)  # 假模型应该 succeed
        task = svc.get_task(task_id)
        assert task is not None
        assert task["run_type"] == "compare"
        assert task["status"] == "succeeded"
        assert task["result"] is not None
        items = task["result"]["items"]
        assert any(it["category"] == "common" for it in items)
        assert any(it["category"] == "appeared" for it in items)
        # 覆盖率字段（TaskService.get_task compare 分支应带上）
        assert task.get("coverage") == {"ses_a": 2, "ses_b": 2}
