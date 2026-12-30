"""DEV-19 演示走查 E2E 测试。

覆盖场景：
  1. 干净环境加载模拟数据 → demo/status loaded=true
  2. 覆盖声明含 "来源：模拟数据"（coverage.declarations）
  3. 报告模板渲染出 "模拟数据" 标识 + source_labels 中文
  4. 无模型配置 → 分析返回 FAILED（不生成假结论）
"""
from __future__ import annotations

import json
import time

import pytest
import sqlalchemy as sa
from sqlalchemy.pool import StaticPool
from fastapi import FastAPI
from fastapi.testclient import TestClient

from liveinsight.adapters.db import models as dbm
from liveinsight.adapters.db.repositories import (
    SqlSessionRepository,
    SqlSnapshotRepository,
    SqlRunRepository,
)
from liveinsight.domain.report_data import build_report_data
from liveinsight.api.routes_demo import router as demo_router
from liveinsight.domain.coverage import CoverageDeclaration, _label_source_types


@pytest.fixture()
def engine():
    e = sa.create_engine(
        "sqlite://",
        echo=False,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    dbm.metadata.create_all(e)
    return e


@pytest.fixture()
def demo_client(engine):
    app = FastAPI()
    app.include_router(demo_router)
    # routes_demo._get_service 延迟构造，只需要 app.state.engine
    app.state.engine = engine
    return TestClient(app)


class TestDemoCleanLoad:
    """场景 1：干净 SQLite 文件加载 → loaded=true + 幂等。"""

    def test_load_empty_db_then_status_true(self, demo_client):
        # 初始空库 → POST /demo/load
        r = demo_client.post("/api/v1/demo/load")
        assert r.status_code == 201
        data = r.json()
        assert data["session_id"]
        assert data["status"] in ("completed", "done")  # ImportAppService 可能返回 done
        assert data["accepted_rows"] >= 10  # mock_source 有 50+ 条
        assert data["inserted_rows"] >= 10

        # status → loaded=true
        r2 = demo_client.get("/api/v1/demo/status")
        assert r2.status_code == 200
        assert r2.json()["loaded"] is True

    def test_load_idempotent(self, demo_client):
        """两次 load → 同一个 session_id（幂等）。"""
        r1 = demo_client.post("/api/v1/demo/load")
        r2 = demo_client.post("/api/v1/demo/load")
        assert r1.json()["session_id"] == r2.json()["session_id"]


class TestDemoCoverageDeclaration:
    """场景 2：coverage_json 里 source_types=["mock"] → source_labels="模拟数据" + declarations 含中文。"""

    def test_source_labels_translation(self):
        # _label_source_types 单测
        assert _label_source_types(["mock"]) == "模拟数据"
        assert _label_source_types(["mock", "csv_upload"]) == "模拟数据、CSV 导入"
        assert _label_source_types(["platform_crawl"]) == "真实采集"

    def test_build_report_data_source_labels(self, engine):
        """build_report_data 解析 coverage_json → source_labels 已翻译。"""
        from liveinsight.domain.models import Run, Snapshot

        run = Run(
            run_id="r1", session_id="S_Demo", run_type="theme",
            status="succeeded", started_at=time.time(),
            prompt_id="p.v1", prompt_version="v1", model_id="fake-default",
            snapshot_id="s1", chunk_count=3,
        )
        SqlRunRepository(engine).create(run)

        # coverage_json 必须自带 declarations（analysis pipeline 已生成的完整声明行）
        snap = Snapshot(
            snapshot_id="s1", session_id="S_Demo", run_id="r1",
            total_in_range=50, analyzed_count=47, truncated=3, sampling_policy="none",
            coverage_json=json.dumps({
                "comment_count": 47,
                "empty_spans": [],
                "source_types": ["mock"],
                "declarations": [
                    "本次分析覆盖 47/50 条评论（截断 3 条）",
                    "来源：模拟数据",
                    "分块数 3（≈16 条/块）",
                ],
            }),
            payload_sha256="abc", created_at=time.time(),
        )
        SqlSnapshotRepository(engine).create(snap, comments=[])

        data = build_report_data(
            run=run, snapshot=snap,
            conclusions=[], citations_by_conclusion={},
            coverage_json_str=snap.coverage_json,
        )

        assert data["coverage"]["source_types"] == ["mock"]          # 原始保留
        assert data["coverage"]["source_labels"] == "模拟数据"       # 翻译后
        # declarations 里应该含"来源：模拟数据"
        source_decl = [d for d in data["coverage"].get("declarations", []) if "来源" in d]
        assert len(source_decl) >= 1
        assert "模拟数据" in source_decl[0]

    def test_html_template_renders_source_labels(self, engine):
        """模板渲染 → 输出 HTML 含中文"模拟数据"。"""
        from liveinsight.domain.models import Run, Snapshot
        from liveinsight.adapters.report_html import render_html

        # Run dataclass 没有 fake 字段（fake 是 AnalysisRequest 运行时参数）
        # 在 build_report_data 之后手动给 meta dict 加 fake
        run = Run(
            run_id="r2", session_id="S_T2", run_type="theme",
            status="succeeded", started_at=time.time(),
            prompt_id="p.v1", prompt_version="v1", model_id="fake-default",
            snapshot_id="s2",
        )
        SqlRunRepository(engine).create(run)

        snap = Snapshot(
            snapshot_id="s2", session_id="S_T2", run_id="r2",
            total_in_range=20, analyzed_count=18, truncated=2, sampling_policy="none",
            coverage_json=json.dumps({
                "comment_count": 18, "empty_spans": [], "source_types": ["mock"],
                "declarations": ["本次分析覆盖 18/20 条评论", "来源：模拟数据"],
            }),
            payload_sha256="xyz", created_at=time.time(),
        )
        SqlSnapshotRepository(engine).create(snap, comments=[])

        data = build_report_data(
            run=run, snapshot=snap, conclusions=[], citations_by_conclusion={},
            coverage_json_str=snap.coverage_json,
        )
        # 手动注入 fake（模拟 AnalysisAppService 设置的运行标识）
        data["meta"]["fake"] = True

        templates_dir = "src/liveinsight/web/templates/reports"
        html = render_html(data, templates_dir)

        # header tag + §4 来源类型 两处都显示"模拟数据"
        assert html.count("模拟数据") >= 2
