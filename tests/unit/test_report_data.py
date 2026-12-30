"""DEV-16 build_report_data 单元测试。

覆盖：
  - 正常 run（theme + QA 混合 conclusions + 有效 citations）
  - 空 conclusions（正常 run 但没结论）
  - coverage_json 缺字段 → 默认值兜底
  - coverage_json 非法 JSON → 不 crash
  - citation 的 selection_key 在 snapshot_comments_by_key 能查到原文
  - citation 的 selection_key 查不到 → comment_content=None
  - run 没有 prompt_id/sha256 → meta 字段为 None，不 crash
"""
from __future__ import annotations

import json
import time
import pytest

from liveinsight.domain.report_data import build_report_data, REPORT_DATA_VERSION


def _make_run(**overrides):
    base = {
        "run_id": "run_test123", "session_id": "SessT1", "run_type": "theme",
        "status": "succeeded", "from_at": 1700000000.0, "to_at": 1700003600.0,
        "prompt_id": "theme_map", "prompt_version": 2, "prompt_sha256": "abc123",
        "merge_prompt_id": "theme_merge", "merge_prompt_version": 2,
        "merge_prompt_sha256": "def456", "model_id": "deepseek-chat",
        "fake": True, "chunk_count": 5, "duration_ms": 15000,
        "error_kind": None, "error_stage": None, "total_in_range": 5000,
        "analyzed_count": 5000, "truncated": 0, "sampling_policy": "none",
        "snapshot_id": "snap_test123",
    }
    base.update(overrides)
    return base


def _make_snapshot(**overrides):
    base = {
        "snapshot_id": "snap_test123", "session_id": "SessT1",
        "total_in_range": 5000, "analyzed_count": 5000,
        "truncated": 0, "sampling_policy": "none",
        "coverage_json": None,
    }
    base.update(overrides)
    return base


def _make_coverage_json(**overrides) -> str:
    base = {
        "range_from": 1700000000.0, "range_to": 1700003600.0,
        "total_in_range": 5000, "analyzed_count": 5000,
        "chunk_count": 5, "sampling": False, "sampling_policy": "none",
        "truncated": 0, "gap_count": 1, "gap_summary": "约 5 分钟空档",
        "source_types": ["douyin"], "declarations": ["覆盖范围完整"],
        "evidence_violations": 0, "items_insufficient": 0,
    }
    base.update(overrides)
    return json.dumps(base, ensure_ascii=False)


def _make_conclusion(conc_id, conc_type="theme", **overrides):
    base = {
        "conclusion_id": conc_id,
        "run_id": "run_test123", "snapshot_id": "snap_test123",
        "type": conc_type, "ordinal": 0,
        "title": "测试标题", "summary": "测试摘要",
        "salience": "high", "evidence_status": "valid",
        "support_status": "unchecked", "created_at": time.time(),
    }
    base.update(overrides)
    return base


# ============================================================
# 测试类
# ============================================================

class TestReportDataBasic:
    def test_normal_run_success(self):
        run = _make_run()
        snap = _make_snapshot(coverage_json=_make_coverage_json())
        conc_theme = _make_conclusion("conc_000", type="theme", title="价格问题")
        conc_qa = _make_conclusion("conc_001", type="answer", title="回答")
        citations_by_conc = {
            "conc_000": [
                {"citation_id": "cit_001", "selection_key": "c000001", "status": "valid"},
                {"citation_id": "cit_002", "selection_key": "c000002", "status": "invalid"},
            ],
            "conc_001": [
                {"citation_id": "cit_003", "selection_key": "c000020", "status": "valid"},
            ],
        }
        comments_by_key = {
            "c000001": {"selection_key": "c000001", "content": "价格多少？", "author_name_masked": "用户A", "occurred_at": 1700000100.0},
            "c000020": {"selection_key": "c000020", "content": "这件衣服好看", "author_name_masked": "用户B", "occurred_at": 1700000200.0},
        }
        chunks = [
            {"chunk_no": 1, "status": "succeeded", "comment_count": 1000},
            {"chunk_no": 2, "status": "succeeded", "comment_count": 1000},
            {"chunk_no": 3, "status": "failed", "error_kind": "MODEL_UNKNOWN_ERROR"},
            {"chunk_no": 4, "status": "succeeded", "comment_count": 1000},
            {"chunk_no": 5, "status": "succeeded", "comment_count": 1000},
        ]

        data = build_report_data(
            run=run, snapshot=snap,
            conclusions=[conc_theme, conc_qa],
            citations_by_conclusion=citations_by_conc,
            coverage_json_str=snap["coverage_json"],
            run_chunks=chunks,
            snapshot_comments_by_key=comments_by_key,
        )

        # 核心断言
        assert data["templates_version"] == REPORT_DATA_VERSION
        assert data["run_id"] == "run_test123"
        assert data["session_id"] == "SessT1"
        assert data["conclusion_count"] == 2
        assert data["theme_count"] == 1
        assert data["answer_count"] == 1
        assert len(data["conclusions"]) == 2

        # conclusion 增强
        c0 = data["conclusions"][0]
        assert c0["citation_count"] == 2
        assert c0["valid_citation_count"] == 1
        assert len(c0["citations"]) == 2

        # citation 增强（有原文的）
        cit0 = c0["citations"][0]
        assert cit0["comment_content"] == "价格多少？"
        assert cit0["comment_author"] == "用户A"

        # citation 增强（无原文的，key c000002 不在 comments_by_key）
        cit1 = c0["citations"][1]
        assert cit1["comment_content"] == ""
        assert cit1["comment_author"] == ""

        # coverage
        cov = data["coverage"]
        assert cov["chunk_count"] == 5
        assert cov["gap_count"] == 1
        assert cov["evidence_violations"] == 0

        # meta
        meta = data["meta"]
        assert meta["prompt_id"] == "theme_map"
        assert meta["prompt_version"] == 2
        assert meta["fake"] is True
        assert meta["chunk_count"] == 5

        # run_chunks_summary
        summ = data["run_chunks_summary"]
        assert summ["chunk_count"] == 5
        assert summ["failed_count"] == 1
        assert summ["failed_chunk_numbers"] == [3]

    def test_from_at_to_at_have_str_fmt(self):
        run = _make_run()
        data = build_report_data(
            run=run, snapshot=_make_snapshot(), conclusions=[],
            citations_by_conclusion={}, coverage_json_str=_make_coverage_json(),
        )
        assert data["from_at_str"].endswith("UTC")
        assert data["to_at_str"].endswith("UTC")


class TestReportDataCoverageFallback:
    def test_coverage_json_is_none(self):
        data = build_report_data(
            run=_make_run(), snapshot=_make_snapshot(coverage_json=None),
            conclusions=[], citations_by_conclusion={},
            coverage_json_str=None,
        )
        cov = data["coverage"]
        assert cov["chunk_count"] == 0
        assert cov["declarations"] == []

    def test_coverage_json_invalid_json(self):
        data = build_report_data(
            run=_make_run(), snapshot=_make_snapshot(coverage_json="NOT_VALID_JSON"),
            conclusions=[], citations_by_conclusion={},
            coverage_json_str="NOT_VALID_JSON",
        )
        # 不 crash，返回默认值
        assert data["coverage"]["chunk_count"] == 0

    def test_coverage_json_missing_some_fields(self):
        partial = json.dumps({
            "total_in_range": 5000, "analyzed_count": 5000,
            # 缺 chunk_count / gap_count 等
        })
        data = build_report_data(
            run=_make_run(), snapshot=_make_snapshot(coverage_json=partial),
            conclusions=[], citations_by_conclusion={},
            coverage_json_str=partial,
        )
        cov = data["coverage"]
        assert cov["total_in_range"] == 5000
        assert cov["chunk_count"] == 0  # 缺字段 → 默认值
        assert cov["gap_count"] == 0


class TestReportDataRunMetaFallback:
    def test_run_without_prompt_fields(self):
        run = _make_run(prompt_id=None, prompt_version=None,
                       prompt_sha256=None, merge_prompt_id=None,
                       merge_prompt_sha256=None, model_id=None)
        data = build_report_data(
            run=run, snapshot=_make_snapshot(), conclusions=[],
            citations_by_conclusion={}, coverage_json_str=_make_coverage_json(),
        )
        meta = data["meta"]
        assert meta["prompt_id"] is None
        assert meta["model_id"] is None
        # 关键：这些字段不 crash 就好
        assert meta["templates_version"] == REPORT_DATA_VERSION


class TestReportDataEdgeCases:
    def test_empty_conclusions(self):
        data = build_report_data(
            run=_make_run(), snapshot=_make_snapshot(),
            conclusions=[], citations_by_conclusion={},
            coverage_json_str=_make_coverage_json(),
        )
        assert data["conclusion_count"] == 0
        assert data["theme_count"] == 0
        assert data["answer_count"] == 0
        assert data["total_citations"] == 0

    def test_no_run_chunks(self):
        data = build_report_data(
            run=_make_run(), snapshot=_make_snapshot(), conclusions=[],
            citations_by_conclusion={}, coverage_json_str=_make_coverage_json(),
            run_chunks=[],
        )
        assert data["run_chunks_summary"]["chunk_count"] == 0

    def test_run_dict_input(self):
        """build_report_data 接受 dict 形式的 run/snapshot（不要求是 dataclass）。"""
        data = build_report_data(
            run=_make_run(), snapshot=_make_snapshot(), conclusions=[],
            citations_by_conclusion={}, coverage_json_str=_make_coverage_json(),
        )
        assert isinstance(data, dict)
        assert "run_id" in data
