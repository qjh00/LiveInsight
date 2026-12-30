"""DEV-13 运行状态机单元测试（run_state.py）。

覆盖 S1-S5：合法/非法迁移、终态判断、错误分类、run_id 唯一性、阶段推断。
"""
from __future__ import annotations

import pytest

from liveinsight.domain.run_state import (
    RunStatus,
    RunStage,
    RunErrorKind,
    can_transition,
    is_terminal,
    transitions_from,
    classify_error,
    make_run_id,
    infer_stage_from_kind,
)


# ============================================================
# S1: 合法状态迁移
# ============================================================

class TestValidTransitions:
    def test_queued_to_running(self):
        assert can_transition("queued", "running") is True

    def test_queued_to_failed(self):
        """queued 就失败（比如范围校验失败，直接 failed 不进 running）。"""
        assert can_transition("queued", "failed") is True

    def test_running_to_succeeded(self):
        assert can_transition("running", "succeeded") is True

    def test_running_to_empty(self):
        """running 发现范围内已被删光 → 空快照，终态 empty。"""
        assert can_transition("running", "empty") is True

    def test_running_to_failed(self):
        assert can_transition("running", "failed") is True

    def test_running_to_cancelled(self):
        assert can_transition("running", "cancelled") is True


# ============================================================
# S2: 非法状态迁移（终态不可回退 + 不存在的状态）
# ============================================================

class TestInvalidTransitions:
    def test_succeeded_cannot_go_back_to_running(self):
        assert can_transition("succeeded", "running") is False

    def test_failed_cannot_go_back_to_running(self):
        assert can_transition("failed", "running") is False

    def test_empty_cannot_go_back(self):
        assert can_transition("empty", "running") is False

    def test_cancelled_cannot_go_back(self):
        assert can_transition("cancelled", "running") is False

    def test_interrupted_cannot_go_back(self):
        assert can_transition("interrupted", "running") is False

    def test_succeeded_to_failed_not_allowed(self):
        assert can_transition("succeeded", "failed") is False

    def test_invalid_from_status(self):
        assert can_transition("does_not_exist", "running") is False

    def test_invalid_to_status(self):
        assert can_transition("running", "does_not_exist") is False

    def test_queued_to_succeeded_not_directly(self):
        """queued 不能跳过 running 直接 succeeded（必须经过执行阶段）。"""
        assert can_transition("queued", "succeeded") is False


# ============================================================
# 终态判断
# ============================================================

class TestTerminalStatus:
    def test_succeeded_is_terminal(self):
        assert is_terminal("succeeded") is True

    def test_running_is_not_terminal(self):
        assert is_terminal("running") is False

    def test_interrupted_is_terminal(self):
        """启动恢复把 running → interrupted，interrupted 是终态。"""
        assert is_terminal("interrupted") is True

    def test_invalid_status_not_terminal(self):
        assert is_terminal("garbage") is False


# ============================================================
# transitions_from
# ============================================================

class TestTransitionsFrom:
    def test_queued_options(self):
        assert transitions_from("queued") == {"running", "failed"}

    def test_running_options(self):
        assert transitions_from("running") == {"succeeded", "empty", "failed", "cancelled"}

    def test_terminal_has_no_options(self):
        assert transitions_from("succeeded") == set()
        assert transitions_from("failed") == set()
        assert transitions_from("cancelled") == set()

    def test_invalid_status_empty(self):
        assert transitions_from("nope") == set()


# ============================================================
# S3: 错误分类 + stage 推断
# ============================================================

class TestErrorClassification:
    def test_classify_error_returns_dict(self):
        d = classify_error("MAP_CHUNK_FAILED", "map", "第 2 块超时")
        assert d["error_kind"] == "MAP_CHUNK_FAILED"
        assert d["error_stage"] == "map"
        assert "第 2 块超时" in d["error_detail_masked"]

    def test_classify_error_detail_truncated(self):
        long_detail = "x" * 1000
        d = classify_error("UNKNOWN", "validate", long_detail)
        assert len(d["error_detail_masked"]) == 500
        assert d["error_detail_masked"] == "x" * 500

    def test_classify_error_empty_detail(self):
        d = classify_error("UNKNOWN", "validate", "")
        assert d["error_detail_masked"] == ""

    def test_infer_stage_range_empty(self):
        assert infer_stage_from_kind("RANGE_EMPTY") == "validate"

    def test_infer_stage_range_too_large(self):
        assert infer_stage_from_kind("RANGE_TOO_LARGE") == "validate"

    def test_infer_stage_map_chunk_failed(self):
        assert infer_stage_from_kind("MAP_CHUNK_FAILED") == "map"

    def test_infer_stage_reduce_failed(self):
        assert infer_stage_from_kind("REDUCE_FAILED") == "reduce"

    def test_infer_stage_interrupted(self):
        assert infer_stage_from_kind("RUN_INTERRUPTED") == "startup_recovery"

    def test_infer_stage_cancelled(self):
        assert infer_stage_from_kind("RUN_CANCELLED") == "map"

    def test_infer_stage_unknown_defaults_to_validate(self):
        assert infer_stage_from_kind("NOT_A_REAL_KIND") == "validate"


# ============================================================
# S4: make_run_id 唯一性 + 格式
# ============================================================

class TestMakeRunId:
    def test_format(self):
        rid = make_run_id()
        assert rid.startswith("run_")
        # run_ + 12 位十六进制 → 16 字符
        assert len(rid) == 16
        hex_part = rid[4:]
        # 全是十六进制字符
        assert all(c in "0123456789abcdef" for c in hex_part)

    def test_uniqueness(self):
        ids = {make_run_id() for _ in range(100)}
        assert len(ids) == 100  # 100 次调用无冲突

    def test_multiple_calls_different(self):
        a = make_run_id()
        b = make_run_id()
        assert a != b


# ============================================================
# S5: RunStatus / RunStage 枚举值正确
# ============================================================

class TestEnumValues:
    def test_run_status_seven_states(self):
        assert len(RunStatus) == 7
        assert RunStatus.QUEUED.value == "queued"
        assert RunStatus.RUNNING.value == "running"
        assert RunStatus.SUCCEEDED.value == "succeeded"
        assert RunStatus.EMPTY.value == "empty"
        assert RunStatus.FAILED.value == "failed"
        assert RunStatus.CANCELLED.value == "cancelled"
        assert RunStatus.INTERRUPTED.value == "interrupted"

    def test_run_stage_enum(self):
        assert RunStage.VALIDATE.value == "validate"
        assert RunStage.SNAPSHOT.value == "snapshot"
        assert RunStage.CHUNK_PLAN.value == "chunk_plan"
        assert RunStage.MAP.value == "map"
        assert RunStage.REDUCE.value == "reduce"
        assert RunStage.EVIDENCE.value == "evidence"
        assert RunStage.PERSIST.value == "persist"
        assert RunStage.STARTUP_RECOVERY.value == "startup_recovery"

    def test_run_error_kind_enum(self):
        """至少包含 MVP 设计的 11 种。"""
        expected = {
            "RANGE_EMPTY", "RANGE_TOO_LARGE", "SESSION_NOT_FOUND",
            "CHUNK_EXCEEDS_LIMIT", "SNAPSHOT_CORRUPT",
            "MAP_CHUNK_FAILED", "REDUCE_FAILED",
            "RUN_INTERRUPTED", "RUN_CANCELLED", "MODEL_UNAVAILABLE", "UNKNOWN",
        }
        actual = {e.value for e in RunErrorKind}
        assert expected.issubset(actual)
