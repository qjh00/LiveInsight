"""DEV-41 R-41-06：场次筛选/主来源/日期解析共用纯函数单测（先红后绿）。

覆盖 specs/dev-41-session-data-ux-and-evidence-round.md §8.1 UT-41-HELP-01~04。
"""
from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

from liveinsight.api.session_view_helpers import (
    DATE_FILTER_ERROR,
    PRIMARY_SOURCE_LABELS,
    filter_sessions,
    format_created_date,
    parse_filter_params,
    primary_source_from_counts,
    primary_source_label,
    session_matches_filters,
)


class TestPrimarySource:
    """UT-41-HELP-01：主来源归并 / 并列优先级 / 无数据。"""

    def test_六种来源类型归并正确(self):
        assert primary_source_from_counts({"live_comment": 3}) == "live"
        for st in ("csv_upload", "xlsx_upload", "json_upload"):
            assert primary_source_from_counts({st: 2}) == "upload"
        assert primary_source_from_counts({"mock": 4}) == "mock"
        assert primary_source_from_counts({"weird_source": 5}) == "other"
        assert primary_source_from_counts({"weird_source": 5, "csv_upload": 1}) == "other"

    def test_多来源按数量最多者归类(self):
        assert primary_source_from_counts({"live_comment": 3, "csv_upload": 1}) == "live"
        assert primary_source_from_counts({"live_comment": 1, "csv_upload": 4}) == "upload"
        assert primary_source_from_counts({"xlsx_upload": 2, "json_upload": 2, "mock": 1}) == "upload"

    def test_并列按固定优先级_live_upload_mock_other(self):
        assert primary_source_from_counts({"live_comment": 2, "csv_upload": 2}) == "live"
        assert primary_source_from_counts({"csv_upload": 2, "mock": 2}) == "upload"
        assert primary_source_from_counts({"mock": 2, "unknown_x": 2}) == "mock"
        assert primary_source_from_counts({"unknown_x": 1, "unknown_y": 1}) == "other"

    def test_无评论为空映射归为无数据(self):
        assert primary_source_from_counts({}) == "none"
        assert primary_source_from_counts({"live_comment": 0}) == "none"

    def test_中文标签映射完整(self):
        assert PRIMARY_SOURCE_LABELS == {
            "live": "真实采集",
            "upload": "上传文件",
            "mock": "演示数据",
            "other": "其他来源",
            "none": "无数据",
        }
        for key, label in PRIMARY_SOURCE_LABELS.items():
            assert primary_source_label(key) == label
        assert primary_source_label("not-a-key") == "无数据"


class TestFilterParams:
    """UT-41-HELP-02/03：日期参数解析与白名单。"""

    def test_合法日期返回本地自然日边界(self):
        parsed = parse_filter_params(None, "2026-12-01", "2026-12-05", None)
        assert parsed["error"] is None
        expected_from = datetime(2026, 12, 1, 0, 0, 0).timestamp()
        expected_to = datetime(2026, 12, 6, 0, 0, 0).timestamp()  # 含 12-05 当天：左闭右开
        assert parsed["from_ts"] == expected_from
        assert parsed["to_ts"] == expected_to
        assert parsed["date_from"] == "2026-12-01"
        assert parsed["date_to"] == "2026-12-05"

    def test_单端日期只限制一端(self):
        p1 = parse_filter_params(None, "2026-12-01", None, None)
        assert p1["error"] is None and p1["from_ts"] is not None and p1["to_ts"] is None
        p2 = parse_filter_params(None, None, "2026-12-05", None)
        assert p2["error"] is None and p2["from_ts"] is None and p2["to_ts"] is not None

    def test_非法日期格式返回错误并忽略时间条件(self):
        for bad in ("2026-13-99", "2026/12/01", "20261201", "not-a-date", "2026-02-30"):
            parsed = parse_filter_params(None, bad, None, None)
            assert parsed["error"] == DATE_FILTER_ERROR, bad
            assert parsed["from_ts"] is None and parsed["to_ts"] is None

    def test_开始晚于结束返回错误并忽略时间条件(self):
        parsed = parse_filter_params(None, "2026-12-05", "2026-12-01", None)
        assert parsed["error"] == DATE_FILTER_ERROR
        assert parsed["from_ts"] is None and parsed["to_ts"] is None
        assert "YYYY-MM-DD" in DATE_FILTER_ERROR

    def test_同日两端合法且包含当天(self):
        parsed = parse_filter_params(None, "2026-12-05", "2026-12-05", None)
        assert parsed["error"] is None
        assert parsed["to_ts"] - parsed["from_ts"] == timedelta(days=1).total_seconds()

    def test_平台与数据类型白名单(self):
        ok = parse_filter_params("douyin", None, None, "upload")
        assert ok["platform"] == "douyin" and ok["data_type"] == "upload"
        unknown = parse_filter_params("weibo", None, None, "not-a-type")
        assert unknown["platform"] is None and unknown["data_type"] is None
        assert unknown["error"] is None
        for platform in ("douyin", "kuaishou", "bilibili", "custom"):
            assert parse_filter_params(platform, None, None, None)["platform"] == platform
        for dt in ("live", "upload", "mock", "other", "none"):
            assert parse_filter_params(None, None, None, dt)["data_type"] == dt


class TestFilterSessions:
    """UT-41-HELP-04：场次筛选组合与顺序保持。"""

    def _sessions(self):
        return [
            SimpleNamespace(session_id="s1", platform="douyin", created_at=datetime(2026, 12, 1, 10, 0).timestamp()),
            SimpleNamespace(session_id="s2", platform="bilibili", created_at=datetime(2026, 12, 5, 23, 0).timestamp()),
            SimpleNamespace(session_id="s3", platform="douyin", created_at=datetime(2026, 12, 6, 0, 30).timestamp()),
        ]

    def test_组合筛选正确并保持输入顺序(self):
        sessions = self._sessions()
        primary = {"s1": "upload", "s2": "live", "s3": "upload"}
        parsed = parse_filter_params("douyin", "2026-12-01", "2026-12-05", "upload")
        assert parsed["error"] is None
        out = filter_sessions(sessions, primary, parsed)
        assert [s.session_id for s in out] == ["s1"]

        parsed2 = parse_filter_params(None, "2026-12-01", "2026-12-05", None)
        out2 = filter_sessions(sessions, primary, parsed2)
        assert [s.session_id for s in out2] == ["s1", "s2"]

        parsed3 = parse_filter_params(None, None, None, "live")
        assert [s.session_id for s in filter_sessions(sessions, primary, parsed3)] == ["s2"]

    def test_无筛选返回全部且单条匹配函数一致(self):
        sessions = self._sessions()
        primary = {"s1": "upload", "s2": "live", "s3": "none"}
        parsed = parse_filter_params(None, None, None, None)
        assert [s.session_id for s in filter_sessions(sessions, primary, parsed)] == ["s1", "s2", "s3"]
        assert session_matches_filters(sessions[2], primary, parsed) is True
        assert session_matches_filters(sessions[0], primary, parse_filter_params(None, None, None, "none")) is False
        assert session_matches_filters(sessions[0], primary, parse_filter_params("bilibili", None, None, None)) is False
