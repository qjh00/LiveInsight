"""DEV-32 T11：多场对比报告 HTML 渲染（纯函数，f-string 拼接，不引 Jinja2）。

规则收敛在此文件；报告层不复制仓储解析逻辑。
"""
from __future__ import annotations

import html as html_lib

_COMPARE_CATEGORY_LABELS = {
    "common": ("共同主题", "#67c23a"),
    "appeared": ("新出现", "#409eff"),
    "disappeared": ("消失", "#f56c6c"),
    "changed": ("已变化", "#e6a23c"),
}

_HTML_HEAD = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<title>LiveInsight · 同房间多场对比报告</title>
<style>
* { box-sizing: border-box; }
body { font-family: -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif; max-width: 960px; margin: 0 auto; padding: 24px 20px 48px; color: #303133; background: #fff; font-size: 14px; line-height: 1.7; }
h1 { font-size: 20px; font-weight: 600; color: #1f2d3d; margin: 0 0 12px; padding-bottom: 10px; border-bottom: 1px solid #ebeef5; }
.meta { color: #909399; font-size: 13px; margin: 0 0 20px; }
.item { border: 1px solid #ebeef5; border-left: 3px solid {{color}}; border-radius: 4px; margin: 12px 0; padding: 12px 16px; }
.coverage { margin-top: 24px; padding: 12px 16px; background: #fafafa; border: 1px solid #ebeef5; border-radius: 4px; font-size: 13px; color: #606266; }
.coverage strong { color: #303133; }
.cite-invalid { color: #f56c6c; }
.cite-evidence { margin: 2px 0 4px 12px; color: #303133; }
.cite-author { color: #606266; margin-right: 6px; }
.cite-time { color: #c0c4cc; font-size: 12px; margin-right: 6px; }
.cite-content { white-space: pre-wrap; word-break: break-word; }
.chip { display: inline-block; background: #ecf5ff; color: #409eff; border: 1px solid #d9ecff; padding: 1px 8px; border-radius: 4px; font-size: 12px; margin-right: 6px; }
.chip.ok { background: #f0f9eb; color: #67c23a; border-color: #e1f3d8; }
.chip.warn { background: #fdf6ec; color: #e6a23c; border-color: #faecd8; }
.footer { color: #909399; font-size: 12px; margin-top: 32px; border-top: 1px solid #ebeef5; padding-top: 12px; }
code { font-family: ui-monospace, Consolas, monospace; font-size: 12px; background: #f4f4f5; padding: 1px 5px; border-radius: 3px; color: #606266; }
</style>
</head>
<body>
<h1>同房间多场对比报告</h1>
<div class="meta">房间：{{room_id}} · 场次：{{session_count}} 场 · 对比问题：{{question_or_default}}</div>
"""


def _item_html(conc: dict) -> str:
    cat = conc.get("category") or ""
    label, color = _COMPARE_CATEGORY_LABELS.get(cat, (cat, "#2563eb"))
    label_text = conc.get("label") or "（无标签）"
    summary = conc.get("summary") or ""
    status = conc.get("evidence_status") or ""

    cites = conc.get("citations", []) or []
    cite_html_parts: list[str] = []
    for c in cites:
        sid = c.get("source_session_id") or "?"
        key = c.get("selection_key") or "?"
        cs = c.get("status") or "?"
        reason = c.get("reason") or ""
        if cs == "valid":
            part = f"{sid}：<code>{key}</code>"
            content = (c.get("evidence_content") or "").strip()
            if content:
                author = html_lib.escape(c.get("evidence_author") or "匿名用户")
                when = html_lib.escape(c.get("evidence_time") or "")
                meta_span = f'<span class="cite-author">{author}</span>'
                if when:
                    meta_span += f'<span class="cite-time">{when}</span>'
                part += (
                    '<div class="cite-evidence">'
                    + meta_span
                    + f'<span class="cite-content">{html_lib.escape(content)}</span>'
                    + "</div>"
                )
            cite_html_parts.append(part)
        else:
            cite_html_parts.append(
                f'<span class="cite-invalid">{sid}/{key}（{cs}{": " + reason if reason else ""}）</span>'
            )
    cites_html = " · ".join(cite_html_parts) if cite_html_parts else ""

    ev_warn = ""
    if status and status != "sufficient":
        ev_warn = f'<span class="chip warn">证据: {status}</span>'

    return (
        f'<div class="item" style="border-left-color:{color}">'
        f'<strong><span class="chip">{label}</span>{label_text}</strong>'
        f'<div style="color:#606266;margin:6px 0 0">{summary}</div>'
        f'{"<div style=font-size:12px;color:#909399;margin:6px 0 0 12px>" + cites_html + "</div>" if cites_html else ""}'
        f"{ev_warn}"
        f"</div>"
    )


def render_compare_html(data: dict) -> str:
    run = data["compare_run"]
    inputs = data["inputs"]
    conclusions = sorted(data["conclusions"], key=lambda c: c.get("ordinal") or 0)
    coverage = data["coverage"]

    head = (_HTML_HEAD
            .replace("{{room_id}}", str(run["room_id"]))
            .replace("{{session_count}}", str(len(inputs)))
            .replace("{{question_or_default}}", run.get("compare_question") or "（默认问题：对比各场主题变化）"))

    summary_html = ""
    if run.get("summary"):
        summary_html = f'<p style="font-weight:600;color:#1f2d3d;">{run["summary"]}</p>'

    items_html = "\n".join(_item_html(c) for c in conclusions) if conclusions else "<p>（暂无对比结论）</p>"

    coverage_html = ""
    if inputs:
        li_parts = []
        for inp in inputs:
            sid = inp["session_id"]
            n = coverage.get(sid, 0)
            mark = '<span class="chip ok">已覆盖</span>' if n else '<span class="chip warn">无快照</span>'
            li_parts.append(f"<li>{sid} — {n} 条快照评论 {mark}</li>")
        coverage_html = (
            '<div class="coverage"><strong>各场覆盖率</strong><ul>'
            + "\n".join(li_parts) + "</ul></div>"
        )

    error_html = ""
    if run.get("error_kind"):
        parts = [f"类型：{run['error_kind']}"]
        if run.get("error_stage"):
            parts.append(f"阶段：{run['error_stage']}")
        if run.get("error_detail_masked"):
            parts.append(f"详情：{run['error_detail_masked']}")
        error_html = '<div class="chip warn">' + " · ".join(parts) + "</div>"

    sha = (run.get("prompt_sha256") or "")[:16]
    prompt_id = run.get("prompt_id") or ""
    prompt_v = run.get("prompt_version") or ""
    task_id = run["compare_run_id"]
    status = run["status"]

    footer = (
        f'<div class="footer">任务号：{task_id} · 状态：{status} · '
        f'提示词：{prompt_id} v{prompt_v} · SHA256：<code style="font-size:0.75em">{sha}</code> · '
        "报告版本：v2</div>"
    )

    return head + summary_html + items_html + coverage_html + error_html + footer + "\n</body>\n</html>"
