"""DEV-43 R-43-03：候选场次前置筛选纯函数单测（只依赖场次字段：平台/创建时间）。"""
from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

from liveinsight.api.session_view_helpers import (
    candidate_sessions,
    parse_filter_params,
    session_matches_candidate_filters,
    session_matches_filters,
)


def _sessions():
    return [
        SimpleNamespace(session_id="s1", platform="douyin", created_at=datetime(2026, 12, 1, 10, 0).timestamp()),
        SimpleNamespace(session_id="s2", platform="bilibili", created_at=datetime(2026, 12, 5, 23, 0).timestamp()),
        SimpleNamespace(session_id="s3", platform="douyin", created_at=datetime(2026, 12, 6, 0, 30).timestamp()),
        SimpleNamespace(session_id="s4", platform="douyin", created_at=None),
    ]


class TestCandidateSessions:
    def test_platform_only(self):
        parsed = parse_filter_params("douyin", None, None, None)
        ids = [s.session_id for s in candidate_sessions(_sessions(), parsed)]
        assert ids == ["s1", "s3", "s4"]

    def test_date_range_left_closed_right_open(self):
        parsed = parse_filter_params(None, "2026-12-01", "2026-12-05", None)
        ids = [s.session_id for s in candidate_sessions(_sessions(), parsed)]
        assert ids == ["s1", "s2"]  # 12-06 00:30 越界；created_at=None 不命中

    def test_invalid_date_ignored(self):
        parsed = parse_filter_params(None, "bad", "2026-12-05", None)
        assert parsed["error"] is not None
        ids = [s.session_id for s in candidate_sessions(_sessions(), parsed)]
        assert ids == ["s1", "s2", "s3", "s4"]

    def test_equivalent_to_full_filter_when_no_data_type(self):
        cases = [
            parse_filter_params(None, None, None, None),
            parse_filter_params("douyin", None, None, None),
            parse_filter_params(None, "2026-12-02", "2026-12-06", None),
            parse_filter_params("douyin", "2026-12-01", "2026-12-05", None),
            parse_filter_params(None, "2026-12-05", "2026-12-01", None),
        ]
        sessions = _sessions()
        for parsed in cases:
            assert [s.session_id for s in candidate_sessions(sessions, parsed)] == [
                s.session_id for s in sessions if session_matches_filters(s, {}, parsed)
            ]

    def test_data_type_not_applied_in_candidate(self):
        parsed = parse_filter_params(None, None, None, "live")
        # candidate 不读取 primary_map / data_type
        assert [s.session_id for s in candidate_sessions(_sessions(), parsed)] == ["s1", "s2", "s3", "s4"]
        assert session_matches_candidate_filters(_sessions()[0], parsed) is True
