"""DEV-32 同房间多场对比：领域规则纯函数（零框架依赖，不碰数据库/模型）。

职责（确定性程序实现，不交给大模型）：
  1. 场次数量校验（2–5）
  2. 场次去重校验
  3. 同房间校验（room_id 全部相同且非空）
  4. compare_question 长度校验（≤200；None/空串表示用默认问题，放行）
  5. 幂等键生成（cmp: 前缀 + sha256 截断；场次顺序无关，问题区分）

设计边界：
  - 本层只做纯规则。"每场是否已有 succeeded 主题分析 / 快照是否非空" 依赖仓储查询，
    由应用层 CompareAppService 负责（T7），不下放 domain。
  - 幂等键基于**已解析**的真实 session_id（别名已展开），排序后哈希，
    消除用户选择顺序的影响；执行时场次按时间排序，与键的顺序无关性一致。
"""
from __future__ import annotations

import hashlib

from liveinsight.domain.models import Session

# ============================================================
# 常量
# ============================================================

# 一次对比的场次数量上下限（产品负责人确认：2–5 场）
MIN_COMPARE_SESSIONS = 2
MAX_COMPARE_SESSIONS = 5

# 聚焦问题长度上限（与问答问题上限一致；None/空串表示用默认问题）
COMPARE_QUESTION_MAX = 200

# 幂等键前缀（与 qa 的 "q:"、分析的 request_id 区分）
COMPARE_IDEMPOTENCY_PREFIX = "cmp:"

# 默认对比问题（用户未指定 compare_question 时使用）
DEFAULT_COMPARE_QUESTION = "对比这些场次的主题变化"


# ============================================================
# 校验函数（返回 None = 合法；非 None = 中文错误消息）
# ============================================================

def validate_session_count(session_ids: list[str]) -> str | None:
    """场次数量必须在 [MIN, MAX] 闭区间内。"""
    n = len(session_ids)
    if n < MIN_COMPARE_SESSIONS:
        return f"对比至少需要 {MIN_COMPARE_SESSIONS} 个场次（当前 {n} 个）"
    if n > MAX_COMPARE_SESSIONS:
        return f"对比最多支持 {MAX_COMPARE_SESSIONS} 个场次（当前 {n} 个）"
    return None


def validate_no_duplicates(session_ids: list[str]) -> str | None:
    """同一 session_id 不允许重复出现。"""
    if len(session_ids) != len(set(session_ids)):
        return "对比场次列表存在重复，请去掉重复场次后重试"
    return None


def validate_same_room(sessions: list[Session]) -> str | None:
    """所有场次 room_id 必须相同且非空（「同房间」硬约束，空 room 不算同房间）。"""
    if not sessions:
        return "对比场次不能为空"
    rooms = [s.room_id for s in sessions]
    first = rooms[0]
    if not first:
        return "存在未设置房间号（room_id）的场次，无法判定同房间，请先补录 room_id"
    for s in sessions[1:]:
        if not s.room_id:
            return f"场次 {s.session_id} 未设置房间号（room_id），无法对比"
        if s.room_id != first:
            return (
                f"场次不在同一房间：场次 {sessions[0].session_id} 房间 {first}，"
                f"场次 {s.session_id} 房间 {s.room_id}"
            )
    return None


def validate_compare_question(question: str | None) -> str | None:
    """聚焦问题校验：None/空串 = 用默认问题，放行；超长拒绝。"""
    if question is None:
        return None
    if not isinstance(question, str):
        return "对比问题类型非法"
    if question == "" or question.strip() == "":
        return None  # 空串视为使用默认问题
    if len(question) > COMPARE_QUESTION_MAX:
        return f"对比问题太长（最多 {COMPARE_QUESTION_MAX} 个字符）"
    return None


def validate_compare_inputs(sessions: list[Session]) -> str | None:
    """组合校验：数量 + 去重 + 同房间；返回首个错误（fail-closed，首项失败即返回）。"""
    session_ids = [s.session_id for s in sessions]
    if (err := validate_session_count(session_ids)) is not None:
        return err
    if (err := validate_no_duplicates(session_ids)) is not None:
        return err
    if (err := validate_same_room(sessions)) is not None:
        return err
    return None


# ============================================================
# 幂等键
# ============================================================

def compare_idempotency_key(session_ids: list[str], question: str | None) -> str:
    """生成对比幂等键（确定性）。

    - 场次按排序后哈希：用户选择顺序不同但集合相同 → 同键
    - 问题归一化：None 与空串都视为默认问题 → 同键
    - 返回 "cmp:" + sha256(session_ids 排序拼接 + "|" + 归一化问题)[:24]
    """
    sorted_ids = sorted(session_ids)
    norm_q = (question or "").strip()
    raw = ("\x00".join(sorted_ids) + "|" + norm_q).encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()[:24]
    return f"{COMPARE_IDEMPOTENCY_PREFIX}{digest}"


# ============================================================
# 领域异常（确定性规则违反；映射到 HTTP 400/404 由 API 层负责，T8）
# ============================================================

class CompareValidationError(ValueError):
    """输入不合法：场次数量（2–5）/ 重复 / 问题长度 / 非同房间 → 400。"""


class ComparePreconditionError(ValueError):
    """前置条件不满足：场次不存在 / 暂无 succeeded 主题分析 → 400。

    fail-closed：校验失败时不创建任何 compare_run（不留半成品）。
    """


class CompareNotFoundError(LookupError):
    """对比 run 不存在 → 404。"""
