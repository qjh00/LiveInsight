"""T2: PPT 报告渲染器单元测试（python-pptx 4-slide 固定布局）。

覆盖：4-slide 生成 / PPTX 签名 / 空数据 fallback / 中文不崩 / 异常隔离。
"""
from __future__ import annotations

import io
import zipfile

import pytest

from liveinsight.adapters.report_pptx import (
    PPTXRenderError,
    render_pptx,
)


# ============================================================
# fixtures（复用 PDF 的）
# ============================================================

def _make_demo_data() -> dict:
    return {
        "run": {"run_id": "run_demo01abcdef", "status": "SUCCEEDED", "started_at": 1_700_000_000.0, "finished_at": 1_700_001_000.0},
        "session": {
            "session_id": "ses_demo01abcdef",
            "name": "女装直播双11",
            "room_id": "room_abc123",
            "source_type": "douyin",
            "started_at": 1_700_000_000.0,
            "ended_at": 1_700_003_600.0,
            "note": None,
            "alias": None,
        },
        "scope": {"from_at": 1_700_000_000.0, "to_at": 1_700_003_600.0, "is_full_session": True},
        "conclusions": [
            {"index": 1, "summary": "大量用户询问连衣裙价格，主流预算在 199-299 元区间", "evidence_keys": ["c000001", "c000002", "c000003"]},
            {"index": 2, "summary": "发货时效是高频关注点，多名用户担心双11物流延迟", "evidence_keys": ["c000010", "c000011"]},
        ],
        "citations_by_conclusion": {
            "c000001": [{"selection_key": "c000001", "content": "这件多少钱？", "occurred_at": 1_700_000_010.0, "author_name": "用户-A"}],
            "c000002": [{"selection_key": "c000002", "content": "199 能拿下吗", "occurred_at": 1_700_000_020.0, "author_name": "用户-B"}],
        },
        "coverage": {"total_comments_in_session": 5000, "comments_in_scope": 4800, "truncated": False, "truncated_reason": None, "sampling_strategy": "full", "blocks": [], "source_labels": ["douyin_import"]},
        "keywords": [
            {"word": "连衣", "count": 150, "coverage": 0.31, "related": ["衣裙", "好看", "价格"]},
            {"word": "衣裙", "count": 148, "coverage": 0.30, "related": ["连衣", "款式"]},
            {"word": "发货", "count": 80, "coverage": 0.17, "related": ["快吗", "时效"]},
        ],
        "meta": {
            "run_id": "run_demo01abcdef",
            "session_id": "ses_demo01abcdef",
            "model_id": "qwen3.7-plus",
            "prompt_id": "theme_map",
            "prompt_version": "v4",
            "prompt_sha256": "abc123",
            "started_at": 1_700_000_000.0,
            "finished_at": 1_700_001_000.0,
            "duration_ms": 1000000,
            "stage_ms": {"map": 600000, "reduce": 400000},
            "notes": None,
        },
        "run_chunks": [{"chunk_index": 0, "status": "SUCCEEDED", "attempts": 1, "error_stage": None, "error_detail": None}],
        "run_chunks_summary": {"total": 1, "succeeded": 1, "failed": 0, "interrupted": 0},
    }


def _make_empty_data() -> dict:
    data = _make_demo_data()
    data["conclusions"] = []
    data["citations_by_conclusion"] = {}
    data["keywords"] = None
    return data


# ============================================================
# 核心功能
# ============================================================

class TestPPTXRender:
    def test_basic_render_returns_bytes(self):
        data = _make_demo_data()
        result = render_pptx(data)
        assert isinstance(result, bytes)
        assert len(result) > 5_000  # pptx 是完整 ZIP，至少 5KB

    def test_pptx_signature(self):
        """所有 PPTX 都是 ZIP 格式，以 PK 开头。"""
        data = _make_demo_data()
        result = render_pptx(data)
        assert result.startswith(b"PK\x03\x04")

    def test_valid_zip(self):
        """pptx 文件必须是合法 ZIP。"""
        data = _make_demo_data()
        result = render_pptx(data)
        with zipfile.ZipFile(io.BytesIO(result), "r") as zf:
            names = zf.namelist()
            # PPTX 结构里一定有这个
            assert "ppt/presentation.xml" in names

    def test_slide_count(self):
        """固定 4 张 slide（标题 / 主题 / 关键词+覆盖 / 运行元数据）。"""
        data = _make_demo_data()
        result = render_pptx(data)
        with zipfile.ZipFile(io.BytesIO(result), "r") as zf:
            slide_xmls = [n for n in zf.namelist() if n.startswith("ppt/slides/slide") and n.endswith(".xml")]
            assert len(slide_xmls) == 4

    def test_chinese_not_crash(self):
        """中文字段渲染不崩（python-pptx 原生支持 UTF-8）。"""
        data = _make_demo_data()
        # session.name、conclusions.summary、keywords.word 都含中文
        result = render_pptx(data)
        assert result.startswith(b"PK\x03\x04")
        assert len(result) > 5_000


# ============================================================
# 边界 & 空数据
# ============================================================

class TestPPTXRenderEdgeCases:
    def test_empty_conclusions(self):
        """无主题也必须生成完整 4 张 slide（有占位文本）。"""
        data = _make_empty_data()
        result = render_pptx(data)
        assert result.startswith(b"PK\x03\x04")
        with zipfile.ZipFile(io.BytesIO(result), "r") as zf:
            slide_xmls = [n for n in zf.namelist() if n.startswith("ppt/slides/slide") and n.endswith(".xml")]
            assert len(slide_xmls) == 4

    def test_none_keywords_handled(self):
        """keywords=None 不崩。"""
        data = _make_demo_data()
        data["keywords"] = None
        result = render_pptx(data)
        assert result.startswith(b"PK\x03\x04")

    def test_no_keywords_key(self):
        """keywords 字段完全缺失。"""
        data = _make_demo_data()
        del data["keywords"]
        result = render_pptx(data)
        assert result.startswith(b"PK\x03\x04")

    def test_adapt_from_flat_structure(self):
        """契约适配层：平铺的 build_report_data 输出能被正确适配成嵌套结构。"""
        flat = {
            "run_id": "run_xxx",
            "session_id": "ses_yyy",
            "status": "SUCCEEDED",
            "from_at": 1000.0,
            "to_at": 2000.0,
            "conclusions": [{"summary": "测试"}],
            "coverage": {},
            "keywords": [],
            "meta": {"model_id": "test"},
        }
        from liveinsight.adapters.report_pptx import _adapt_report_data_v1
        adapted = _adapt_report_data_v1(flat)
        assert "run" in adapted and adapted["run"]["run_id"] == "run_xxx"
        assert "session" in adapted and adapted["session"]["session_id"] == "ses_yyy"

    def test_adapt_passthrough_if_already_nested(self):
        """已有嵌套 run/session 就原样返回（fixture 兼容）。"""
        data = _make_demo_data()
        from liveinsight.adapters.report_pptx import _adapt_report_data_v1
        adapted = _adapt_report_data_v1(data)
        assert adapted is data


# ============================================================
# 稳定性 & 隔离
# ============================================================

class TestPPTXRenderIsolation:
    def test_pure_function_no_side_effect(self):
        """不写文件系统、不改外部状态。"""
        import os
        cwd_before = os.listdir(".")
        render_pptx(_make_demo_data())
        cwd_after = os.listdir(".")
        assert set(cwd_before) == set(cwd_after)

    def test_stream_output(self):
        """支持写入 BytesIO（后续可接 HTTP streaming）。"""
        data = _make_demo_data()
        result = render_pptx(data)
        buf = io.BytesIO(result)
        buf.seek(0, io.SEEK_END)
        assert buf.tell() == len(result)
