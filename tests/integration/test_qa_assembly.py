"""P6 修复回归测试：create_app 全装配下的 QA 问答链路。

问题背景（复测新发现 P6）：app.py 装配 QAAppService 时把全局 config.Settings 注入
`settings` 参数，而 QAAppService 需要的是应用层 AnalysisSettings（含 max_range_comments）。
服务层测试都显式构造正确配置对象，装配缝隙从未被覆盖 → 真实服务 QA 必失败
（AttributeError → 兜底 failed）。本文件锁定"完整装配 + QA 执行"链路。
"""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from tests.conftest import make_settings


@pytest.fixture
def app_client(tmp_path):
    from liveinsight.app import create_app

    settings = make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app, raise_server_exceptions=False)
    return app, client


class TestQAAssembly:
    def test_完整装配下QA问答不因配置对象失败(self, app_client):
        """create_app 装配的 QA 服务必须拿到 AnalysisSettings，问答执行不得 failed。"""
        app, c = app_client
        token = app.state.boot_token
        sid = c.post(
            "/api/v1/demo/load", headers={"X-Session-Token": token}
        ).json()["session_id"]

        # DEV-33 BUG-2：先跑 theme analysis，QA 才能提问
        import time as _t
        r_thm = c.post(
            "/api/v1/analyses/theme",
            headers={"X-Session-Token": token, "Content-Type": "application/json"},
            json={"session_id": sid, "from_at": 0, "to_at": 9999999999},
        )
        rid_thm = r_thm.json()["run_id"]
        for _ in range(30):
            if c.get(f"/api/v1/analyses/{rid_thm}").json().get("status") in ("succeeded", "failed", "empty"):
                break
            _t.sleep(0.2)

        r = c.post(
            "/api/v1/qa/ask",
            headers={"X-Session-Token": token, "Content-Type": "application/json"},
            json={"session_id": sid, "question": "观众最关心什么问题？"},
        )
        assert r.status_code in (200, 202), f"qa/ask 提交失败：{r.status_code} {r.text}"
        run_id = r.json()["run_id"]
        assert run_id

        # 后台执行，轮询到终态
        body = {}
        for _ in range(30):
            body = c.get(f"/api/v1/qa/{run_id}").json()
            if body.get("status") in ("succeeded", "failed", "empty"):
                break
            time.sleep(0.2)

        assert body.get("status") == "succeeded", (
            f"QA 问答执行必须成功，实际 status={body.get('status')} error={body.get('error')}"
        )
        assert body.get("error") in (None, "", []), "成功运行不得携带错误信息"
