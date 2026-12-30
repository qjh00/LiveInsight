"""DEV-32 T2：同房间多场对比的领域规则单元测试（domain 层纯函数，零框架依赖）。

覆盖 UT-32-10 ~ UT-32-13 + 问题长度 + 幂等键确定性：
  - 场次数量 1 / 6 → 拒绝；2 / 5 → 放行
  - 重复 session_id → 拒绝
  - room_id 不一致 / 为空 → 拒绝；全部相同非空 → 放行
  - compare_question 长度 ≤200 放行，>200 拒绝
  - compare_idempotency_key 确定性：同输入同键、顺序无关、问题不同键不同、前缀 cmp:
"""
from __future__ import annotations

import pytest

from liveinsight.domain.compare import (
    COMPARE_QUESTION_MAX,
    MAX_COMPARE_SESSIONS,
    MIN_COMPARE_SESSIONS,
    compare_idempotency_key,
    validate_compare_question,
    validate_no_duplicates,
    validate_same_room,
    validate_session_count,
)
from liveinsight.domain.models import Session


def _session(session_id: str, room_id: str | None = "room1") -> Session:
    return Session(
        session_id=session_id,
        name=session_id,
        platform="douyin",
        created_at=0.0,
        updated_at=0.0,
        room_id=room_id,
    )


# ============================================================
# UT-32-10：场次数量
# ============================================================
class TestSessionCount:
    def test_one_rejected(self):
        assert validate_session_count(["ses_a"]) is not None

    def test_empty_rejected(self):
        assert validate_session_count([]) is not None

    def test_six_rejected(self):
        ids = [f"ses_{i}" for i in range(6)]
        assert validate_session_count(ids) is not None

    def test_two_accepted(self):
        assert validate_session_count(["ses_a", "ses_b"]) is None

    def test_five_accepted(self):
        ids = [f"ses_{i}" for i in range(5)]
        assert validate_session_count(ids) is None

    def test_boundary_constants(self):
        assert MIN_COMPARE_SESSIONS == 2
        assert MAX_COMPARE_SESSIONS == 5


# ============================================================
# UT-32-12：重复场次
# ============================================================
class TestNoDuplicates:
    def test_duplicate_rejected(self):
        assert validate_no_duplicates(["ses_a", "ses_a", "ses_b"]) is not None

    def test_distinct_accepted(self):
        assert validate_no_duplicates(["ses_a", "ses_b", "ses_c"]) is None


# ============================================================
# UT-32-11：同房间
# ============================================================
class TestSameRoom:
    def test_all_same_nonnull_accepted(self):
        sessions = [_session("ses_a"), _session("ses_b"), _session("ses_c")]
        assert validate_same_room(sessions) is None

    def test_one_null_rejected(self):
        sessions = [_session("ses_a", "room1"), _session("ses_b", None)]
        assert validate_same_room(sessions) is not None

    def test_all_null_rejected(self):
        sessions = [_session("ses_a", None), _session("ses_b", None)]
        assert validate_same_room(sessions) is not None

    def test_different_rooms_rejected(self):
        sessions = [_session("ses_a", "room1"), _session("ses_b", "room2")]
        msg = validate_same_room(sessions)
        assert msg is not None
        assert "房间" in msg

    def test_returns_room_id_when_valid(self):
        # 合法时返回 None（表示无错误）；房间号由调用方从 sessions 取
        sessions = [_session("ses_a", "room-x"), _session("ses_b", "room-x")]
        assert validate_same_room(sessions) is None
        assert sessions[0].room_id == "room-x"


# ============================================================
# compare_question 长度
# ============================================================
class TestCompareQuestion:
    def test_none_accepted(self):
        assert validate_compare_question(None) is None

    def test_empty_accepted(self):
        # 空串视为"使用默认问题"，放行
        assert validate_compare_question("") is None

    def test_normal_accepted(self):
        assert validate_compare_question("看看问题有没有改善") is None

    def test_too_long_rejected(self):
        text = "中" * (COMPARE_QUESTION_MAX + 1)
        assert validate_compare_question(text) is not None

    def test_exactly_max_accepted(self):
        text = "中" * COMPARE_QUESTION_MAX
        assert validate_compare_question(text) is None


# ============================================================
# UT-32-13：幂等键确定性
# ============================================================
class TestIdempotencyKey:
    def test_same_input_same_key(self):
        k1 = compare_idempotency_key(["ses_a", "ses_b"], None)
        k2 = compare_idempotency_key(["ses_a", "ses_b"], None)
        assert k1 == k2

    def test_order_independent(self):
        # 用户选择顺序不同，但场次集合相同 → 同键（执行时按时间排序，幂等不受输入顺序影响）
        k1 = compare_idempotency_key(["ses_a", "ses_b", "ses_c"], None)
        k2 = compare_idempotency_key(["ses_c", "ses_a", "ses_b"], None)
        assert k1 == k2

    def test_different_question_different_key(self):
        k1 = compare_idempotency_key(["ses_a", "ses_b"], "问题甲")
        k2 = compare_idempotency_key(["ses_a", "ses_b"], "问题乙")
        assert k1 != k2

    def test_none_and_empty_question_same_key(self):
        # None 与空串都表示"默认问题"，应同键
        k1 = compare_idempotency_key(["ses_a", "ses_b"], None)
        k2 = compare_idempotency_key(["ses_a", "ses_b"], "")
        assert k1 == k2

    def test_prefix(self):
        k = compare_idempotency_key(["ses_a", "ses_b"], None)
        assert k.startswith("cmp:")

    def test_different_sessions_different_key(self):
        k1 = compare_idempotency_key(["ses_a", "ses_b"], None)
        k2 = compare_idempotency_key(["ses_a", "ses_c"], None)
        assert k1 != k2
