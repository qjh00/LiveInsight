"""时间范围语义单元测试：左闭右开 [from_at, to_at)。"""
from __future__ import annotations

import math

import pytest

from liveinsight.domain.errors import RangeError
from liveinsight.domain.ranges import in_range, validate_range


class TestValidateRange:
    def test_none_bounds_skip_validation(self):
        validate_range(None, None)  # 整场查询，不抛
        validate_range(100.0, None)
        validate_range(None, 200.0)

    def test_from_greater_equal_to_rejected(self):
        with pytest.raises(RangeError) as exc:
            validate_range(200.0, 100.0)
        assert exc.value.code == "RANGE_INVALID"
        with pytest.raises(RangeError):
            validate_range(100.0, 100.0)

    def test_non_finite_rejected(self):
        with pytest.raises(RangeError):
            validate_range(float("nan"), 100.0)
        with pytest.raises(RangeError):
            validate_range(0.0, float("inf"))

    def test_valid_range_passes(self):
        validate_range(100.0, 200.0)  # 不抛


class TestInRange:
    def test_left_closed_included(self):
        assert in_range(100.0, 100.0, 200.0) is True

    def test_right_open_excluded(self):
        assert in_range(200.0, 100.0, 200.0) is False

    def test_inside_included(self):
        assert in_range(150.0, 100.0, 200.0) is True

    def test_outside_excluded(self):
        assert in_range(99.0, 100.0, 200.0) is False
        assert in_range(201.0, 100.0, 200.0) is False

    def test_none_bounds_unbounded(self):
        assert in_range(50.0, None, None) is True
        assert in_range(50.0, 100.0, None) is False  # 有下界
        assert in_range(50.0, None, 100.0) is True
