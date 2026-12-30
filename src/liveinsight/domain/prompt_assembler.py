"""提示词组装器（domain 层纯函数）。

把 PromptLoader 拿到的模板（含 {variable} 占位符）+ 运行时数据拼成完整提示词。

关键边界：
  - **不**用 str.format / format_map——因为数据区块（JSON、评论）里大量含 { }，
    str.format 会把它们当成占位符解析，误伤。
  - 改用 **正则匹配**：只替换 {identifier}（[A-Za-z_][A-Za-z0-9_]*）模式，
    不碰 JSON 里的花括号字符串、评论里的 {xxx} 等。
  - 缺必需变量或传了未知变量 → 明确抛 PromptAssemblyError
  - Map 阶段拼评论数据区块；Reduce 阶段拼各块 Map 的 JSON 输出
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Mapping


def prompt_fingerprint(text: str) -> str:
    """拼装后完整提示词的 SHA-256（UTF-8，hex 小写）。

    DEV-38：模板指纹无法区分输入格式/数据变化；记录拼装后指纹用于评估配对与审计。
    """
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def combine_prompt_fingerprints(chunk_hashes: Mapping[int, str]) -> str:
    """将各块 Map 拼装后指纹按 chunk_no 升序组合为单一指纹（与完成顺序无关）。"""
    ordered = sorted(((int(k), str(v)) for k, v in chunk_hashes.items()), key=lambda kv: kv[0])
    canonical = "\n".join(f"{chunk_no}:{sha}" for chunk_no, sha in ordered)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class PromptAssemblyError(Exception):
    """提示词组装失败（缺变量 / 未知变量）。"""


# Map 阶段模板变量白名单（模板里允许的 {xxx}）
_MAP_VAR_NAMES = {
    "snapshot_id",
    "chunk_index",
    "chunk_no",
    "chunk_count",
    "selection_keys",
    "comment_count",
    "prompt_sha256",
    "user_question",  # QA 专用：用户问题（qa_map v2 模板使用）
    "conversation_context",  # QA 专用：前文对话上下文（qa_map v6 多轮追问使用）
    "history_context",  # DEV-34 RAG：同房间历史结论参考上下文（空时渲染占位符）
}

# Reduce 阶段模板变量白名单
_REDUCE_VAR_NAMES = {
    "snapshot_id",
    "chunk_count",
    "prompt_sha256",
    "user_question",  # QA 专用：用户问题（qa_reduce v2 模板使用）
    "conversation_context",  # QA 专用：前文对话上下文（qa_reduce v6 多轮追问使用）
    "history_context",  # DEV-34 RAG：同房间历史结论参考上下文
}

# 数据区块占位符（**不是**模板变量，安全替换时应原样保留、不报错）
_DATA_BLOCK_NAMES = frozenset({
    "comments_block", "theme_summaries", "qa_summaries", "session_summaries",
})

# 数据区块占位符（原文替换，不是模板变量）
_COMMENTS_BLOCK = "{comments_block}"
_THEME_SUMMARIES = "{theme_summaries}"
_QA_SUMMARIES = "{qa_summaries}"

# 正则：只匹配 {identifier}（{变量名}，不碰 JSON { } 或 {comments_block} 已替换后的花括号）
_IDENTIFIER_PATTERN = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


# ============================================================
# 内部辅助
# ============================================================

# PERF-OPT v2：JSON 数组格式 vs 对象格式——
#   对象: {"selection_key": "c000001", "content": "评论..."}
#   数组: ["c000001", "评论..."]
#   每块 1000 条省 ~28K chars ≈ 11K tokens，5 块 MVP 总省 ~56K tokens
# 提示词模板（theme_map/qa_map）里 comments_block 占位符**没有**写死 JSON 结构，
# 大模型天然能理解数组格式，不需要改模板版本。

def _format_chunk_comments(
    chunk_comments: list[dict],
    selection_keys: list[str],
) -> str:
    """把评论数据拼成紧凑 JSON 数组行（每行一条，JSONL 格式）。

    PERF-OPT v1：去掉 occurred_at（epoch 秒浮点，每条 14-15 chars = 每块 -2247 tokens）
    PERF-OPT v2：用 JSON 数组 ["key", "content"] 代替对象 {"selection_key":"key", "content":"..."}
                 每块再省 ~28K chars ≈ 11K tokens
    """
    lines = []
    for c in chunk_comments:
        sk = c.get("selection_key") or c.get("comment_id", "?")
        content = c.get("content", "")
        # JSON 数组格式：[key, content]
        lines.append(json.dumps([sk, content], ensure_ascii=False))
    return "\n".join(lines) if lines else "[]"


# PERF-OPT v2：selection_keys 模板变量截断——
#   模板里 {selection_keys} 只是告知模型"本块覆盖的 key 范围"，
#   模型在 comments_block 里能看到完整 key 列表（JSON 数组第一个元素），
#   所以模板里只展示前 30 个代表性 key 就够了。
#   每块省 ~8.7K chars ≈ 3.5K tokens，5 块 MVP 总省 ~17K tokens
_SELECTION_KEYS_PREVIEW_MAX = 30

def _format_selection_keys(keys: list[str]) -> str:
    """selection_key 列表 → 逗号分隔字符串（截断到前 N 个）。

    PERF-OPT v2：截断到前 30 个 key，后加 "…(+N more)"。
    模型在 comments_block 里能看到完整 key 列表（JSON 数组第一个元素），
    模板里只需要做"范围提示"，不需要完整列表。
    """
    if not keys:
        return "(无)"
    if len(keys) <= _SELECTION_KEYS_PREVIEW_MAX:
        return ", ".join(keys)
    preview = ", ".join(keys[:_SELECTION_KEYS_PREVIEW_MAX])
    return f"{preview} …(+{len(keys) - _SELECTION_KEYS_PREVIEW_MAX})"


def _safe_replace_vars(
    template: str,
    vars_dict: dict[str, Any],
    allowed: set[str],
) -> str:
    """**安全的**模板变量替换（避开 str.format 的花括号解析）。

    规则：
      - 只替换 {identifier}（正则 [A-Za-z_][A-Za-z0-9_]*）
      - identifier 必须在 allowed 白名单里；不在 → 抛 PromptAssemblyError
      - 缺变量（vars_dict 里没有）→ 抛 PromptAssemblyError
      - JSON 输出里的 { } 不会被误伤（因为不匹配 identifier 正则）
    """
    def _sub(match: re.Match) -> str:
        var_name = match.group(1)
        # 数据区块占位符（comments_block / theme_summaries / qa_summaries）原样保留
        # 留给后续原文替换步骤处理（那里不会误伤数据里的 {xxx}）
        if var_name in _DATA_BLOCK_NAMES:
            return match.group(0)  # 原样返回 {var_name}
        if var_name not in allowed:
            raise PromptAssemblyError(
                f"模板含未知变量 {var_name}；允许：{sorted(list(allowed))}"
            )
        if var_name not in vars_dict:
            raise PromptAssemblyError(
                f"模板缺少必需变量 {var_name}；已提供：{list(vars_dict.keys())}"
            )
        return str(vars_dict[var_name])

    return _IDENTIFIER_PATTERN.sub(_sub, template)


# ============================================================
# Map 阶段组装
# ============================================================

def assemble_map_prompt(
    template: str,
    chunk_comments: list[dict],
    selection_keys_in_chunk: list[str],
    snapshot_id: str,
    chunk_index: int,
    chunk_count: int,
    prompt_sha256: str = "",
    user_question: str = "",
    conversation_context: str = "",
    history_context: str = "",
) -> str:
    """组装 Map 阶段（每块）的完整提示词。

    步骤：
      1. _safe_replace_vars 先替换模板变量（只替换合法 {identifier}，不会碰到 {comments_block}）
      2. 原文替换 {comments_block} 数据区块（最后做，避免扫描到数据里的恶意 {xxx}）

    关键设计：模板变量白名单 + comments_block 最后替换，双重防御：
      - 模板变量只能是白名单里的（正则 {identifier} 且在 _MAP_VAR_NAMES）
      - comments_block 里的 {xxx}（用户恶意输入的）不会被当模板变量
    """
    # DEV-34 RAG：history_context 空值渲染占位符，避免 prompt 里出现空区块
    hist_ctx = history_context or "（无历史参考）"

    # 1. 先做安全替换模板变量（此时 comments_block 还是占位符，不会被扫）
    vars_dict = {
        "snapshot_id": snapshot_id,
        "chunk_index": chunk_index,
        "chunk_no": chunk_index,
        "chunk_count": chunk_count,
        "selection_keys": _format_selection_keys(selection_keys_in_chunk),
        "comment_count": len(chunk_comments),
        "prompt_sha256": prompt_sha256,
        "user_question": user_question,
        "conversation_context": conversation_context,
        "history_context": hist_ctx,
    }
    result = _safe_replace_vars(template, vars_dict, allowed=_MAP_VAR_NAMES)

    # 2. 原文替换 comments_block（数据里可能含 {xxx}，但此时已完成模板变量替换，安全）
    content_block = _format_chunk_comments(chunk_comments, selection_keys_in_chunk)
    result = result.replace(_COMMENTS_BLOCK, content_block)

    return result


# ============================================================
# Reduce 阶段组装
# ============================================================

def assemble_reduce_prompt(
    template: str,
    map_outputs: list[str],
    snapshot_id: str,
    chunk_count: int,
    prompt_sha256: str = "",
    user_question: str = "",
    conversation_context: str = "",
    history_context: str = "",
) -> str:
    """组装 Reduce 阶段（合并各块）的完整提示词。"""
    # 1. 原文替换 theme_summaries / qa_summaries（两者替换同一个 summaries_block）
    summaries_block = "\n\n".join(
        f"--- 块 {i+1} ---\n{output}" for i, output in enumerate(map_outputs)
    ) if map_outputs else "(无输出)"

    result = template.replace(_THEME_SUMMARIES, summaries_block)
    result = result.replace(_QA_SUMMARIES, summaries_block)

    # DEV-34 RAG：history_context 空值渲染占位符
    hist_ctx = history_context or "（无历史参考）"

    # 2. 安全替换模板变量
    vars_dict = {
        "snapshot_id": snapshot_id,
        "chunk_count": chunk_count,
        "prompt_sha256": prompt_sha256,
        "user_question": user_question,
        "conversation_context": conversation_context,
        "history_context": hist_ctx,
    }

    return _safe_replace_vars(result, vars_dict, allowed=_REDUCE_VAR_NAMES)


# ============================================================
# Compare 阶段组装（DEV-32 同房间多场对比）
# ============================================================

_COMPARE_VAR_NAMES = {"session_summaries", "compare_question"}

# 数据区块占位符（原文替换，不是模板变量）
_SESSION_SUMMARIES = "{session_summaries}"


def _format_session_summaries(sessions: list[dict]) -> str:
    """把每场的主题结论拼成可读数据块（纯函数，不碰 DB）。

    输入形状（由 CompareAppService 从 DB 装配，T7）：
      [{"session_id": str, "session_name": str,
        "themes": [{"label": str, "summary": str, "selection_keys": [str]}]}]
    """
    if not sessions:
        return "（无场次数据）"
    blocks: list[str] = []
    for s in sessions:
        sid = s.get("session_id") or "?"
        name = s.get("session_name") or sid
        lines = [f"--- 场次 {sid}（名称：{name}）---"]
        themes = s.get("themes") or []
        if not themes:
            lines.append("（无主题结论）")
        for i, t in enumerate(themes, 1):
            label = t.get("label", "")
            summary = t.get("summary", "")
            keys = t.get("selection_keys") or []
            keys_str = ", ".join(str(k) for k in keys) if keys else "（无）"
            lines.append(
                f"主题{i}：label={label} | summary={summary} | selection_keys=[{keys_str}]"
            )
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def assemble_compare_prompt(
    template: str,
    session_summaries: list[dict],
    compare_question: str = "",
) -> str:
    """组装对比合并（compare_merge）提示词。

    步骤（与 Map 阶段同口径：数据块最后替换，最安全）：
      1. _safe_replace_vars 替换 {compare_question}
         （{session_summaries} 在数据块白名单里，原样保留，不被扫描）
      2. 原文替换 {session_summaries} 数据块（最后做，避免数据里的 {xxx} 被当模板变量）
    """
    vars_dict = {"compare_question": compare_question or ""}
    result = _safe_replace_vars(template, vars_dict, allowed=_COMPARE_VAR_NAMES)
    block = _format_session_summaries(session_summaries)
    result = result.replace(_SESSION_SUMMARIES, block)
    return result
