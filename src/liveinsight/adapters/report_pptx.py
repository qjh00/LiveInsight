"""PPT 报告渲染器（python-pptx，固定 4-slide 布局）。

单一职责：消费 build_report_data() 输出的 ReportData dict，
用 python-pptx 生成 4 张固定布局的 .pptx 文件，返回 bytes。

设计约束：
- 纯函数，零副作用（不写文件、不调外部 API）
- 不使用模板文件（硬编码 master 布局，MVP 不做模板编辑器）
- 返回 bytes（pptx 本质是 ZIP，二进制格式）
- 任何字段缺失 / 生成失败都抛 PPTXRenderError（fail-fast）
- 中文字符 python-pptx 原生支持（UTF-8 字符串直接传入即可）
"""
from __future__ import annotations

import io
from datetime import datetime
from typing import Any

from pptx import Presentation
from pptx.util import Inches, Pt, Emu
from pptx.enum.text import PP_ALIGN
from pptx.dml.color import RGBColor
from pptx.slide import Slide


# ============================================================
# 异常
# ============================================================


class PPTXRenderError(Exception):
    """PPTX 渲染异常（fail-fast，不生成半成品）。"""


# ============================================================
# 颜色（与 PDF 标题栏保持一致的配色）
# ============================================================

_DARK = RGBColor(0x2C, 0x3E, 0x50)      # #2C3E50 深蓝
_ACCENT = RGBColor(0xE7, 0x4C, 0x3C)    # #E74C3C 强调红
_MUTED = RGBColor(0x7F, 0x8C, 0x8D)     # #7F8C8D 灰色
_WHITE = RGBColor(0xFF, 0xFF, 0xFF)
_SUCCESS = RGBColor(0x27, 0xAE, 0x60)   # #27AE60 绿


# ============================================================
# 工具
# ============================================================


def _ts_to_str(ts: float | None) -> str:
    if ts is None:
        return "-"
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M")
    except (OSError, ValueError):
        return str(ts)


def _safe_add_textbox(slide: Slide, left, top, width, height, text: str, *,
                      font_size: int = 12, bold: bool = False,
                      color: RGBColor | None = None, align=PP_ALIGN.LEFT) -> None:
    """统一的文本框绘制（避免空 text 导致 python-pptx 行为不一致）。"""
    if not text:
        return
    tb = slide.shapes.add_textbox(left, top, width, height)
    tf = tb.text_frame
    tf.word_wrap = True
    p = tf.paragraphs[0]
    p.alignment = align
    run = p.add_run()
    run.text = text
    run.font.size = Pt(font_size)
    run.font.bold = bold
    if color is not None:
        run.font.color.rgb = color


# ============================================================
# Slide 绘制
# ============================================================


def _slide1_title(prs: Presentation, data: dict) -> None:
    """Slide 1：标题页（大标题 + 元数据列表）。"""
    slide = prs.slides.add_slide(prs.slide_layouts[6])  # 空白 slide

    session = data.get("session", {}) or {}
    run = data.get("run", {}) or {}
    name = session.get("name") or session.get("session_id") or "直播复盘报告"

    # 大字标题
    _safe_add_textbox(slide, Inches(0.7), Inches(1.2), Inches(11), Inches(1.2),
                      name, font_size=36, bold=True, color=_DARK)
    # 强调红下划线
    tb = slide.shapes.add_shape(1, Inches(0.7), Inches(2.6), Inches(4), Pt(4))  # 矩形 = 1
    tb.fill.solid()
    tb.fill.fore_color.rgb = _ACCENT
    tb.line.fill.background()

    # 副标题
    scope = data.get("scope", {}) or {}
    sub = f"{session.get('room_id', '-')} · {session.get('source_type', '-')} · {_ts_to_str(scope.get('from_at'))} → {_ts_to_str(scope.get('to_at'))}"
    _safe_add_textbox(slide, Inches(0.7), Inches(2.9), Inches(11), Inches(0.6),
                      sub, font_size=14, color=_MUTED)

    # 元数据区（左列 + 右列）
    meta_lines = [
        ("会话 ID", str(session.get("session_id", "-"))),
        ("Run ID", str(run.get("run_id", "-"))),
        ("来源", str(session.get("source_type", "-"))),
        ("生成时间", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
    ]
    y = 4.2
    for label, value in meta_lines:
        _safe_add_textbox(slide, Inches(0.7), Inches(y), Inches(2.5), Inches(0.35),
                          f"{label}：", font_size=11, color=_MUTED)
        _safe_add_textbox(slide, Inches(3.2), Inches(y), Inches(9), Inches(0.35),
                          value, font_size=11, color=_DARK)
        y += 0.4


def _slide2_conclusions(prs: Presentation, data: dict) -> None:
    """Slide 2：主题归纳要点（bullet 列表）。"""
    slide = prs.slides.add_slide(prs.slide_layouts[6])

    conclusions = data.get("conclusions") or []

    # 标题栏
    tb = slide.shapes.add_shape(1, 0, 0, Inches(13.333), Inches(0.7))
    tb.fill.solid()
    tb.fill.fore_color.rgb = _DARK
    tb.line.fill.background()
    _safe_add_textbox(slide, Inches(0.4), Inches(0.15), Inches(10), Inches(0.5),
                      f"主题归纳 · 共 {len(conclusions)} 个主题", font_size=22, bold=True, color=_WHITE)

    # 主题 bullet
    y = 1.1
    if not conclusions:
        _safe_add_textbox(slide, Inches(0.5), Inches(y), Inches(12), Inches(0.5),
                          "（本次未识别出可归纳的主题，可能评论量不足或信号弱）",
                          font_size=14, color=_MUTED)
        return

    for idx, con in enumerate(conclusions, 1):
        # 主题序号 + 标题
        summary = con.get("summary") or "(无描述)"
        ekes = con.get("evidence_keys") or []
        _safe_add_textbox(slide, Inches(0.5), Inches(y), Inches(12), Inches(0.4),
                          f"主题 {idx}  ·  {summary}",
                          font_size=14, bold=True, color=_DARK)
        y += 0.38
        # 证据信息
        if ekes:
            _safe_add_textbox(slide, Inches(0.9), Inches(y), Inches(12), Inches(0.3),
                              f"证据数：{len(ekes)} 条  |  Top：{', '.join(ekes[:3])}",
                              font_size=10, color=_MUTED)
            y += 0.35
        y += 0.15

        if y > 6.5:
            break  # 超出 slide 高度时截断（MVP 简化）


def _slide3_keywords_coverage(prs: Presentation, data: dict) -> None:
    """Slide 3：左侧关键词 Top 榜 + 右侧覆盖声明。"""
    slide = prs.slides.add_slide(prs.slide_layouts[6])

    kw = data.get("keywords") or []
    coverage = data.get("coverage", {}) or {}

    # 标题栏
    tb = slide.shapes.add_shape(1, 0, 0, Inches(13.333), Inches(0.7))
    tb.fill.solid()
    tb.fill.fore_color.rgb = _DARK
    tb.line.fill.background()
    _safe_add_textbox(slide, Inches(0.4), Inches(0.15), Inches(12), Inches(0.5),
                      "关键词 Top 榜 & 覆盖声明", font_size=22, bold=True, color=_WHITE)

    # 左列：关键词 Top N（最多 15 个）
    _safe_add_textbox(slide, Inches(0.4), Inches(0.95), Inches(6), Inches(0.3),
                      "一、高频关键词 Top 榜", font_size=14, bold=True, color=_DARK)
    if kw:
        kw_top = kw[:15]
        y = 1.3
        for i, item in enumerate(kw_top, 1):
            w = item.get("word", "")
            c = item.get("count", 0)
            cov = (item.get("coverage", 0) or 0)
            related = ", ".join(str(x) for x in (item.get("related") or [])[:3])
            line = f"{i:>2}.  {w:<10}  出现 {c:<4}  覆盖 {cov:.0%}  关联词：{related}"
            _safe_add_textbox(slide, Inches(0.4), Inches(y), Inches(6.3), Inches(0.28),
                              line, font_size=9, color=_DARK)
            y += 0.3
            if y > 6.8:
                break
    else:
        _safe_add_textbox(slide, Inches(0.4), Inches(1.3), Inches(6), Inches(0.3),
                          "（本次关键词统计不可用）", font_size=10, color=_MUTED)

    # 右列：覆盖声明
    _safe_add_textbox(slide, Inches(7.0), Inches(0.95), Inches(6), Inches(0.3),
                      "二、覆盖声明", font_size=14, bold=True, color=_DARK)
    rows = [
        ("会话评论总量", f"{coverage.get('total_comments_in_session', 0):,}"),
        ("本次分析覆盖", f"{coverage.get('comments_in_scope', 0):,}"),
        ("采样策略", str(coverage.get("sampling_strategy", "-"))),
        ("截断", "⚠ 是" if coverage.get("truncated") else "否"),
        ("截断原因", str(coverage.get("truncated_reason") or "无")),
        ("来源标签", ", ".join(str(x) for x in (coverage.get("source_labels") or [])) or "-"),
    ]
    y = 1.3
    for label, val in rows:
        _safe_add_textbox(slide, Inches(7.0), Inches(y), Inches(3), Inches(0.28),
                          label + "：", font_size=10, color=_MUTED)
        _safe_add_textbox(slide, Inches(10.0), Inches(y), Inches(3), Inches(0.28),
                          str(val), font_size=10, color=_DARK)
        y += 0.33


def _slide4_meta(prs: Presentation, data: dict) -> None:
    """Slide 4：运行元数据（小字，工程化信息 + 声明）。"""
    slide = prs.slides.add_slide(prs.slide_layouts[6])

    meta = data.get("meta", {}) or {}
    run = data.get("run", {}) or {}
    chunks = data.get("run_chunks_summary", {}) or {}

    # 标题栏
    tb = slide.shapes.add_shape(1, 0, 0, Inches(13.333), Inches(0.7))
    tb.fill.solid()
    tb.fill.fore_color.rgb = _DARK
    tb.line.fill.background()
    _safe_add_textbox(slide, Inches(0.4), Inches(0.15), Inches(12), Inches(0.5),
                      "运行元数据", font_size=22, bold=True, color=_WHITE)

    # Run 基础
    _safe_add_textbox(slide, Inches(0.5), Inches(1.0), Inches(12), Inches(0.3),
                      "Run 基础", font_size=13, bold=True, color=_DARK)
    y = 1.4
    for label, val in [
        ("Run ID", str(run.get("run_id", "-"))),
        ("状态", str(run.get("status", "-"))),
        ("处理耗时", f"{meta.get('duration_ms', 0) / 1000:.1f} 秒"),
    ]:
        _safe_add_textbox(slide, Inches(0.5), Inches(y), Inches(3), Inches(0.28),
                          label + "：", font_size=10, color=_MUTED)
        _safe_add_textbox(slide, Inches(3.5), Inches(y), Inches(9), Inches(0.28),
                          str(val), font_size=10, color=_DARK)
        y += 0.32

    y += 0.2
    _safe_add_textbox(slide, Inches(0.5), Inches(y), Inches(12), Inches(0.3),
                      "模型 & 提示词", font_size=13, bold=True, color=_DARK)
    y += 0.4
    for label, val in [
        ("模型 ID", str(meta.get("model_id", "-"))),
        ("Prompt ID", str(meta.get("prompt_id", "-"))),
        ("Prompt 版本", str(meta.get("prompt_version", "-"))),
        ("Prompt SHA-256", str(meta.get("prompt_sha256", "-"))[:24]),
    ]:
        _safe_add_textbox(slide, Inches(0.5), Inches(y), Inches(3), Inches(0.28),
                          label + "：", font_size=10, color=_MUTED)
        _safe_add_textbox(slide, Inches(3.5), Inches(y), Inches(9), Inches(0.28),
                          str(val), font_size=10, color=_DARK)
        y += 0.32

    y += 0.2
    _safe_add_textbox(slide, Inches(0.5), Inches(y), Inches(12), Inches(0.3),
                      "Chunk 执行", font_size=13, bold=True, color=_DARK)
    y += 0.4
    for label, val in [
        ("总 Chunks", str(chunks.get("total", 0))),
        ("成功", str(chunks.get("succeeded", 0))),
        ("失败", str(chunks.get("failed", 0))),
        ("中断", str(chunks.get("interrupted", 0))),
    ]:
        _safe_add_textbox(slide, Inches(0.5), Inches(y), Inches(3), Inches(0.28),
                          label + "：", font_size=10, color=_MUTED)
        _safe_add_textbox(slide, Inches(3.5), Inches(y), Inches(9), Inches(0.28),
                          str(val), font_size=10, color=_DARK)
        y += 0.32

    # 声明
    y += 1.0
    _safe_add_textbox(slide, Inches(0.5), Inches(y), Inches(12.3), Inches(0.5),
                      "声明：本 PPT 由确定性代码渲染生成，不调用任何大模型；AI 结论已固化于 Run Snapshot 中。",
                      font_size=9, color=_MUTED)


# ============================================================
# 契约适配层（同 report_pdf.py，独立复制避免循环导入）
# ============================================================


def _adapt_report_data_v1(data: dict) -> dict:
    """把真实 build_report_data() 平铺输出打包成渲染器期望的嵌套结构。"""
    if "run" in data and "session" in data:
        return data
    result: dict = dict(data)
    result["run"] = {
        "run_id": data.get("run_id", ""),
        "status": data.get("status", ""),
        "from_at": data.get("from_at"),
        "to_at": data.get("to_at"),
        "run_type": data.get("run_type"),
        "total_in_range": data.get("total_in_range"),
        "analyzed_count": data.get("analyzed_count"),
        "chunk_count": (data.get("meta") or {}).get("chunk_count"),
        "duration_ms": (data.get("meta") or {}).get("duration_ms"),
        "session_id": data.get("session_id", ""),
    }
    result["session"] = {
        "session_id": data.get("session_id", ""),
        "name": data.get("session_id", ""),
        "room_id": "",
        "source_type": "",
        "started_at": data.get("from_at"),
        "ended_at": data.get("to_at"),
        "note": None,
        "alias": None,
    }
    result["scope"] = {
        "from_at": data.get("from_at"),
        "to_at": data.get("to_at"),
        "is_full_session": True,
    }
    result["citations_by_conclusion"] = {}
    return result


# ============================================================
# 主入口
# ============================================================


def render_pptx(data: dict) -> bytes:
    """渲染 PPT 报告，返回 bytes（纯函数，零副作用）。

    Args:
        data: build_report_data() 输出的 ReportData dict。

    Returns:
        bytes: 完整 .pptx 文件内容（ZIP 格式）。

    Raises:
        PPTXRenderError: 关键字段缺失 / 生成异常。
    """
    if not isinstance(data, dict):
        raise PPTXRenderError("render_pptx 入参必须是 dict，实际是 %s" % type(data).__name__)

    # 契约适配层：真实 build_report_data 输出是平铺字段
    data = _adapt_report_data_v1(data)

    # fail-fast
    if "run" not in data or "session" not in data:
        raise PPTXRenderError("契约适配后仍缺 run/session 字段")

    try:
        prs = Presentation()  # 默认 16:9 宽屏（Inches(13.333) × Inches(7.5)）
        # 显式设置为 16:9（默认值，但显式写出避免依赖版本差异）
        prs.slide_width = Inches(13.333)
        prs.slide_height = Inches(7.5)

        _slide1_title(prs, data)
        _slide2_conclusions(prs, data)
        _slide3_keywords_coverage(prs, data)
        _slide4_meta(prs, data)

        buf = io.BytesIO()
        prs.save(buf)
        return buf.getvalue()
    except PPTXRenderError:
        raise
    except Exception as exc:  # noqa: BLE001 - 兜底生成异常
        raise PPTXRenderError(f"PPTX 生成异常：{exc}") from exc
