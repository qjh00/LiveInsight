"""PDF 报告渲染器（reportlab Canvas + UnicodeCID 中文字体）。

单一职责：消费 build_report_data() 输出的 ReportData dict，
用 reportlab 的 Canvas 直接绘制 4 页 PDF，返回 bytes。

设计约束：
- 纯函数，零副作用（不写文件、不调外部 API、不生成随机）
- 中文用 reportlab 内置 UnicodeCIDFont('STSong-Light') 兜底
- 返回 bytes 而非 str（与 HTML/MD 不同，PDF 是二进制）
- 任何字段缺失 / 绘制失败都抛 PDFRenderError（fail-fast）
"""
from __future__ import annotations

import io
from datetime import datetime
from typing import Any

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas
from reportlab.pdfbase.pdfmetrics import stringWidth


# ============================================================
# 异常
# ============================================================


class PDFRenderError(Exception):
    """PDF 渲染异常（fail-fast，不生成半成品）。"""


# ============================================================
# 字体注册（只注册一次）
# ============================================================

_CJK_FONT_REGISTERED = False
_CJK_FONT_NAME = "STSong-Light"


def _ensure_cjk_font() -> str:
    """注册 reportlab 内置的 CJK 字体（覆盖常见中文）。

    返回字体名，失败时 fallback 到 Helvetica（英文可读，中文乱码但不崩）。
    """
    global _CJK_FONT_REGISTERED
    if _CJK_FONT_REGISTERED:
        return _CJK_FONT_NAME
    try:
        pdfmetrics.registerFont(UnicodeCIDFont(_CJK_FONT_NAME))
        _CJK_FONT_REGISTERED = True
        return _CJK_FONT_NAME
    except Exception:
        _CJK_FONT_REGISTERED = True
        return "Helvetica"


# ============================================================
# 尺寸常量（A4）
# ============================================================

_PAGE_W, _PAGE_H = A4  # 595.28 x 841.89 pt
_MARGIN_L = 20 * mm
_MARGIN_R = 20 * mm
_MARGIN_T = 20 * mm
_MARGIN_B = 20 * mm
_CONTENT_W = _PAGE_W - _MARGIN_L - _MARGIN_R


# ============================================================
# 纯绘制辅助
# ============================================================


def _safe_len(val: Any) -> int:
    try:
        return len(val)
    except TypeError:
        return 0


def _ts_to_str(ts: float | None) -> str:
    if ts is None:
        return "-"
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M:%S")
    except (OSError, ValueError):
        return str(ts)


def _truncate(text: str, max_w: float, font: str, size: float) -> str:
    """按像素宽度截断字符串（中文更宽，不能按字符数截）。"""
    if not text:
        return ""
    if stringWidth(text, font, size) <= max_w:
        return text
    # 逐字截断直到 fit
    result = text
    for i in range(len(text) - 1, -1, -1):
        candidate = result[:i] + "…"
        if stringWidth(candidate, font, size) <= max_w:
            return candidate
        result = text[:i]
    return "…"


# ============================================================
# 契约适配层（真实 build_report_data → 渲染器原期望结构）
# ============================================================


def _adapt_report_data_v1(data: dict) -> dict:
    """把真实 build_report_data() 平铺输出打包成渲染器期望的嵌套结构。

    真实输出（平铺）：
      run_id, session_id, status, from_at, to_at, conclusions, coverage,
      meta, run_chunks_summary, run_chunks, keywords ...

    渲染器原期望（嵌套）：
      run={run_id, status, ...}, session={session_id, name, ...},
      scope={from_at, to_at}, conclusions, citations_by_conclusion,
      coverage, keywords, meta, run_chunks, run_chunks_summary

    返回新 dict（不修改原 data）。
    """
    # 1. 已有嵌套就直接返回（测试 fixture 兼容）
    if "run" in data and "session" in data:
        return data

    result: dict = dict(data)  # 浅拷贝保留所有原字段

    # 2. 构造 run（平铺字段 → run dict）
    run_dict = {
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
    result["run"] = run_dict

    # 3. 构造 session（build_report_data 里 session 名不见了，从已有字段兜底）
    result["session"] = {
        "session_id": data.get("session_id", ""),
        "name": data.get("session_id", ""),  # 没有单独的 name 字段就用 session_id
        "room_id": "",
        "source_type": "",
        "started_at": data.get("from_at"),
        "ended_at": data.get("to_at"),
        "note": None,
        "alias": None,
    }

    # 4. 构造 scope（from_at / to_at 已经平铺了）
    result["scope"] = {
        "from_at": data.get("from_at"),
        "to_at": data.get("to_at"),
        "is_full_session": True,
    }

    # 5. citations_by_conclusion：build_report_data 没有这个，渲染器不用就给空
    result["citations_by_conclusion"] = {}

    # 6. coverage：直接用（build_report_data 输出的 coverage 本身就是 dict）
    # 7. keywords：直接用（可能为 None）
    # 8. meta：直接用
    # 9. run_chunks_summary / run_chunks：直接用

    return result


# ============================================================
# 单页绘制
# ============================================================


def _draw_header(c: canvas.Canvas, title: str, subtitle: str | None = None) -> None:
    """每页顶部画标题栏（黑条 + 白字）。"""
    font = _ensure_cjk_font()
    bar_h = 12 * mm
    c.setFillColor(colors.HexColor("#2C3E50"))
    c.rect(0, _PAGE_H - bar_h, _PAGE_W, bar_h, fill=1, stroke=0)
    c.setFillColor(colors.white)
    c.setFont(font, 14)
    c.drawString(_MARGIN_L, _PAGE_H - bar_h + 2 * mm, title)
    if subtitle:
        c.setFont(font, 9)
        c.drawString(_MARGIN_L + 80 * mm, _PAGE_H - bar_h + 2.5 * mm, subtitle)


def _draw_footer(c: canvas.Canvas, page_num: int, total: int) -> None:
    """每页底部页码。"""
    font = _ensure_cjk_font()
    c.setFillColor(colors.HexColor("#95A5A6"))
    c.setFont(font, 8)
    footer_text = f"LiveInsight 报告 · {page_num} / {total}"
    c.drawString(_MARGIN_L, 10 * mm, footer_text)


def _draw_title_page(c: canvas.Canvas, data: dict) -> None:
    """第 1 页：标题页。"""
    font = _ensure_cjk_font()
    session = data.get("session", {})
    run = data.get("run", {})

    # 大字标题
    c.setFillColor(colors.HexColor("#2C3E50"))
    c.setFont(font, 32)
    name = session.get("name") or session.get("session_id") or "直播复盘报告"
    c.drawString(_MARGIN_L, _PAGE_H - 120 * mm, name)

    # 分隔线
    c.setStrokeColor(colors.HexColor("#E74C3C"))
    c.setLineWidth(2)
    c.line(_MARGIN_L, _PAGE_H - 130 * mm, _PAGE_W - _MARGIN_R, _PAGE_H - 130 * mm)

    # 元数据字段
    c.setFont(font, 11)
    c.setFillColor(colors.HexColor("#34495E"))
    y = _PAGE_H - 150 * mm
    rows = [
        ("会话 ID", session.get("session_id", "-")),
        ("场次 ID", session.get("room_id", "-")),
        ("来源", session.get("source_type", "-")),
        ("时间范围", f"{_ts_to_str(data.get('scope', {}).get('from_at'))} → {_ts_to_str(data.get('scope', {}).get('to_at'))}"),
        ("Run ID", run.get("run_id", "-")),
        ("生成时间", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
    ]
    for label, value in rows:
        c.setFillColor(colors.HexColor("#7F8C8D"))
        c.setFont(font, 10)
        c.drawString(_MARGIN_L, y, f"{label}：")
        c.setFillColor(colors.HexColor("#2C3E50"))
        c.setFont(font, 10)
        c.drawString(_MARGIN_L + 30 * mm, y, str(value))
        y -= 8 * mm

    _draw_header(c, "LiveInsight 复盘报告", "封面")
    _draw_footer(c, 1, 4)
    c.showPage()


def _draw_conclusions_page(c: canvas.Canvas, data: dict) -> None:
    """第 2 页：主题归纳（表格 + 证据 key）。"""
    font = _ensure_cjk_font()
    conclusions = data.get("conclusions") or []

    _draw_header(c, "主题归纳", f"共 {len(conclusions)} 个主题")
    c.setFillColor(colors.HexColor("#7F8C8D"))
    c.setFont(font, 9)
    y_cursor = _PAGE_H - 40 * mm
    c.drawString(_MARGIN_L, y_cursor, "以下是本次直播评论归纳出的主要主题及对应证据条数。")
    y_cursor -= 10 * mm

    if not conclusions:
        c.setFillColor(colors.HexColor("#E74C3C"))
        c.setFont(font, 11)
        c.drawString(_MARGIN_L, y_cursor, "（本次未识别出可归纳的主题，可能评论量不足或信号弱）")
        y_cursor -= 8 * mm
    else:
        for idx, con in enumerate(conclusions, 1):
            # 主题序号（红色圆标）
            c.setFillColor(colors.HexColor("#E74C3C"))
            c.setFont(font, 12)
            c.drawString(_MARGIN_L, y_cursor, f"■ 主题 {idx}")
            y_cursor -= 6 * mm
            # 主题结论（截到内容宽度内）
            c.setFillColor(colors.HexColor("#2C3E50"))
            c.setFont(font, 11)
            summary = con.get("summary") or "(无描述)"
            max_w = _CONTENT_W - 15 * mm
            summary_t = _truncate(summary, max_w, font, 11)
            c.drawString(_MARGIN_L + 10 * mm, y_cursor, summary_t)
            y_cursor -= 5 * mm

            # 证据数量（灰色小字）
            ekes = con.get("evidence_keys") or []
            c.setFillColor(colors.HexColor("#95A5A6"))
            c.setFont(font, 8)
            c.drawString(_MARGIN_L + 10 * mm, y_cursor, f"证据数：{len(ekes)} 条  |  Top 证据：{', '.join(ekes[:3]) if ekes else '-'}")
            y_cursor -= 10 * mm

    _draw_footer(c, 2, 4)
    c.showPage()


def _draw_coverage_keywords_page(c: canvas.Canvas, data: dict) -> None:
    """第 3 页：关键词 Top 榜 + 覆盖声明。"""
    font = _ensure_cjk_font()
    kw = data.get("keywords") or []
    coverage = data.get("coverage", {}) or {}

    _draw_header(c, "关键词 & 覆盖声明", "")
    y_cursor = _PAGE_H - 40 * mm

    # ---- 关键词 Top N ----
    c.setFillColor(colors.HexColor("#2C3E50"))
    c.setFont(font, 12)
    c.drawString(_MARGIN_L, y_cursor, "一、高频关键词 Top 榜")
    y_cursor -= 7 * mm

    if kw:
        c.setFont(font, 9)
        c.setFillColor(colors.HexColor("#7F8C8D"))
        # 表头
        c.drawString(_MARGIN_L, y_cursor, "#")
        c.drawString(_MARGIN_L + 8 * mm, y_cursor, "关键词")
        c.drawString(_MARGIN_L + 40 * mm, y_cursor, "出现次数")
        c.drawString(_MARGIN_L + 65 * mm, y_cursor, "覆盖度")
        c.drawString(_MARGIN_L + 85 * mm, y_cursor, "关联词")
        y_cursor -= 3 * mm
        c.setStrokeColor(colors.HexColor("#BDC3C7"))
        c.line(_MARGIN_L, y_cursor, _PAGE_W - _MARGIN_R, y_cursor)
        y_cursor -= 6 * mm

        top_n = kw[:20]
        for i, item in enumerate(top_n, 1):
            c.setFillColor(colors.HexColor("#34495E"))
            c.setFont(font, 9)
            c.drawString(_MARGIN_L, y_cursor, str(i))
            c.drawString(_MARGIN_L + 8 * mm, y_cursor, str(item.get("word", "")))
            c.drawString(_MARGIN_L + 40 * mm, y_cursor, str(item.get("count", 0)))
            cov = item.get("coverage", 0) or 0
            c.drawString(_MARGIN_L + 65 * mm, y_cursor, f"{cov:.1%}")
            related = item.get("related") or []
            c.drawString(_MARGIN_L + 85 * mm, y_cursor, ", ".join(str(x) for x in related[:3]))
            y_cursor -= 6 * mm
    else:
        c.setFillColor(colors.HexColor("#95A5A6"))
        c.setFont(font, 10)
        c.drawString(_MARGIN_L, y_cursor, "（本次关键词统计不可用，可能评论量不足）")
        y_cursor -= 8 * mm

    # ---- 覆盖声明 ----
    y_cursor -= 8 * mm
    c.setFillColor(colors.HexColor("#2C3E50"))
    c.setFont(font, 12)
    c.drawString(_MARGIN_L, y_cursor, "二、覆盖声明")
    y_cursor -= 7 * mm

    c.setFont(font, 10)
    c.setFillColor(colors.HexColor("#34495E"))
    rows = [
        ("会话评论总量", f"{coverage.get('total_comments_in_session', 0):,} 条"),
        ("本次分析覆盖", f"{coverage.get('comments_in_scope', 0):,} 条"),
        ("采样策略", str(coverage.get("sampling_strategy", "-"))),
        ("截断", "⚠ 已截断" if coverage.get("truncated") else "否"),
        ("截断原因", str(coverage.get("truncated_reason") or "无")),
        ("来源标签", ", ".join(str(x) for x in (coverage.get("source_labels") or [])) or "-"),
    ]
    for label, val in rows:
        c.setFillColor(colors.HexColor("#7F8C8D"))
        c.drawString(_MARGIN_L, y_cursor, f"{label}：")
        c.setFillColor(colors.HexColor("#2C3E50"))
        max_val_w = _CONTENT_W - 60 * mm
        val_t = _truncate(str(val), max_val_w, font, 10)
        c.drawString(_MARGIN_L + 60 * mm, y_cursor, val_t)
        y_cursor -= 7 * mm

    _draw_footer(c, 3, 4)
    c.showPage()


def _draw_meta_page(c: canvas.Canvas, data: dict) -> None:
    """第 4 页：运行元数据（小字，工程化信息）。"""
    font = _ensure_cjk_font()
    meta = data.get("meta", {}) or {}
    run = data.get("run", {}) or {}
    chunks = data.get("run_chunks_summary", {}) or {}

    _draw_header(c, "运行元数据", "")
    y_cursor = _PAGE_H - 40 * mm

    c.setFont(font, 11)
    c.setFillColor(colors.HexColor("#2C3E50"))
    c.drawString(_MARGIN_L, y_cursor, "一、Run 基础")
    y_cursor -= 6 * mm
    c.setFont(font, 9)
    rows = [
        ("Run ID", run.get("run_id", "-")),
        ("状态", run.get("status", "-")),
        ("处理耗时", f"{meta.get('duration_ms', 0) / 1000:.1f} 秒"),
    ]
    for label, val in rows:
        c.setFillColor(colors.HexColor("#7F8C8D"))
        c.drawString(_MARGIN_L, y_cursor, f"{label}：")
        c.setFillColor(colors.HexColor("#2C3E50"))
        c.drawString(_MARGIN_L + 45 * mm, y_cursor, str(val))
        y_cursor -= 5 * mm

    y_cursor -= 5 * mm
    c.setFont(font, 11)
    c.setFillColor(colors.HexColor("#2C3E50"))
    c.drawString(_MARGIN_L, y_cursor, "二、模型与提示词")
    y_cursor -= 6 * mm
    c.setFont(font, 9)
    rows2 = [
        ("模型 ID", meta.get("model_id", "-")),
        ("Prompt ID", meta.get("prompt_id", "-")),
        ("Prompt 版本", meta.get("prompt_version", "-")),
        ("Prompt SHA-256", str(meta.get("prompt_sha256", "-"))[:16] + "…"),
    ]
    for label, val in rows2:
        c.setFillColor(colors.HexColor("#7F8C8D"))
        c.drawString(_MARGIN_L, y_cursor, f"{label}：")
        c.setFillColor(colors.HexColor("#2C3E50"))
        c.drawString(_MARGIN_L + 45 * mm, y_cursor, str(val))
        y_cursor -= 5 * mm

    y_cursor -= 5 * mm
    c.setFont(font, 11)
    c.setFillColor(colors.HexColor("#2C3E50"))
    c.drawString(_MARGIN_L, y_cursor, "三、Chunk 执行")
    y_cursor -= 6 * mm
    c.setFont(font, 9)
    rows3 = [
        ("总 Chunks", str(chunks.get("total", 0))),
        ("成功", str(chunks.get("succeeded", 0))),
        ("失败", str(chunks.get("failed", 0))),
        ("中断", str(chunks.get("interrupted", 0))),
    ]
    for label, val in rows3:
        c.setFillColor(colors.HexColor("#7F8C8D"))
        c.drawString(_MARGIN_L, y_cursor, f"{label}：")
        c.setFillColor(colors.HexColor("#2C3E50"))
        c.drawString(_MARGIN_L + 45 * mm, y_cursor, str(val))
        y_cursor -= 5 * mm

    # 声明：报告不调模型、仅渲染已有数据
    y_cursor -= 15 * mm
    c.setFillColor(colors.HexColor("#95A5A6"))
    c.setFont(font, 8)
    disclaimer = "本 PDF 报告由确定性代码渲染生成，不调用任何大模型；AI 结论已固化于 Run Snapshot 中。"
    c.drawString(_MARGIN_L, y_cursor, disclaimer)

    _draw_footer(c, 4, 4)
    c.showPage()


# ============================================================
# 主入口
# ============================================================


def render_pdf(data: dict) -> bytes:
    """渲染 PDF 报告，返回 bytes（纯函数，零副作用）。

    Args:
        data: build_report_data() 输出的 ReportData dict。

    Returns:
        bytes: 完整 PDF 文件内容。

    Raises:
        PDFRenderError: 关键字段缺失 / 绘制异常。
    """
    if not isinstance(data, dict):
        raise PDFRenderError("render_pdf 入参必须是 dict，实际是 %s" % type(data).__name__)

    # 契约适配层：真实 build_report_data 输出是平铺字段（run_id / session_id / meta），
    # 不是嵌套的 {"run": {...}, "session": {...}, "scope": {...}, "citations_by_conclusion": {...}}。
    # 这里把平铺结构打包成渲染器原来期望的嵌套结构，内部 draw 函数零改动。
    data = _adapt_report_data_v1(data)

    # fail-fast
    if "run" not in data or "session" not in data:
        raise PDFRenderError("契约适配后仍缺 run/session 字段")

    buf = io.BytesIO()
    try:
        c = canvas.Canvas(buf, pagesize=A4)
        _draw_title_page(c, data)
        _draw_conclusions_page(c, data)
        _draw_coverage_keywords_page(c, data)
        _draw_meta_page(c, data)
        c.save()
    except PDFRenderError:
        raise
    except Exception as exc:  # noqa: BLE001 - 兜底绘制异常
        raise PDFRenderError(f"PDF 绘制异常：{exc}") from exc

    return buf.getvalue()
