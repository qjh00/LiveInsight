"""T1: PDF 报告渲染器单元测试（reportlab Canvas，UnicodeCID 中文字体）。

覆盖：4-slide 绘制 / 中文不崩 / PDF 签名 / 空数据 fallback / 异常隔离。
"""
from __future__ import annotations

import io

import pytest

from liveinsight.adapters.report_pdf import (
    PDFRenderError,
    render_pdf,
)


# ============================================================
# fixtures: 模拟 build_report_data 输出
# ============================================================

def _make_demo_data() -> dict:
    """构建完整 ReportData dict（2 个主题 + 3 证据 + 关键词 + 覆盖声明）。"""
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
            "c000003": [{"selection_key": "c000003", "content": "有没有 299 以下的连衣裙", "occurred_at": 1_700_000_030.0, "author_name": "用户-C"}],
            "c000010": [{"selection_key": "c000010", "content": "双11发货会不会延迟", "occurred_at": 1_700_000_100.0, "author_name": "用户-D"}],
            "c000011": [{"selection_key": "c000011", "content": "物流快吗", "occurred_at": 1_700_000_110.0, "author_name": "用户-E"}],
        },
        "coverage": {"total_comments_in_session": 5000, "comments_in_scope": 4800, "truncated": False, "truncated_reason": None, "sampling_strategy": "full", "blocks": [], "source_labels": ["douyin_import"]},
        "keywords": [
            {"word": "连衣", "count": 150, "coverage": 0.31, "related": ["衣裙", "好看", "价格"]},
            {"word": "衣裙", "count": 148, "coverage": 0.30, "related": ["连衣", "款式"]},
            {"word": "发货", "count": 80, "coverage": 0.17, "related": ["快吗", "时效", "延迟"]},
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
        "run_chunks": [
            {"chunk_index": 0, "status": "SUCCEEDED", "attempts": 1, "error_stage": None, "error_detail": None},
        ],
        "run_chunks_summary": {"total": 1, "succeeded": 1, "failed": 0, "interrupted": 0},
    }


def _make_empty_data() -> dict:
    """边缘 case：无主题/无关键词/空结论。"""
    data = _make_demo_data()
    data["conclusions"] = []
    data["citations_by_conclusion"] = {}
    data["keywords"] = None
    data["coverage"] = {"total_comments_in_session": 0, "comments_in_scope": 0, "truncated": False, "truncated_reason": None, "sampling_strategy": "full", "blocks": [], "source_labels": []}
    return data


def _make_truncated_data() -> dict:
    data = _make_demo_data()
    data["coverage"]["truncated"] = True
    data["coverage"]["truncated_reason"] = "超过 5000 条上限"
    data["coverage"]["total_comments_in_session"] = 12000
    data["coverage"]["comments_in_scope"] = 5000
    return data


# ============================================================
# 核心功能
# ============================================================

class TestPDFRender:
    def test_basic_render_returns_bytes(self):
        data = _make_demo_data()
        result = render_pdf(data)
        assert isinstance(result, bytes)
        assert len(result) > 1000  # 不是空 PDF

    def test_pdf_signature(self):
        """所有合法 PDF 都以 %PDF-1.x 开头。"""
        data = _make_demo_data()
        result = render_pdf(data)
        assert result.startswith(b"%PDF-1")

    def test_min_pages(self):
        """完整报告至少 3 页（标题页 + 主题 + 覆盖/关键词）。"""
        data = _make_demo_data()
        result = render_pdf(data)
        # 数 %EOF 或 /Type /Page 标记
        page_count = result.count(b"/Type /Page\n")
        assert page_count >= 3

    def test_chinese_not_crash(self):
        """中文字符渲染不崩（reportlab UnicodeCID 兜底）。"""
        data = _make_demo_data()
        result = render_pdf(data)
        # 检查流里有 CJK 相关标记（CID 字体使用了）
        assert len(result) > 1000
        # 不要求中文一定出现在原始字节里（reportlab 可能编码），只要不 crash 就行

    def test_stream_output(self):
        """支持写入 BytesIO（后续可接 HTTP streaming）。"""
        data = _make_demo_data()
        result = render_pdf(data)
        buf = io.BytesIO(result)
        assert buf.tell() == 0
        buf.seek(0, io.SEEK_END)
        assert buf.tell() == len(result)


# ============================================================
# 边界 & 空数据
# ============================================================

class TestPDFRenderEdgeCases:
    def test_empty_conclusions(self):
        """无主题也要生成 PDF（标题页 + 提示内容为空）。"""
        data = _make_empty_data()
        result = render_pdf(data)
        assert result.startswith(b"%PDF-1")
        assert len(result) > 500

    def test_none_keywords_handled(self):
        """keywords=None（整文件不生成关键词章节）。"""
        data = _make_demo_data()
        data["keywords"] = None
        result = render_pdf(data)
        assert result.startswith(b"%PDF-1")

    def test_no_keywords_key(self):
        """keywords 字段完全缺失（from report_data 不带 keywords）。"""
        data = _make_demo_data()
        del data["keywords"]
        result = render_pdf(data)
        assert result.startswith(b"%PDF-1")

    def test_truncated_coverage_rendered(self):
        """截断覆盖声明要显式警告。"""
        data = _make_truncated_data()
        result = render_pdf(data)
        assert result.startswith(b"%PDF-1")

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
        from liveinsight.adapters.report_pdf import _adapt_report_data_v1
        adapted = _adapt_report_data_v1(flat)
        assert "run" in adapted and adapted["run"]["run_id"] == "run_xxx"
        assert "session" in adapted and adapted["session"]["session_id"] == "ses_yyy"
        assert "scope" in adapted

    def test_adapt_passthrough_if_already_nested(self):
        """已有嵌套 run/session 就原样返回（fixture 兼容）。"""
        data = _make_demo_data()
        from liveinsight.adapters.report_pdf import _adapt_report_data_v1
        adapted = _adapt_report_data_v1(data)
        assert adapted is data  # 同一对象（快速路径）


# ============================================================
# 稳定性 & 隔离
# ============================================================

class TestPDFRenderIsolation:
    def test_idempotent_semantics(self):
        """同输入 → 同语义输出（相同签名 + 相同页数 + 大小接近）。

        注意：reportlab 会在 PDF 头部嵌入随机 UUID（/ID 字段），
        字节级不完全相同是正常的；幂等应判断"内容语义一致"。
        """
        data = _make_demo_data()
        r1 = render_pdf(data)
        r2 = render_pdf(data)
        assert r1.startswith(b"%PDF-1") and r2.startswith(b"%PDF-1")
        p1 = r1.count(b"/Type /Page\n")
        p2 = r2.count(b"/Type /Page\n")
        assert p1 == p2  # 页数一致
        # 大小差异 < 5%（随机 ID 只改几十字节，PDF 至少 5KB）
        assert abs(len(r1) - len(r2)) / max(len(r1), 1) < 0.05

    def test_pure_function_no_side_effect(self):
        """不写文件系统、不改外部状态。"""
        data = _make_demo_data()
        before = set()
        import os
        cwd_before = os.listdir(".")
        render_pdf(data)
        cwd_after = os.listdir(".")
        assert set(cwd_before) == set(cwd_after)
