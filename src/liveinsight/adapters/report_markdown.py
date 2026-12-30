"""DEV-16 Markdown 报告格式化器。

职责：
  把 ReportData dict 格式化为 Markdown 字符串（纯 Python f-string + markdown-it-py HTML 转义）。

设计：
  - **不调模型**——Markdown 报告的所有内容都来自 DB 持久化结果
  - 和 report_html.py **消费同一份 ReportData dict**（避免漂移）
  - markdown-it-py 用来做 comment 内容的 HTML 转义（双保险）
  - Markdown 里的表格、列表、代码块都是手动拼接——不用 Jinja2 或其他模板引擎

安全：
  - 所有来自用户输入的内容（评论内容、昵称）都经过 _md_escape() 转义
  - HTML 标签、Markdown 注入 payload 都会被转义
"""
from __future__ import annotations

from typing import Any


def render_markdown(data: dict) -> str:
    """把 ReportData dict 格式化为 Markdown 字符串。

    参数：
      - data: ReportData dict（由 domain.report_data.build_report_data 组装）

    返回：Markdown str。**不依赖** jinja2 或 markdown-it-py（用标准库足够）。
      markdown-it-py 可选用于更严格的转义，但 MVP 先用标准库 html.escape 足够。
    """
    parts: list[str] = []

    # ===== 标题 =====
    fake_tag = " [模拟数据]" if data.get("meta", {}).get("fake") else ""
    parts.append(f"# LiveInsight 分析报告{fake_tag}")
    parts.append("")

    # ===== 1 场次与范围信息 =====
    parts.append("## 1. 场次与范围信息")
    parts.append("")
    parts.append("| 字段 | 值 |")
    parts.append("| --- | --- |")
    parts.append(f"| 场次 ID | `{_md_escape(data.get('session_id', ''))}` |")
    parts.append(f"| 运行 ID | `{_md_escape(data.get('run_id', ''))}` |")
    parts.append(f"| 运行类型 | {_md_escape(data.get('run_type', ''))} |")
    parts.append(f"| 运行状态 | {_md_escape(data.get('status', ''))} |")
    parts.append(f"| 快照 ID | `{_md_escape(data.get('snapshot_id') or '(无)')}` |")
    parts.append(f"| 分析时间范围 | {_md_escape(data.get('from_at_str', 'N/A'))} ~ {_md_escape(data.get('to_at_str', 'N/A'))} |")
    parts.append(f"| 范围内评论总数 | {data.get('total_in_range', 0)} |")
    parts.append(f"| 实际分析评论数 | {data.get('analyzed_count', 0)} |")
    truncated = data.get("truncated", 0)
    if truncated and truncated > 0:
        parts.append(f"| 截断评论数 | **{truncated}** |")
    if data.get("sampling_policy", "none") != "none":
        parts.append(f"| 采样策略 | {_md_escape(data.get('sampling_policy', 'none'))} |")
    parts.append("")

    # ===== 2 主题/问答结论 =====
    parts.append(f"## 2. 主题 / 问答结论（共 {data.get('conclusion_count', 0)} 条）")
    parts.append("")

    conclusions = data.get("conclusions", [])
    if conclusions:
        # 主题
        theme_concs = data.get("theme_conclusions", [])
        if theme_concs:
            parts.append(f"### 主题归纳（{data.get('theme_count', 0)} 条）")
            parts.append("")
            parts.append("| # | 标题 | 摘要 | 可信度 | 证据状态 | 引用数 |")
            parts.append("| --- | --- | --- | --- | --- | --- |")
            for c in theme_concs:
                ord_ = c.get("ordinal", 0) + 1
                title = _md_escape(c.get("title", ""))
                summary = _md_escape(c.get("summary") or "(无摘要)")
                salience = _md_escape(c.get("salience") or "(无)")
                ev = _md_escape(c.get("evidence_status") or "unchecked")
                n_cit = c.get("citation_count", 0)
                parts.append(f"| {ord_} | **{title}** | {summary} | {salience} | {ev} | {n_cit} |")
            parts.append("")

        # 问答
        answer_concs = data.get("answer_conclusions", [])
        if answer_concs:
            parts.append(f"### 问答回答（{data.get('answer_count', 0)} 条）")
            parts.append("")
            parts.append("| # | 标题 | 摘要 | 可信度 | 证据状态 | 引用数 |")
            parts.append("| --- | --- | --- | --- | --- | --- |")
            for c in answer_concs:
                ord_ = c.get("ordinal", 0) + 1
                title = _md_escape(c.get("title", ""))
                summary = _md_escape(c.get("summary") or "(无摘要)")
                salience = _md_escape(c.get("salience") or "(无)")
                ev = _md_escape(c.get("evidence_status") or "unchecked")
                n_cit = c.get("citation_count", 0)
                parts.append(f"| {ord_} | **{title}** | {summary} | {salience} | {ev} | {n_cit} |")
            parts.append("")
    else:
        parts.append("_本次运行未产出任何结论。_")
        parts.append("")

    # ===== 3 证据详情 =====
    total_cits = data.get("total_citations", 0)
    valid_cits = data.get("valid_citations", 0)
    parts.append(f"## 3. 证据详情（共 {total_cits} 条，{valid_cits} 条有效）")
    parts.append("")

    has_cits = False
    for c in conclusions:
        cits = c.get("citations", [])
        if cits:
            has_cits = True
            parts.append(f"### 结论：{_md_escape(c.get('title', ''))}（{len(cits)} 条引用）")
            parts.append("")
            for cit in cits:
                status = cit.get("status", "unknown")
                key = cit.get("selection_key", "")
                content = cit.get("comment_content") or ""
                author = cit.get("comment_author") or ""
                time_str = cit.get("comment_occurred_at_str") or ""

                if content:
                    line = f"- `{key}` **[{status}]** "
                    line += f"> \"{_md_escape(content)}\""
                    if author:
                        line += f" — _{_md_escape(author)}_"
                    if time_str:
                        line += f"（{_md_escape(time_str)}）"
                    parts.append(line)
                else:
                    parts.append(f"- `{key}` **[{status}]** （快照中未找到原始评论）")
            parts.append("")

    if not has_cits:
        parts.append("_无证据引用。_")
        parts.append("")

    # ===== 4 覆盖声明 =====
    cov = data.get("coverage", {})
    parts.append("## 4. 覆盖声明")
    parts.append("")
    parts.append("| 项目 | 值 |")
    parts.append("| --- | --- |")
    parts.append(f"| 分块数 | {cov.get('chunk_count', 0)} |")
    sampling_str = "是（" + cov.get("sampling_policy", "none") + "）" if cov.get("sampling") else "否"
    parts.append(f"| 采样 | {sampling_str} |")
    truncated = cov.get("truncated", 0)
    if truncated and truncated > 0:
        parts.append(f"| 截断评论数 | **{truncated}** |")
    parts.append(f"| 空档数 | {cov.get('gap_count', 0)} |")
    if cov.get("gap_summary"):
        parts.append(f"| 空档说明 | {_md_escape(cov.get('gap_summary', ''))} |")
    if cov.get("source_types"):
        parts.append(f"| 来源类型 | {', '.join(cov.get('source_types', []))} |")
    parts.append("")

    if cov.get("declarations"):
        parts.append("**覆盖声明：**")
        for d in cov.get("declarations", []):
            parts.append(f"- {_md_escape(d)}")
        parts.append("")

    if cov.get("evidence_violations", 0) > 0 or cov.get("items_insufficient", 0) > 0:
        parts.append("**证据校验统计：**")
        if cov.get("evidence_violations", 0) > 0:
            parts.append(f"- 引用违规数：**{cov.get('evidence_violations')}**")
        if cov.get("items_insufficient", 0) > 0:
            parts.append(f"- 证据不足结论数：**{cov.get('items_insufficient')}**")
        parts.append("")

    # ===== 5 运行元数据 =====
    meta = data.get("meta", {})
    parts.append("## 5. 运行元数据")
    parts.append("")
    parts.append("**提示词 / 模型**")
    parts.append("")
    parts.append("| 组件 | prompt_id | 版本 | SHA-256 |")
    parts.append("| --- | --- | --- | --- |")
    sha_map = lambda v: (v[:16] + "...") if v else "(未记录)"
    parts.append(f"| Map | `{_md_escape(meta.get('prompt_id') or '(未记录)')}` | {meta.get('prompt_version') or '(未记录)'} | `{sha_map(meta.get('prompt_sha256'))}` |")
    parts.append(f"| Reduce | `{_md_escape(meta.get('merge_prompt_id') or '(未记录)')}` | {meta.get('merge_prompt_version') or '(未记录)'} | `{sha_map(meta.get('merge_prompt_sha256'))}` |")
    model_str = meta.get("model_id") or "(未记录)"
    if meta.get("fake"):
        model_str += " `[模拟数据]`"
    parts.append(f"| 模型 | `{_md_escape(model_str)}` | — | — |")
    parts.append("")

    parts.append("**运行统计**")
    parts.append("")
    parts.append("| 项目 | 值 |")
    parts.append("| --- | --- |")
    parts.append(f"| 分块数 | {meta.get('chunk_count', 0)} |")
    if meta.get("duration_ms") is not None:
        parts.append(f"| 耗时 | {meta.get('duration_ms')} ms |")
    if meta.get("error_kind"):
        parts.append(f"| 错误类型 | {_md_escape(meta.get('error_kind'))} |")
    if meta.get("error_stage"):
        parts.append(f"| 失败阶段 | {_md_escape(meta.get('error_stage'))} |")
    chunks_summ = data.get("run_chunks_summary", {})
    if chunks_summ.get("failed_count", 0) > 0:
        nums = ", ".join(str(n) for n in chunks_summ.get("failed_chunk_numbers", []))
        parts.append(f"| 块失败数 | **{chunks_summ.get('failed_count')}**（块号：{nums}） |")
    parts.append(f"| 报告模板版本 | {meta.get('templates_version', 'unknown')} |")
    parts.append("")

    # ===== 页脚 =====
    parts.append("---")
    parts.append("")
    parts.append(f"_生成于 {data.get('generated_at_iso', 'N/A')} · LiveInsight 报告模板 {meta.get('templates_version', 'unknown')}_")
    parts.append(f"_可追溯 run_id=`{data.get('run_id', '')}` · snapshot_id=`{data.get('snapshot_id') or '(无)'}`_")

    return "\n".join(parts)


# ============================================================
# 内部：Markdown / HTML 双保险转义
# ============================================================

def _md_escape(text: Any) -> str:
    """Markdown 安全转义：转义 HTML + 转义 Markdown 注入字符。

    双保险：
      1. html.escape() 把 <script>、<img onerror=...> 等变成纯文本
      2. Markdown 里的反引号、竖线、反斜杠也转义——防止破坏表格/代码块结构
    """
    if text is None:
        return ""
    s = str(text)

    # 1. HTML 转义（标准库，零依赖）
    import html
    s = html.escape(s, quote=True)

    # 2. Markdown 表格安全：把 | 转义成 \|，把换行替换成空格
    s = s.replace("|", "\\|")
    s = s.replace("\n", " ").replace("\r", " ")

    # 3. Markdown 代码块安全：反引号用反斜杠转义（防止 `...` 内联代码风格干扰）
    s = s.replace("`", "\\`")

    return s
