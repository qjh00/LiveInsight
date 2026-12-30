"""DEV-32 T11：多场对比报告 Markdown 渲染（纯函数，不碰模型/仓储/FS）。

规则收敛在此文件。输入：CompareAppService.get_compare 的完整 dict。
"""
from __future__ import annotations

_COMPARE_CATEGORY_LABELS = {
    "common": "共同主题",
    "appeared": "新出现",
    "disappeared": "消失",
    "changed": "已变化",
}


def render_compare_markdown(data: dict) -> str:
    run = data["compare_run"]
    inputs = data["inputs"]
    conclusions = sorted(data["conclusions"], key=lambda c: c.get("ordinal") or 0)
    coverage = data["coverage"]

    lines = ["# 同房间多场对比报告", ""]
    lines.append(f"- 房间：**{run['room_id']}**")
    lines.append(f"- 场次：{len(inputs)} 场")
    q = run.get("compare_question") or "（默认问题：对比各场主题变化）"
    lines.append(f"- 对比问题：{q}")
    lines.append(f"- 任务号：`{run['compare_run_id']}`")
    lines.append(f"- 状态：{run['status']}")
    lines.append("- 报告版本：v2")
    if run.get("prompt_id"):
        lines.append(f"- 提示词：{run['prompt_id']} v{run.get('prompt_version')} · SHA256 前 16 位：`{(run.get('prompt_sha256') or '')[:16]}`")
    lines.append("")

    if run.get("summary"):
        lines.append(f"> **{run['summary']}**")
        lines.append("")

    # 结论
    if conclusions:
        lines.append("## 对比结论")
        lines.append("")
        for idx, conc in enumerate(conclusions, 1):
            cat = conc.get("category")
            label = _COMPARE_CATEGORY_LABELS.get(cat, cat or "")
            lines.append(f"### {idx}. {label} · {conc.get('label') or '（无标签）'}")
            lines.append(f"{conc.get('summary') or ''}")
            lines.append("")
            cites = conc.get("citations", [])
            if cites:
                # 按 source_session_id 分组
                from collections import defaultdict
                by_sid: dict[str, list] = defaultdict(list)
                for c in cites:
                    by_sid[c.get("source_session_id") or "?"].append(c)
                lines.append("**证据来源**：")
                for sid, cs in by_sid.items():
                    keys = ", ".join(f"`{c.get('selection_key')}`" for c in cs)
                    statuses = set(c.get("status") or "?" for c in cs)
                    status_str = "（" + "/".join(statuses) + "）" if statuses != {"valid"} else ""
                    lines.append(f"- {sid}{status_str}: {keys}")
                evidence_lines = []
                for c in cites:
                    if c.get("status") != "valid":
                        continue
                    content = (c.get("evidence_content") or "").strip()
                    if not content:
                        continue
                    sid = c.get("source_session_id") or "?"
                    key = c.get("selection_key") or "?"
                    author = c.get("evidence_author") or "匿名用户"
                    when = c.get("evidence_time") or ""
                    meta = f"{sid}/{key} · {author}" + (f" · {when}" if when else "")
                    one_line = " ".join(content.splitlines())
                    evidence_lines.append(f"- {meta}：{one_line}")
                if evidence_lines:
                    lines.append("**证据评论原文**：")
                    lines.extend(evidence_lines)
                lines.append("")
            if conc.get("evidence_status") and conc["evidence_status"] != "sufficient":
                lines.append(f"证据状态：{conc['evidence_status']}")
                lines.append("")
    else:
        lines.append("（暂无对比结论）")
        lines.append("")

    # 覆盖率
    if inputs:
        lines.append("## 各场覆盖率")
        lines.append("")
        for inp in inputs:
            sid = inp["session_id"]
            n = coverage.get(sid, 0)
            mark = "已覆盖" if n else "无快照"
            lines.append(f"- {inp.get('session_name') or sid} (`{sid}`) — {n} 条快照评论 {mark}")
        lines.append("")

    if run.get("error_kind"):
        lines.append("## 异常信息")
        lines.append("")
        lines.append(f"- 类型：{run['error_kind']}")
        if run.get("error_stage"):
            lines.append(f"- 阶段：{run['error_stage']}")
        if run.get("error_detail_masked"):
            lines.append(f"- 详情：{run['error_detail_masked']}")
        lines.append("")

    return "\n".join(lines)
