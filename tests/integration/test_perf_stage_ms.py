"""DEV-27 T6 PERF 埋点测试（规格 §11.2.6 / §7）。

Pipeline 各阶段（chunk_plan / map / reduce）记 wall_ms 到结果 JSON，
不设优化目标，仅为 PERF-01 后续时延优化采集数据画像。
"""
from __future__ import annotations

import json
from pathlib import Path

from liveinsight.adapters.model_fake import FakeModelGateway
from liveinsight.application.analysis_pipeline import AnalysisPipeline
from liveinsight.config import Settings
from liveinsight.domain.model_contract import ModelErrorKind

PROJECT_ROOT = Path(__file__).resolve().parents[2]

STAGES = ("chunk_plan", "map", "reduce")


def _build_comments(n: int) -> list[dict]:
    return [
        {"selection_key": f"c{i}", "comment_id": f"c{i}",
         "content": f"评论 {i}", "occurred_at": 1700000000.0 + i}
        for i in range(n)
    ]


def _make_pipeline() -> AnalysisPipeline:
    return AnalysisPipeline(
        model_gateway=FakeModelGateway(),
        settings=Settings(
            project_root=str(PROJECT_ROOT),
            analysis_chunk_target=1000,
            analysis_chunk_cap=1200,
            analysis_chunk_max_count=20,
            analysis_map_concurrency=3,
        ),
    )


class TestPerfStageMs:
    def test_theme_success_records_stage_ms(self):
        result = _make_pipeline().run_theme_analysis(
            snapshot_id="snp_perf_theme",
            snapshot_comments=_build_comments(5000),
        )
        assert result.success is True
        for stage in STAGES:
            assert stage in result.stage_ms, f"成功结果缺阶段耗时: {stage}"
            assert isinstance(result.stage_ms[stage], int)
            assert result.stage_ms[stage] >= 0

    def test_qa_success_records_stage_ms(self):
        result = _make_pipeline().run_qa_analysis(
            snapshot_id="snp_perf_qa",
            snapshot_comments=_build_comments(5000),
            question="观众最关心什么？",
        )
        assert result.success is True
        for stage in STAGES:
            assert stage in result.stage_ms, f"成功结果缺阶段耗时: {stage}"
            assert result.stage_ms[stage] >= 0

    def test_stage_ms_json_serializable(self):
        """stage_ms 必须可直接进结果 JSON（耗时画像数据采集口径）。"""
        result = _make_pipeline().run_theme_analysis(
            snapshot_id="snp_perf_json",
            snapshot_comments=_build_comments(5000),
        )
        dumped = json.dumps(result.stage_ms, ensure_ascii=False)
        for stage in STAGES:
            assert f'"{stage}"' in dumped

    def test_map_failure_still_records_stage_ms(self):
        """Map 失败也留耗时（画像要覆盖失败路径）。"""
        gw = FakeModelGateway()
        gw.set_forced_error(ModelErrorKind.SERVER_ERROR)
        pipeline = AnalysisPipeline(
            model_gateway=gw,
            settings=Settings(
                project_root=str(PROJECT_ROOT),
                analysis_chunk_target=1000,
                analysis_chunk_cap=1200,
                analysis_chunk_max_count=20,
                analysis_map_concurrency=1,
            ),
        )
        try:
            result = pipeline.run_theme_analysis(
                snapshot_id="snp_perf_fail",
                snapshot_comments=_build_comments(5000),
            )
            assert result.success is False
            assert "map" in result.stage_ms
            assert result.stage_ms["map"] >= 0
        finally:
            gw.reset_forced()
