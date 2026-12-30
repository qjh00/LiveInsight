"""DEBT-05 测试（V1.0-R2）：QA 多块场景 + 模拟 CSV 导入→分析链路。

背景（specs/dev-26-credibility-round.md §1.3 非目标登记）：
  1. QA 集成测试此前只覆盖 chunk_count=1（≤1000 条），多块 Map-Reduce 路径无端到端用例；
  2. CSV 导入与分析链路缺少"真实 CSV 表头格式"的连通性验证。

口径声明：本文件的 CSV 用**模拟数据格式**（与 评论模拟数据/ 目录同表头：
msg_id,room_id,user_id,nickname,content,recv_at,server_ts），行内容为虚构评论。
**非真实直播数据验证**——真实 CSV 验证待用户提供授权样本后补做（decision-log 记录）。
"""
from __future__ import annotations

import time
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import Engine

from liveinsight.adapters.csv_adapter import parse_csv_bytes
from liveinsight.adapters.model_fake import FakeModelGateway
from liveinsight.adapters.db.repositories import (
    SqlConclusionRepository,
    SqlCitationRepository,
    SqlRunRepository,
    SqlSnapshotRepository,
)
from liveinsight.adapters.db.run_chunk_repository import SqlRunChunkRepository
from liveinsight.application.analysis_pipeline import AnalysisPipeline
from liveinsight.application.analysis import AnalysisSettings
from liveinsight.application.evidence_service import EvidenceService
from liveinsight.application.qa import QAAppService
from liveinsight.config import Settings
from liveinsight.domain.run_state import RunStatus

PROJECT_ROOT = Path(__file__).resolve().parents[2]

# 与 评论模拟数据/ 一致的表头（含多余列 server_ts，验证额外列被忽略）
CSV_HEADER = "msg_id,room_id,user_id,nickname,content,recv_at,server_ts"


def _csv_bytes(rows: int) -> bytes:
    """构造模拟格式 CSV（虚构评论，行内时间 epoch 秒递增）。"""
    base = 1767225600
    lines = [CSV_HEADER]
    for i in range(rows):
        lines.append(
            f"m-{i+1:06d},room-demo-01,u{i%97:06d},观众{i%97:06d},"
            f"这条是虚构的模拟评论 {i+1},{base + i * 6},{base + i * 6}"
        )
    return ("\n".join(lines)).encode("utf-8")


class _FakeCommentRepository:
    """内存评论仓储（与 test_qa_flow.py 同模式）。"""

    def __init__(self, count: int) -> None:
        self._comments: list[dict] = []
        base = time.time() - 3600 * 24
        for i in range(count):
            self._comments.append({
                "comment_id": f"c{i+1:08d}",
                "session_id": "SessDebt05",
                "author_name_masked": f"用户{i%5}",
                "content": f"模拟评论内容 {i+1}",
                "occurred_at": base + i * 30,
                "message_id": f"msg_{i+1}",
                "channel_id": "chan_Debt05",
                "author_id": f"u{i%5}",
                "source": "mock",
                "source_type": "mock",
            })
        self._from_at = base
        self._to_at = base + count * 30 + 60

    def count_range(self, session_id, from_at, to_at) -> int:
        return len(self._comments)

    def fetch_range(self, session_id, from_at, to_at) -> list[dict]:
        return list(self._comments)

    @property
    def session_id(self) -> str:
        return "SessDebt05"


# ============================================================
# A. QA 多块场景（5000 条 → 5 块 Map + 1 Reduce，补多块端到端覆盖）
# ============================================================

class TestQAMultiChunk:
    def test_qa_5000_comments_five_chunks_succeeds(self):
        """5000 条评论（chunk_target=1000）→ 5 块 Map + Reduce → SUCCEEDED。

        此前 QA 集成只测 1 块路径；qa_map fixture chunk 1~5 齐全，
        多块 Map-Reduce 编排（并发块 + 合并）须端到端跑通。
        """
        e = sa.create_engine("sqlite:///:memory:", echo=False)
        from liveinsight.adapters.db import models as dbm
        dbm.metadata.create_all(e)

        gw = FakeModelGateway(fixtures_path=PROJECT_ROOT / "tests" / "fixtures" / "fake_responses.json")
        pipeline = AnalysisPipeline(
            model_gateway=gw,
            settings=Settings(
                project_root=str(PROJECT_ROOT),
                analysis_chunk_target=1000,
                analysis_chunk_cap=1200,
                analysis_chunk_max_count=20,
                analysis_map_concurrency=3,
            ),
        )
        comments = _FakeCommentRepository(count=5000)
        svc = QAAppService(
            run_repo=SqlRunRepository(e),
            snapshot_repo=SqlSnapshotRepository(e),
            comment_repo=comments,
            run_chunk_repo=SqlRunChunkRepository(e),
            conclusion_repo=SqlConclusionRepository(e),
            citation_repo=SqlCitationRepository(e),
            pipeline=pipeline,
            evidence_svc=EvidenceService(),
            settings=AnalysisSettings(
                max_range_comments=5000,
                chunk_target=1000,
                chunk_cap=1200,
                chunk_max=20,
            ),
        )
        run_id = svc.submit_qa(
            session_id=comments.session_id,
            from_at=comments._from_at,
            to_at=comments._to_at,
            question="观众最关心什么问题？",
        )
        run = svc.execute_run(run_id, question="观众最关心什么问题？")

        assert run.status == RunStatus.SUCCEEDED.value, (
            f"QA 多块（5 块）应成功，实际 {run.status}（{getattr(run, 'error_kind', None)}）"
        )
        assert run.chunk_count == 5, f"5000 条 / target 1000 应分 5 块，实际 {run.chunk_count}"

        # 块级状态全部落库（5 块）
        chunk_rows = SqlRunChunkRepository(e).list_by_run(run_id)
        assert len(chunk_rows) == 5
        assert all(c.get("status") == "succeeded" for c in chunk_rows), (
            f"5 块应全部 succeeded，实际 {[c.get('status') for c in chunk_rows]}"
        )


# ============================================================
# B. 模拟 CSV 导入→分析链路（真实表头格式连通性，模拟口径）
# ============================================================

class TestMockCsvChain:
    def test_csv_real_header_format_all_rows_accepted(self):
        """与模拟 CSV 同表头（含多余列 server_ts）→ 全部行接受、0 拒绝。"""
        result = parse_csv_bytes(_csv_bytes(100))
        assert result.total_rows == 100
        assert len(result.events) == 100, (
            f"模拟格式 100 行应全部接受，实际接受 {len(result.events)}、拒绝 {len(result.rejections)}"
        )
        assert result.rejections == []
        # 多余列 server_ts 不影响解析；msg_id 保留（去重键走 msg_id）
        assert result.events[0].message_id == "m-000001"
        assert result.events[0].channel_id == "room-demo-01"

    def test_csv_to_theme_analysis_chain(self):
        """CSV 字节 → 解析 → 分析输入 → theme Map-Reduce 成功（模拟口径链路连通）。"""
        parsed = parse_csv_bytes(_csv_bytes(5000))
        assert len(parsed.events) == 5000

        # CSV 事件 → 分析输入格式（与 analysis.py 内部口径一致）
        snapshot_comments = [
            {
                "selection_key": ev.message_id or f"h:{i}",
                "comment_id": ev.message_id or f"c{i}",
                "content": ev.content,
                "occurred_at": ev.occurred_at,
            }
            for i, ev in enumerate(parsed.events)
        ]

        gw = FakeModelGateway(fixtures_path=PROJECT_ROOT / "tests" / "fixtures" / "fake_responses.json")
        pipeline = AnalysisPipeline(
            model_gateway=gw,
            settings=Settings(
                project_root=str(PROJECT_ROOT),
                analysis_chunk_target=1000,
                analysis_chunk_cap=1200,
                analysis_chunk_max_count=20,
                analysis_map_concurrency=3,
            ),
        )
        result = pipeline.run_theme_analysis(
            snapshot_id="snp_debt05_csv",
            snapshot_comments=snapshot_comments,
        )
        assert result.success is True, (
            f"模拟 CSV → 分析链路应成功，实际 {result.failed_stage}/{result.error_kind}"
        )
        assert result.reduce_output is not None
        # PERF 埋点随链路留痕（DEV-27 T6）
        for stage in ("chunk_plan", "map", "reduce"):
            assert stage in result.stage_ms
