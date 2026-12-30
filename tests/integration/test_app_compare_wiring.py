"""BUG-QA-006 回归：app.py 应用装配必须给 TaskService 注入 compare_app + compare_repo。

修复前：终端/飞书 /compare 走到 TaskService 分支时抛
  ValueError("TaskService 未配置 compare_app / compare_repo，无法提交多场对比")
修复后：create_app 完成后，app.state.task_service 可直接提交 compare 任务。
"""
import time

import sqlalchemy as sa
import pytest

from liveinsight.adapters.db import models as dbm
from liveinsight.adapters.db.repositories import (
    SqlConclusionRepository,
    SqlCitationRepository,
    SqlRunRepository,
    SqlSessionRepository,
    SqlSnapshotRepository,
)
from liveinsight.domain.models import Run, Session, Snapshot, SnapshotComment


# ---------- 标准种子（与 test_compare_im / test_compare_api 对齐）----------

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


# ---------- 用例 ----------

def test_task_service_has_compare_deps_after_create_app(tmp_path):
    """BUG-QA-006 核心断言：create_app 后 TaskService 必须带 compare 依赖。"""
    from tests.conftest import make_settings
    from liveinsight.app import create_app

    settings = make_settings(tmp_path)
    app = create_app(settings)

    task_svc = app.state.task_service
    assert task_svc._compare_app is not None, \
        "TaskService 未注入 compare_app（BUG-QA-006）"
    assert task_svc._compare_repo is not None, \
        "TaskService 未注入 compare_repo（BUG-QA-006）"


def test_app_task_service_submit_compare_succeeds(tmp_path):
    """BUG-QA-006：用 app.state.task_service 直接提交 compare 不得抛 ValueError。"""
    from tests.conftest import make_settings
    from liveinsight.app import create_app
    from liveinsight.adapters.db.engine import create_engine

    settings = make_settings(tmp_path)
    app = create_app(settings)

    # 注入 fake 同房间 session + theme 摘要
    engine = create_engine(settings)
    session_repo = SqlSessionRepository(engine)
    run_repo = SqlRunRepository(engine)
    snap_repo = SqlSnapshotRepository(engine)
    conc_repo = SqlConclusionRepository(engine)
    cit_repo = SqlCitationRepository(engine)

    _seed_theme_session(engine, session_repo, run_repo, snap_repo, conc_repo, cit_repo,
                        "ses_b6a", "ROOM-BUGQA006", ["c001"],
                        [{"label": "尺码", "summary": "观众纠结尺码", "valid_keys": ["c001"]}])
    _seed_theme_session(engine, session_repo, run_repo, snap_repo, conc_repo, cit_repo,
                        "ses_b6b", "ROOM-BUGQA006", ["c002"],
                        [{"label": "价格", "summary": "观众关心价格", "valid_keys": ["c002"]}])

    task_svc = app.state.task_service
    # 修复前：这行直接抛 ValueError("TaskService 未配置 compare_app / compare_repo")
    ack = task_svc.submit_compare_task(
        ["ses_b6a", "ses_b6b"],
        compare_question="尺码和价格哪个更受关注？",
    )

    assert ack is not None
    assert ack.run_type == "compare"
    assert ack.task_id.startswith("cmp_") or len(ack.task_id) >= 8
