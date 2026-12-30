"""多轮追问 domain 层纯函数单元测试（DEV-31 REQ-31-01，先红后绿）。

覆盖（specs/dev-31-multi-turn-qa.md §六）：
  - 线程判定：新开 / 延续 / 范围变化断开 / 场次变化断开 / 10 轮深度上限
  - 上下文组装：最近 3 轮 succeeded、排除失败轮次、不含评论原文与证据键、
    空历史返回空串、确定性（同输入两次输出逐字节一致）

零框架依赖：只测纯函数，不碰数据库 / 模型 / FastAPI。
"""
from __future__ import annotations

import pytest

from liveinsight.domain.qa_rules import (
    CONTEXT_WINDOW_TURNS,
    MAX_THREAD_TURNS,
    QAThreadPrior,
    QATurn,
    ThreadDecision,
    ThreadDepthError,
    assemble_context,
    decide_thread,
)


# ============================================================
# 线程判定
# ============================================================

class TestDecideThread:
    def test_thread_new_when_no_prior_run(self):
        """无历史 run 提交 → 新建线程，turn_no=1。"""
        d = decide_thread(prior=None, session_id="ses_x", from_at=None, to_at=None)
        assert d.continued is False
        assert d.turn_no == 1
        assert d.thread_id.startswith("thr_")
        assert len(d.thread_id) == 4 + 12  # thr_ + uuid[:12]（与既有 ID 前缀约定一致）

    def test_thread_continues_same_range(self):
        """同场次同范围已有 run → 继承 thread_id，turn_no 递增。"""
        prior = QAThreadPrior(
            thread_id="thr_abc123def456",
            session_id="ses_x",
            from_at=100.0,
            to_at=200.0,
            max_turn_no=2,
        )
        d = decide_thread(prior, "ses_x", 100.0, 200.0)
        assert d.continued is True
        assert d.thread_id == "thr_abc123def456"
        assert d.turn_no == 3

    def test_thread_continues_when_both_range_none(self):
        """双 None 范围（全量）视为同范围，可延续。"""
        prior = QAThreadPrior(
            thread_id="thr_abc123def456",
            session_id="ses_x",
            from_at=None,
            to_at=None,
            max_turn_no=1,
        )
        d = decide_thread(prior, "ses_x", None, None)
        assert d.continued is True
        assert d.turn_no == 2

    def test_thread_breaks_on_range_change(self):
        """同场次但时间范围不同 → 新线程。"""
        prior = QAThreadPrior(
            thread_id="thr_abc123def456",
            session_id="ses_x",
            from_at=100.0,
            to_at=200.0,
            max_turn_no=2,
        )
        d = decide_thread(prior, "ses_x", 100.0, 300.0)
        assert d.continued is False
        assert d.turn_no == 1
        assert d.thread_id.startswith("thr_")
        assert d.thread_id != "thr_abc123def456"

    def test_thread_breaks_on_session_change(self):
        """不同场次 → 新线程。"""
        prior = QAThreadPrior(
            thread_id="thr_abc123def456",
            session_id="ses_x",
            from_at=None,
            to_at=None,
            max_turn_no=1,
        )
        d = decide_thread(prior, "ses_y", None, None)
        assert d.continued is False
        assert d.turn_no == 1

    def test_thread_breaks_when_from_at_differs_only(self):
        """from_at 不同（to_at 相同）→ 新线程。"""
        prior = QAThreadPrior(
            thread_id="thr_abc123def456",
            session_id="ses_x",
            from_at=100.0,
            to_at=200.0,
            max_turn_no=1,
        )
        d = decide_thread(prior, "ses_x", 150.0, 200.0)
        assert d.continued is False

    def test_thread_depth_limit_10(self):
        """第 11 轮拒绝：线程已达上限，错误提示含"新线程"。"""
        prior = QAThreadPrior(
            thread_id="thr_abc123def456",
            session_id="ses_x",
            from_at=None,
            to_at=None,
            max_turn_no=MAX_THREAD_TURNS,  # 10
        )
        with pytest.raises(ThreadDepthError) as exc:
            decide_thread(prior, "ses_x", None, None)
        assert "新线程" in str(exc.value)

    def test_thread_depth_limit_boundary_turn_10_allowed(self):
        """边界：第 10 轮允许提交（只有第 11 轮拒绝）。"""
        prior = QAThreadPrior(
            thread_id="thr_abc123def456",
            session_id="ses_x",
            from_at=None,
            to_at=None,
            max_turn_no=MAX_THREAD_TURNS - 1,  # 9
        )
        d = decide_thread(prior, "ses_x", None, None)
        assert d.turn_no == MAX_THREAD_TURNS

    def test_thread_depth_error_is_value_error(self):
        """ThreadDepthError 兼容 ValueError 信封（路由层 400 口径）。"""
        assert issubclass(ThreadDepthError, ValueError)


# ============================================================
# 上下文组装
# ============================================================

def _turn(n: int, q: str, a: str, status: str = "succeeded") -> QATurn:
    return QATurn(turn_no=n, question=q, answer_summary=a, status=status)


class TestAssembleContext:
    def test_context_empty_when_no_history(self):
        """首轮无历史 → 空串，不报错。"""
        assert assemble_context([]) == ""

    def test_context_empty_when_all_unsucceeded(self):
        """全部轮次均非 succeeded → 空串（失败轮次不进上下文）。"""
        turns = [_turn(1, "q1", "a1", status="failed"),
                 _turn(2, "q2", "a2", status="cancelled")]
        assert assemble_context(turns) == ""

    def test_context_assembles_last_3_succeeded(self):
        """5 轮含 1 轮 failed → 取最近 3 条 succeeded，按轮次升序输出。"""
        turns = [
            _turn(1, "q1", "a1"),
            _turn(2, "q2", "a2", status="failed"),
            _turn(3, "q3", "a3"),
            _turn(4, "q4", "a4"),
            _turn(5, "q5", "a5"),
        ]
        text = assemble_context(turns)
        # 升序：3、4、5；第 1 轮超出窗口、第 2 轮 failed 均不出现
        assert text.index("q3") < text.index("q4") < text.index("q5")
        assert "q1" not in text
        assert "q2" not in text
        assert "a3" in text and "a4" in text and "a5" in text

    def test_context_window_constant_is_3(self):
        assert CONTEXT_WINDOW_TURNS == 3

    def test_context_excludes_comments_and_keys(self):
        """输出逐字节等于确定格式：仅问题+回答摘要，不含评论原文/昵称/证据键。

        QATurn 结构上只含 turn_no/question/answer_summary/status 四字段，
        用整串相等断言钉死"没有任何额外内容混入"。
        """
        turns = [_turn(7, "那价格问题呢", "价格相关集中在 100-200 元区间")]
        text = assemble_context(turns)
        assert text == (
            "【第7轮】\n"
            "问题：那价格问题呢\n"
            "回答摘要：价格相关集中在 100-200 元区间"
        )
        # 证据键/评论标记不得出现（双保险）
        assert "c0000" not in text
        assert "selection" not in text
        assert "昵称" not in text

    def test_context_deterministic(self):
        """同输入两次组装 → 输出逐字节一致。"""
        turns = [
            _turn(1, "q1", "a1"),
            _turn(2, "q2", "a2", status="failed"),
            _turn(3, "q3", "a3"),
            _turn(4, "q4", "a4"),
        ]
        assert assemble_context(turns) == assemble_context(list(turns))

    def test_context_turn_order_normalized(self):
        """乱序输入 → 输出仍按 turn_no 升序。"""
        turns = [_turn(3, "q3", "a3"), _turn(1, "q1", "a1"), _turn(2, "q2", "a2")]
        text = assemble_context(turns)
        assert text.index("q1") < text.index("q2") < text.index("q3")


# ============================================================
# 数据结构约束
# ============================================================

class TestStructures:
    def test_thread_decision_fields(self):
        d = ThreadDecision(thread_id="thr_x", turn_no=1, continued=False)
        assert d.thread_id == "thr_x"
        assert d.turn_no == 1
        assert d.continued is False

    def test_max_thread_turns_constant(self):
        assert MAX_THREAD_TURNS == 10
