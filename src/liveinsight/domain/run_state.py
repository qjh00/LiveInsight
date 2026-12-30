"""运行状态机（纯函数，零框架依赖）。

职责：
  1. RunStatus 枚举（后端简化版 7 态）
  2. RunStage 枚举（分析链路阶段，用于 error_stage 字段）
  3. can_transition(from, to)  合法状态迁移校验
  4. classify_error(error_kind, stage) → 结构化 dict  错误分类（BR-015）
  5. make_run_id() → str  生成 run_id

本模块只做**纯函数**——不碰数据库、不调模型、不依赖框架。
状态迁移规则写死在 _TRANSITIONS 表里，单一事实源。
"""
from __future__ import annotations

import secrets
import uuid
from enum import Enum


# ============================================================
# RunStatus（后端运行状态，简化 7 态）
# ============================================================

class RunStatus(str, Enum):
    """后端运行状态。

    与前端 UX ST-01~ST-10 的映射：
      queued       → ST-03 排队
      running      → ST-04 分块生成
      succeeded    → ST-06 成功
      empty        → ST-08 拒答（空范围 → 不调模型）
      failed       → ST-09 失败
      cancelled    → ST-10 已取消
      interrupted  → EXC-016 启动恢复：上次崩溃的 running
    """
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    EMPTY = "empty"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


# ============================================================
# RunStage（分析链路阶段，用于 error_stage）
# ============================================================

class RunStage(str, Enum):
    """分析链路阶段——对应架构 F-03 主链路 G1~G14 的阶段划分。"""
    VALIDATE = "validate"        # G1 范围校验
    SNAPSHOT = "snapshot"        # G4 快照冻结
    CHUNK_PLAN = "chunk_plan"    # G5 分块规划
    MAP = "map"                  # G6-G7 Map 调用
    REDUCE = "reduce"            # G9 Reduce 合并
    EVIDENCE = "evidence"        # G11-G12 证据校验
    PERSIST = "persist"          # G12-G13 持久化
    STARTUP_RECOVERY = "startup_recovery"  # EXC-016 启动恢复标记 interrupted


# ============================================================
# 状态迁移表（单一事实源）
# ============================================================

# 每个状态可以迁移到哪些状态
_TRANSITIONS: dict[RunStatus, frozenset[RunStatus]] = {
    RunStatus.QUEUED: frozenset({RunStatus.RUNNING, RunStatus.FAILED}),
    RunStatus.RUNNING: frozenset({
        RunStatus.SUCCEEDED, RunStatus.EMPTY, RunStatus.FAILED,
        RunStatus.CANCELLED,
    }),
    # 以下全是终态——不能再迁移
    RunStatus.SUCCEEDED: frozenset(),
    RunStatus.EMPTY: frozenset(),
    RunStatus.FAILED: frozenset(),
    RunStatus.CANCELLED: frozenset(),
    RunStatus.INTERRUPTED: frozenset(),
}

# 所有终态（启动恢复只扫描 running，中断处理后也是终态）
TERMINAL_STATUSES: frozenset[RunStatus] = frozenset({
    RunStatus.SUCCEEDED, RunStatus.EMPTY, RunStatus.FAILED,
    RunStatus.CANCELLED, RunStatus.INTERRUPTED,
})


def can_transition(from_status: str, to_status: str) -> bool:
    """校验 from → to 迁移是否合法。

    - 两个状态都必须是 RunStatus 枚举的合法值
    - from → to 必须在 _TRANSITIONS 表里
    - 终态不能迁移（空 set）
    """
    try:
        f = RunStatus(from_status)
        t = RunStatus(to_status)
    except ValueError:
        return False
    return t in _TRANSITIONS[f]


def is_terminal(status: str) -> bool:
    """判断当前状态是否为终态。"""
    try:
        return RunStatus(status) in TERMINAL_STATUSES
    except ValueError:
        return False


def transitions_from(from_status: str) -> set[str]:
    """返回 from_status 可以迁移到的所有状态（供测试 + 前端状态提示）。"""
    try:
        f = RunStatus(from_status)
    except ValueError:
        return set()
    return {s.value for s in _TRANSITIONS[f]}


# ============================================================
# 错误分类（BR-015）
# ============================================================

# MVP 预定义的 error_kind
class RunErrorKind(str, Enum):
    RANGE_EMPTY = "RANGE_EMPTY"
    RANGE_TOO_LARGE = "RANGE_TOO_LARGE"
    SESSION_NOT_FOUND = "SESSION_NOT_FOUND"
    CHUNK_EXCEEDS_LIMIT = "CHUNK_EXCEEDS_LIMIT"
    SNAPSHOT_CORRUPT = "SNAPSHOT_CORRUPT"
    MAP_CHUNK_FAILED = "MAP_CHUNK_FAILED"
    REDUCE_FAILED = "REDUCE_FAILED"
    RUN_INTERRUPTED = "RUN_INTERRUPTED"
    RUN_CANCELLED = "RUN_CANCELLED"
    MODEL_UNAVAILABLE = "MODEL_UNAVAILABLE"
    QA_QUESTION_EMPTY = "QA_QUESTION_EMPTY"
    QA_QUESTION_TOO_LONG = "QA_QUESTION_TOO_LONG"
    UNKNOWN = "UNKNOWN"


def classify_error(
    error_kind: str,
    stage: str,
    detail: str = "",
) -> dict:
    """构建结构化错误分类 dict（供 RunRepository.update_status(patch=...) 用）。

    返回 dict 可以直接作为 update_status 的 patch 参数：
      {"error_kind": ..., "error_stage": ..., "error_detail_masked": ...}
    """
    # 截断 detail 到 500 字符（防止日志/数据库污染）
    masked = (detail or "")[:500]
    return {
        "error_kind": error_kind,
        "error_stage": stage,
        "error_detail_masked": masked,
    }


# ============================================================
# run_id 生成
# ============================================================

def make_run_id() -> str:
    """生成稳定 run_id：run_ + uuid4[:12]（前缀可读 + 短 + 唯一）。"""
    return f"run_{uuid.uuid4().hex[:12]}"


# ============================================================
# 辅助：RunStage 与 error_kind 绑定
# ============================================================

# 哪些 error_kind 对应哪些 stage（帮助调用方自动推断 stage，减少手写错误）
_KIND_TO_STAGE: dict[str, str] = {
    RunErrorKind.RANGE_EMPTY.value: RunStage.VALIDATE.value,
    RunErrorKind.RANGE_TOO_LARGE.value: RunStage.VALIDATE.value,
    RunErrorKind.SESSION_NOT_FOUND.value: RunStage.VALIDATE.value,
    RunErrorKind.CHUNK_EXCEEDS_LIMIT.value: RunStage.CHUNK_PLAN.value,
    RunErrorKind.SNAPSHOT_CORRUPT.value: RunStage.SNAPSHOT.value,
    RunErrorKind.MAP_CHUNK_FAILED.value: RunStage.MAP.value,
    RunErrorKind.REDUCE_FAILED.value: RunStage.REDUCE.value,
    RunErrorKind.RUN_INTERRUPTED.value: RunStage.STARTUP_RECOVERY.value,
    RunErrorKind.RUN_CANCELLED.value: RunStage.MAP.value,  # 用户取消大多在 Map 阶段
    RunErrorKind.QA_QUESTION_EMPTY.value: RunStage.VALIDATE.value,
    RunErrorKind.QA_QUESTION_TOO_LONG.value: RunStage.VALIDATE.value,
}


def infer_stage_from_kind(error_kind: str) -> str:
    """根据 error_kind 推断对应的 error_stage（减少调用方手写 stage 的心智负担）。"""
    return _KIND_TO_STAGE.get(error_kind, RunStage.VALIDATE.value)
