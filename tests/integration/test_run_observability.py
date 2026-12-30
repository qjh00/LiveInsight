"""运行观测集成测试（DEV-29 S5 REQ-29-05，先红后绿）。

覆盖验收：
- A-29-05-3：runs 行可查模型 ID 与提示词版本（假模型=fake、真实=模型名），theme/qa 两链路；
- A-29-05-4：run_chunks.attempts = 真实调用次数（修复前恒 0）；
- 管线结果携带观测字段（chunk_attempts / prompt_info / model_id 口径）。
"""
from __future__ import annotations

import dataclasses
import sqlite3
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from liveinsight.adapters.model_fake import FakeModelGateway
from liveinsight.application.analysis_pipeline import AnalysisPipeline
from liveinsight.config import Settings
from tests.conftest import make_settings

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class TestRunObservabilityViaApi:
    def _submit_task(self, tmp_path, kind: str, question: str | None = None):
        from liveinsight.app import create_app

        settings = make_settings(tmp_path)
        app = create_app(settings)
        c = TestClient(app, raise_server_exceptions=False)
        tok = {"X-Session-Token": app.state.boot_token}
        sid = c.post("/api/v1/demo/load", headers=tok).json()["session_id"]

        # DEV-33 BUG-2：QA 任务需要 theme analysis 前置
        import time as _t
        if kind == "qa":
            r = c.post(
                "/api/v1/analyses/theme",
                headers=tok,
                json={"session_id": sid, "from_at": 0, "to_at": 9999999999},
            )
            rid = r.json()["run_id"]
            for _ in range(30):
                if c.get(f"/api/v1/analyses/{rid}").json().get("status") in ("succeeded", "failed", "empty"):
                    break
                _t.sleep(0.2)

        body = {"kind": kind, "session_id": sid}
        if question is not None:
            body["question"] = question
        r = c.post("/api/v1/tasks", headers=tok, json=body)
        assert r.status_code == 202, r.text[:300]
        task_id = r.json()["task_id"]
        assert c.get(f"/api/v1/tasks/{task_id}").status_code == 200
        return settings, task_id

    def _run_row(self, settings, task_id):
        conn = sqlite3.connect(str(settings.db_path))
        try:
            return conn.execute(
                "SELECT model_id, prompt_id, prompt_version, prompt_sha256,"
                " merge_prompt_id, merge_prompt_version, status FROM runs WHERE run_id=?",
                (task_id,),
            ).fetchone()
        finally:
            conn.close()

    def test_theme_run_records_model_and_prompt_version(self, tmp_path):
        settings, task_id = self._submit_task(tmp_path, "theme")
        row = self._run_row(settings, task_id)
        assert row and row[6] == "succeeded", row
        assert row[0] == "fake", "假模型运行 model_id=fake（真实/模拟可从运行记录区分）"
        assert row[1] == "theme_map" and row[2] not in (None, ""), f"map 提示词版本缺失: {row}"
        assert row[3] not in (None, ""), f"map 提示词指纹缺失: {row}"
        assert row[4] == "theme_merge" and row[5] not in (None, ""), f"merge 提示词版本缺失: {row}"

    def test_qa_run_records_model_and_prompt_version(self, tmp_path):
        settings, task_id = self._submit_task(tmp_path, "qa", question="观众最关心什么？")
        row = self._run_row(settings, task_id)
        assert row and row[6] == "succeeded", row
        assert row[0] == "fake"
        assert row[1] == "qa_map" and row[2] not in (None, ""), row
        assert row[4] == "qa_reduce" and row[5] not in (None, ""), row

    def test_theme_run_records_assembled_prompt_fingerprint(self, tmp_path):
        settings, task_id = self._submit_task(tmp_path, "theme")
        conn = sqlite3.connect(str(settings.db_path))
        try:
            row = conn.execute(
                "SELECT prompt_assembled_sha256, merge_prompt_assembled_sha256 FROM runs WHERE run_id=?",
                (task_id,),
            ).fetchone()
        finally:
            conn.close()
        assert row is not None
        map_fp, merge_fp = row
        assert map_fp and len(map_fp) == 64 and all(c in "0123456789abcdef" for c in map_fp)
        assert merge_fp and len(merge_fp) == 64 and all(c in "0123456789abcdef" for c in merge_fp)

    def test_qa_run_records_assembled_prompt_fingerprint(self, tmp_path):
        settings, task_id = self._submit_task(tmp_path, "qa", question="观众最关心什么？")
        conn = sqlite3.connect(str(settings.db_path))
        try:
            row = conn.execute(
                "SELECT prompt_assembled_sha256, merge_prompt_assembled_sha256 FROM runs WHERE run_id=?",
                (task_id,),
            ).fetchone()
        finally:
            conn.close()
        assert row is not None
        assert row[0] and len(row[0]) == 64
        assert row[1] and len(row[1]) == 64

    def test_run_chunks_attempts_real_value(self, tmp_path):
        """attempts=真实模型调用次数（假模型每次 1），修复前恒 0。"""
        settings, task_id = self._submit_task(tmp_path, "theme")
        conn = sqlite3.connect(str(settings.db_path))
        try:
            rows = conn.execute(
                "SELECT chunk_no, status, attempts FROM run_chunks WHERE run_id=? ORDER BY chunk_no",
                (task_id,),
            ).fetchall()
        finally:
            conn.close()
        assert rows, "theme 运行应有块记录"
        for chunk_no, status, attempts in rows:
            assert status == "succeeded"
            assert attempts == 1, f"块 {chunk_no} attempts 应为真实调用次数 1，而非恒 0"


class TestPipelineObsFields:
    def test_result_carries_obs_fields(self):
        """管线结果携带观测字段：model_id 用块级真实值（真实模型名口径）、
        prompt_info 记 map/merge 两套提示词版本、chunk_attempts 记每块真实重试次数。"""

        class _Gw(FakeModelGateway):
            def call_structured(self, *args, **kwargs):
                r = super().call_structured(*args, **kwargs)
                return dataclasses.replace(r, model_id="qwen3.8-flash", attempts=3)

        class _Loader:
            def load(self, prompt_id, version=None):
                return SimpleNamespace(
                    prompt_id=prompt_id, version=5, sha256="ab" * 32, content="{comments_block}",
                )

        pipeline = AnalysisPipeline(
            model_gateway=_Gw(),
            settings=Settings(project_root=PROJECT_ROOT),
            prompt_loader=_Loader(),
        )
        comments = [
            {"selection_key": "c000001", "comment_id": "c1", "content": "好看", "occurred_at": 1.0},
            {"selection_key": "c000002", "comment_id": "c2", "content": "想要", "occurred_at": 2.0},
        ]
        result = pipeline.run_theme_analysis(snapshot_id="snap_obs", snapshot_comments=comments)
        assert result.success, result.error_detail
        assert result.model_id == "qwen3.8-flash"
        assert result.prompt_info["map"]["prompt_id"] == "theme_map"
        assert result.prompt_info["map"]["version"] == 5
        assert result.prompt_info["map"]["sha256"] == "ab" * 32
        assert result.prompt_info["merge"]["prompt_id"] == "theme_merge"
        assert result.chunk_attempts == {1: 3}
        # DEV-38：模板指纹保持 + 新增拼装后 Prompt 指纹（与模板指纹不同）
        assert len(result.prompt_info["map"]["assembled_sha256"]) == 64
        assert len(result.prompt_info["merge"]["assembled_sha256"]) == 64
        assert result.prompt_info["map"]["assembled_sha256"] != result.prompt_info["map"]["sha256"]
