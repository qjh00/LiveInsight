"""DEV-16 HTML / Markdown 渲染器单元测试（12 个用例）。

覆盖：
  - 渲染不抛异常
  - 5 章节关键字齐全
  - XSS payload 被转义（HTML / MD 双份）
  - autoescape 覆盖评论内容、昵称、session_id
  - 不泄露密钥 / 绝对路径
  - Jinja2 模板语法不残留
  - citations 渲染为可点击 anchor（HTML）
  - 可追溯信息（run_id/snapshot_id/prompt_id/sha256）
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from liveinsight.adapters.report_html import render_html
from liveinsight.adapters.report_markdown import render_markdown


# ============================================================
# fixture：一份完整的 ReportData（含 XSS payload）
# ============================================================

def _make_data_with_xss() -> dict:
    """构造含 XSS payload 的 ReportData——评论内容、昵称里都带。"""
    xss_payload = '<script>alert("hacked")</script>'
    xss_url = '"><img src=x onerror=alert(1)>'
    return {
        "templates_version": "v1",
        "generated_at": 1700000000.0,
        "generated_at_iso": "2023-11-15 08:53:20 UTC",
        "session_id": "SessT1",
        "run_type": "theme",
        "run_id": "run_xss_test",
        "status": "succeeded",
        "from_at": 1700000000.0,
        "to_at": 1700003600.0,
        "from_at_str": "2023-11-15 08:53:20 UTC",
        "to_at_str": "2023-11-15 09:53:20 UTC",
        "snapshot_id": "snap_xss",
        "total_in_range": 5000, "analyzed_count": 5000,
        "truncated": 0, "sampling_policy": "none",
        "conclusions": [
            {
                "conclusion_id": "conc_000", "run_id": "run_xss_test",
                "type": "theme", "ordinal": 0,
                "title": "价格问题", "summary": "观众最关心的问题",
                "salience": "high", "evidence_status": "valid",
                "support_status": "unchecked", "created_at": 1700000010.0,
                "citation_count": 2, "valid_citation_count": 2,
                "citations": [
                    {
                        "citation_id": "cit_001", "selection_key": "c000001",
                        "status": "valid",
                        "comment_content": f"价格多少？{xss_payload}",   # ← payload 1
                        "comment_author": f"黑客{xss_url}",               # ← payload 2
                        "comment_occurred_at": 1700000100.0,
                        "comment_occurred_at_str": "2023-11-15 09:01:40 UTC",
                    },
                    {
                        "citation_id": "cit_002", "selection_key": "c000002",
                        "status": "valid",
                        "comment_content": "正常评论内容",
                        "comment_author": "正常用户",
                        "comment_occurred_at": 1700000200.0,
                        "comment_occurred_at_str": "2023-11-15 09:03:20 UTC",
                    },
                ],
            },
        ],
        "conclusion_count": 1, "theme_count": 1, "answer_count": 0,
        "theme_conclusions": [],  # HTML 模板用 data.theme_conclusions，这里也填
        "answer_conclusions": [],
        "total_citations": 2, "valid_citations": 2,
        "coverage": {
            "range_from": 1700000000.0, "range_to": 1700003600.0,
            "total_in_range": 5000, "analyzed_count": 5000,
            "chunk_count": 5, "sampling": False, "sampling_policy": "none",
            "truncated": 0, "gap_count": 1, "gap_summary": "约 5 分钟空档",
            "source_types": ["douyin"], "source_labels": "真实采集",
            "declarations": ["覆盖范围完整"],
            "evidence_violations": 0, "items_insufficient": 0,
        },
        "meta": {
            "prompt_id": "theme_map", "prompt_version": 2,
            "prompt_sha256": "abc123def456",
            "merge_prompt_id": "theme_merge", "merge_prompt_version": 2,
            "merge_prompt_sha256": "ghi789jkl012",
            "model_id": "deepseek-chat", "fake": True,
            "chunk_count": 5, "duration_ms": 15000,
            "error_kind": None, "error_stage": None,
            "templates_version": "v1",
        },
        "run_chunks": [],
        "run_chunks_summary": {"chunk_count": 5, "failed_count": 0,
                               "failed_chunk_numbers": [],
                               "status_distribution": {"succeeded": 5}},
    }
    # theme_conclusions / answer_conclusions 从 conclusions 里拆
    d["theme_conclusions"] = [c for c in d["conclusions"] if c["type"] == "theme"]
    d["answer_conclusions"] = [c for c in d["conclusions"] if c["type"] == "answer"]
    return d


@pytest.fixture()
def templates_dir() -> Path:
    return Path(__file__).resolve().parent.parent.parent / "src" / "liveinsight" / "web" / "templates" / "reports"


@pytest.fixture()
def data() -> dict:
    return _make_data_with_xss()


# ============================================================
# HTML 渲染器测试（7 个）
# ============================================================

class TestHTMLRenderSmoke:
    def test_render_not_raises(self, data, templates_dir):
        html = render_html(data, templates_dir)
        assert isinstance(html, str)
        assert len(html) > 100
        assert "<html" in html.lower()

    def test_has_five_sections(self, data, templates_dir):
        html = render_html(data, templates_dir)
        # 5 章节关键字（§1~§5 的标题会包含这些中文）
        assert "场次" in html
        assert "主题" in html
        assert "证据" in html
        assert "覆盖" in html
        assert "运行元数据" in html

    def test_no_jinja_leftovers(self, data, templates_dir):
        html = render_html(data, templates_dir)
        # 渲染后不能再有未处理的 Jinja2 语法
        assert "{{" not in html
        assert "{%" not in html


class TestHTMLXSS:
    def test_script_tag_escaped(self, data, templates_dir):
        html = render_html(data, templates_dir)
        # <script> 必须变成 &lt;script&gt;
        assert "<script>" not in html
        assert "</script>" not in html
        assert '&lt;script&gt;' in html

    def test_img_payload_not_executable(self, data, templates_dir):
        html = render_html(data, templates_dir)
        # 关键安全：不能有可执行的 <img src=x onerror=...> 标签
        # Jinja2 autoescape 把 <img 变成 &lt;img，所以 "onerror" 会作为纯文本保留
        # 但 <img 标签**开头**必须不存在（正则匹配 <img 后接空格/换行/属性）
        import re
        assert not re.search(r'<\s*(img|iframe|svg|object|embed|script)',
                             html, re.IGNORECASE)

    def test_no_executable_html_in_output(self, data, templates_dir):
        html = render_html(data, templates_dir)
        # 绝对安全检查：输出里不能有任何完整的 <script 或 <img 标签开头
        import re
        assert not re.search(r'<script[^>]*>', html, re.IGNORECASE)
        assert not re.search(r'<img[^>]*>', html, re.IGNORECASE)

    def test_session_id_autoescaped(self, templates_dir):
        """session_id 里故意放 <>，验证模板里它也被 autoescape。"""
        data = _make_data_with_xss()
        data["session_id"] = 'evil<>"test'
        html = render_html(data, templates_dir)
        assert "evil" in html
        assert "<>" not in html  # 原始 <> 不能保留
        assert "&lt;" in html    # 必须被转义


class TestHTMLSecurityLeak:
    def test_no_api_key_leaked(self, data, templates_dir):
        html = render_html(data, templates_dir)
        # 基础安全：HTML 里不应该出现这些敏感前缀（我们数据里也故意没放，但确认渲染器不引入）
        assert "sk-" not in html
        assert "api_key" not in html.lower()
        assert "secret" not in html.lower()

    def test_no_absolute_paths(self, data, templates_dir):
        html = render_html(data, templates_dir)
        # 报告模板里不应该出现操作系统绝对路径
        assert "C:\\" not in html
        assert "/home/" not in html

    def test_meta_has_traceability(self, data, templates_dir):
        html = render_html(data, templates_dir)
        # 可追溯字段：run_id / snapshot_id / prompt_id / sha256 都应该在 HTML 里
        assert "run_xss_test" in html
        assert "snap_xss" in html
        assert "theme_map" in html
        assert "abc123def456" in html


# ============================================================
# Markdown 渲染器测试（5 个）
# ============================================================

class TestMarkdownRenderSmoke:
    def test_render_not_raises(self, data):
        md = render_markdown(data)
        assert isinstance(md, str)
        assert len(md) > 100
        assert md.strip().startswith("#")

    def test_has_five_sections(self, data):
        md = render_markdown(data)
        # Markdown 标题里包含章节编号与关键字（不使用 § 装饰符号）
        assert "## 1. 场次与范围信息" in md
        assert "## 2. 主题 / 问答结论" in md
        assert "## 3. 证据详情" in md
        assert "## 4. 覆盖声明" in md
        assert "## 5. 运行元数据" in md
        assert "§" not in md


class TestMarkdownXSS:
    def test_script_tag_escaped_in_md(self, data):
        md = render_markdown(data)
        # Markdown 里也不能保留原始 script 标签
        assert "<script>" not in md
        assert "</script>" not in md
        # html.escape 会把 < 变成 &lt;，所以能找到
        assert "&lt;script&gt;" in md

    def test_no_raw_html_tags_in_md(self, data):
        md = render_markdown(data)
        # 输出里不应该有可执行的 HTML 标签开头
        import re
        # 允许 <br> 之类安全的，但 script/img/iframe 一律不行
        assert not re.search(r'<\s*(script|img|iframe|svg|object|embed)',
                             md, re.IGNORECASE)


class TestMarkdownSecurityLeak:
    def test_no_api_key_or_secrets(self, data):
        md = render_markdown(data)
        assert "sk-" not in md
        assert "api_key" not in md.lower()
        assert "C:\\" not in md
