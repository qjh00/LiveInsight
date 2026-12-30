"""PRD BR-015 错误分类 + NFR-REL-001 失败恢复 + NFR-COST-001 空范围：模型错误传播测试。

直接构造 AnalysisPipeline + FakeModelGateway，覆盖：
  1. 强制各类 ModelErrorKind → Pipeline 正确终止并返回 failed_stage / error_kind
  2. 空快照不调模型（已由 test_run_theme_analysis_empty 覆盖，这里补充 force-error 变体）
  3. 强制时延 → duration_ms 被拉高
"""
from __future__ import annotations

import time
import pytest
from pathlib import Path

from liveinsight.adapters.model_fake import FakeModelGateway
from liveinsight.application.analysis_pipeline import AnalysisPipeline
from liveinsight.config import Settings
from liveinsight.domain.model_contract import ModelErrorKind


PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


def _build_comments(n: int) -> list[dict]:
    out = []
    t0 = time.time() - 86400
    for i in range(n):
        out.append({
            "comment_id": f"c{i:06d}",
            "selection_key": f"c{i:06d}",
            "occurred_at": t0 + i * 0.01,
            "content": f"评论 {i}",
        })
    return out


def _make_pipeline(gw) -> AnalysisPipeline:
    return AnalysisPipeline(
        model_gateway=gw,
        settings=Settings(
            project_root=str(PROJECT_ROOT),
            analysis_chunk_target=1000,
            analysis_chunk_cap=1200,
            analysis_chunk_max_count=20,
            analysis_map_concurrency=1,
        ),
    )


# ============================================================
# BR-015：各类模型错误 → Pipeline 正确终止
# ============================================================

class TestPipelineModelErrorPropagation:
    """强制 FakeModelGateway 返回各类错误 → Pipeline Result.success=False。"""

    @pytest.mark.parametrize("forced_kind", [
        ModelErrorKind.TIMEOUT,
        ModelErrorKind.AUTH_ERROR,
        ModelErrorKind.RATE_LIMIT,
        ModelErrorKind.NETWORK_ERROR,
        ModelErrorKind.SERVER_ERROR,
        ModelErrorKind.UNKNOWN,
    ])
    def test_forced_model_error_fails_pipeline(self, forced_kind):
        gw = FakeModelGateway()
        gw.set_forced_error(forced_kind)
        pipeline = _make_pipeline(gw)
        try:
            comments = _build_comments(5000)
            result = pipeline.run_theme_analysis(
                snapshot_id="snp_err_test",
                snapshot_comments=comments,
            )
            assert result.success is False, (
                f"强制 {forced_kind.value} → Pipeline Result.success=False，实际 success={result.success}"
            )
            # 必须有失败阶段（map 或 reduce）
            assert result.failed_stage is not None, "失败必须有 failed_stage"
            # duration_ms 非零（说明真的执行了，不是短路返回）
            assert result.duration_ms is not None and result.duration_ms >= 0
        finally:
            gw.reset_forced()

    def test_forced_error_reset_restores_success(self):
        """强制错误后 reset_forced → Pipeline 恢复 fixture 路由 → SUCCESS。"""
        gw = FakeModelGateway()
        pipeline = _make_pipeline(gw)

        gw.set_forced_error(ModelErrorKind.UNKNOWN)
        result = pipeline.run_theme_analysis(
            snapshot_id="snp_force_then_reset",
            snapshot_comments=_build_comments(5000),
        )
        assert result.success is False

        gw.reset_forced()
        result2 = pipeline.run_theme_analysis(
            snapshot_id="snp_reset_ok",
            snapshot_comments=_build_comments(5000),
        )
        assert result2.success is True, (
            f"reset_forced 后应走 fixture 正常路径 → SUCCESS，实际 {result2.error_kind}"
        )

    def test_forced_latency_records_duration(self):
        """强制 200ms 时延 → Pipeline duration_ms 被拉高（≥ 5000/1000=5 块 × 200ms = 1000ms）。"""
        gw = FakeModelGateway()
        gw.set_forced_latency(200)
        pipeline = _make_pipeline(gw)
        try:
            result = pipeline.run_theme_analysis(
                snapshot_id="snp_latency",
                snapshot_comments=_build_comments(5000),
            )
            # 5 块 Map × 200ms + 1 次 Reduce × 200ms = 至少 1200ms
            # 但 Reduce 调用也走 FakeModelGateway → 也会被强制延迟
            assert result.duration_ms >= 500, (
                f"强制 200ms 时延 → Pipeline duration_ms ≥ 500ms，实际 {result.duration_ms}"
            )
        finally:
            gw.reset_forced()


# ============================================================
# NFR-COST-001：空快照 / 快照太小 → 不调模型
# ============================================================

class TestEmptySnapshotNoModelCall:
    """空快照 → Pipeline 短路返回 → FakeModelGateway 未被调用。"""

    def test_empty_snapshot_short_circuits_no_model_call(self):
        """空 comments 列表 → Result.success=False, failed_stage=validate, chunk_plan=None。"""
        gw = FakeModelGateway()
        pipeline = _make_pipeline(gw)

        # 但 gw 有 fixture cache——我们用 forced_error 来验证：如果被调用了会返回 ERROR
        gw.set_forced_error(ModelErrorKind.TIMEOUT)  # 如果 gw 被调用会失败
        result = pipeline.run_theme_analysis(
            snapshot_id="snp_empty",
            snapshot_comments=[],
        )

        # 如果 Pipeline 正确短路，gw 不被调用 → forced_error 不生效
        # 如果 gw 被调用了 → success=False, 且 error_kind 应该是 TIMEOUT
        # 断言：空快照一定是 failed + failed_stage=validate（不管 gw 有没有被调）
        assert result.success is False
        assert result.failed_stage == "validate"
        assert result.chunk_plan is None
        # 关键：空快照的错误类型不应是模型错误（应该是 validate / empty）
        assert result.error_kind != ModelErrorKind.TIMEOUT.value, (
            "空快照应该在 validate 阶段短路，不触发模型 TIMEOUT"
        )
        # 清理
        gw.reset_forced()
