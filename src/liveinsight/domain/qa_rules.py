"""问答问题校验 + 多轮追问线程规则（domain 层纯函数，零框架依赖）。

职责：
  1. validate_question(text) → str | None
     - None = 合法
     - 非 None = 错误消息（"问题不能为空" / "问题太长（≤200字）"）
  2. question_hash(text) → str（sha256 截断前 24 字符，用于幂等键）
  3. decide_thread(...) → ThreadDecision（DEV-31 多轮追问：线程归属判定）
  4. assemble_context(...) → str（DEV-31：线程内最近 3 轮成功问答摘要拼装）

设计：
  - MVP 问答不做复杂意图识别，只做输入合法性校验
  - 范围锁定由上层（QAAppService）负责——session_id + 时间范围是业务边界，
    不属于"问题"自身的校验范畴
  - 这里只管"问题文本本身是否可接受"与"线程归属/上下文的确定性规则"

DEV-31 多轮追问（specs/dev-31-multi-turn-qa.md §三）：
  - 线程判定：同 session_id + 同 from_at/to_at（含双 None）最近一条 QA run 延续线程；
    任一不同 → 新线程。run 状态非 succeeded 也延续归属（上下文只取 succeeded 轮次）。
  - 线程深度上限 10 轮，第 11 轮拒绝（ThreadDepthError，兼容 ValueError 信封）。
  - 上下文只含"问题 + 回答摘要"，不含评论原文/昵称/证据键；仅取最近 3 轮
    succeeded（成功）轮次，按 turn_no 升序确定性拼装（同输入两次输出逐字节一致）。
"""
from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass


# ============================================================
# 常量
# ============================================================

# 问题长度上限：200 字（中文一个字 = 一个字符）
# PRD OPEN-005："问题长度上限在测试计划中定义"——MVP 先给一个合理值，后续按基线调整
MAX_QUESTION_LENGTH = 200

# 问题最小长度（去空白后）
MIN_QUESTION_LENGTH = 2

# DEV-31：线程最大轮数（第 11 轮拒绝，提示开新线程）
MAX_THREAD_TURNS = 10

# DEV-31：上下文窗口——只取最近 3 轮 succeeded 轮次
CONTEXT_WINDOW_TURNS = 3


# ============================================================
# 核心函数
# ============================================================

def validate_question(text: str | None) -> str | None:
    """校验问题文本。

    参数：
      text: 用户输入的问题（可能为 None、空串、全空白）

    返回：
      None —— 合法
      str  —— 错误消息（中文，用户可读）

    校验规则（按顺序，首项失败即返回）：
      1. 非 None 且类型为 str
      2. 去首尾空白后非空
      3. 去空白后长度 ≥ MIN_QUESTION_LENGTH（避免单字"为什么"这种无意义输入）
      4. 原始（不去空白）长度 ≤ MAX_QUESTION_LENGTH
    """
    if text is None:
        return "问题不能为空"

    if not isinstance(text, str):
        return "问题类型非法"

    stripped = text.strip()
    if not stripped:
        return "问题不能为空（至少两个有效字符）"

    if len(stripped) < MIN_QUESTION_LENGTH:
        return f"问题太短（至少 {MIN_QUESTION_LENGTH} 个字符）"

    if len(text) > MAX_QUESTION_LENGTH:
        return f"问题太长（最多 {MAX_QUESTION_LENGTH} 个字符）"

    return None


def question_hash(text: str) -> str:
    """问题文本 → 哈希前 24 字符（用于幂等键）。

    - 对 text 做 strip + NFKC 归一化（import unicodedata 可加），
      确保同一语义问题的不同输入形式生成相同哈希
    - 目前 MVP 简化：直接对 strip 后的文本做 sha256 截断
    - 返回："q:" 前缀 + 前 24 字符（共 26 字符，短且可辨认）
    """
    stripped = text.strip()
    raw = stripped.encode("utf-8")
    h = hashlib.sha256(raw).hexdigest()[:24]
    return f"q:{h}"


# ============================================================
# DEV-31 多轮追问：线程判定与上下文组装（纯函数）
# ============================================================

class ThreadDepthError(ValueError):
    """线程轮数超上限（兼容 ValueError 信封，路由层映射 HTTP 400）。"""


@dataclass(frozen=True)
class QAThreadPrior:
    """线程判定输入：同场次同范围最近一条 QA run 的线程信息。

    仓储层（应用层调用）负责查询并构造；本层只做比较，不碰数据库。
    max_turn_no = 该线程已有的最大 turn_no（含非 succeeded 轮次）。
    """

    thread_id: str
    session_id: str
    from_at: float | None
    to_at: float | None
    max_turn_no: int


@dataclass(frozen=True)
class ThreadDecision:
    """线程判定输出：thread_id + 本轮 turn_no + 是否延续既有线程。"""

    thread_id: str
    turn_no: int
    continued: bool


@dataclass(frozen=True)
class QATurn:
    """上下文组装输入：一轮问答的最小信息（不含评论/昵称/证据键）。"""

    turn_no: int
    question: str
    answer_summary: str
    status: str  # 仅 "succeeded" 进入上下文


def make_thread_id() -> str:
    """生成线程 ID：thr_ 前缀 + uuid 前 12 位（与既有 ID 前缀约定一致）。"""
    return f"thr_{uuid.uuid4().hex[:12]}"


def decide_thread(
    prior: QAThreadPrior | None,
    session_id: str,
    from_at: float | None,
    to_at: float | None,
) -> ThreadDecision:
    """判定本次问答的线程归属（DEV-31 §三 规则 1/2/6）。

    规则：
      - prior 为 None，或 session_id / from_at / to_at 任一不同 → 新线程（turn_no=1）
      - 同场次同范围 → 延续 thread_id，turn_no = max_turn_no + 1
      - 延续时 turn_no 超过 MAX_THREAD_TURNS → 抛 ThreadDepthError（第 11 轮拒绝）

    注意：范围比较用精确相等（双 None 视为同范围；None ≠ 0.0）。
    prior 状态非 succeeded 也延续归属（由调用方保证上下文只取 succeeded 轮次）。
    """
    same_scope = (
        prior is not None
        and prior.session_id == session_id
        and prior.from_at == from_at
        and prior.to_at == to_at
    )
    if not same_scope:
        return ThreadDecision(
            thread_id=make_thread_id(), turn_no=1, continued=False
        )

    next_turn = prior.max_turn_no + 1  # type: ignore[union-attr]
    if next_turn > MAX_THREAD_TURNS:
        raise ThreadDepthError(
            f"线程已达 {MAX_THREAD_TURNS} 轮上限，请开新线程（换时间范围或稍后再问）"
        )
    return ThreadDecision(
        thread_id=prior.thread_id, turn_no=next_turn, continued=True  # type: ignore[union-attr]
    )


def assemble_context(turns: list[QATurn]) -> str:
    """拼装追问上下文（DEV-31 §三 规则 3）。

    - 仅取 status == "succeeded" 的轮次（失败/取消/中断/空不进上下文）
    - 按 turn_no 升序，取最近 CONTEXT_WINDOW_TURNS（3）轮
    - 每轮只输出"问题 + 回答摘要"，不含评论原文/昵称/证据键
    - 确定性：同输入两次输出逐字节一致；空历史返回空串

    输出格式（轮次块之间空行分隔）：
      【第{n}轮】
      问题：{question}
      回答摘要：{answer_summary}
    """
    succeeded = sorted(
        (t for t in turns if t.status == "succeeded"),
        key=lambda t: t.turn_no,
    )
    window = succeeded[-CONTEXT_WINDOW_TURNS:]
    blocks = [
        f"【第{t.turn_no}轮】\n问题：{t.question}\n回答摘要：{t.answer_summary}"
        for t in window
    ]
    return "\n\n".join(blocks)
