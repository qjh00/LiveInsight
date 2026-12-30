"""DEV-08 快照领域层单元测试：纯函数，零框架依赖。"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass

import pytest

from liveinsight.domain.snapshot import (
    SnapshotIntegrity,
    SnapshotIntegrityStatus,
    build_selection_keys,
    compute_payload_sha256,
    verify_snapshot_integrity,
)


# ============================================================
# selection_key 生成：固定格式 c000001..c00000N
# ============================================================

class TestBuildSelectionKeys:
    def test_zero_returns_empty_list(self):
        assert build_selection_keys(0) == []

    def test_one(self):
        assert build_selection_keys(1) == ["c000001"]

    def test_sixty(self):
        keys = build_selection_keys(60)
        assert len(keys) == 60
        assert keys[0] == "c000001"
        assert keys[59] == "c000060"

    def test_five_thousand(self):
        keys = build_selection_keys(5000)
        assert len(keys) == 5000
        assert keys[0] == "c000001"
        assert keys[4999] == "c005000"

    def test_stable_deterministic(self):
        """同 n → 每次生成相同序列（纯函数）。"""
        a = build_selection_keys(100)
        b = build_selection_keys(100)
        assert a == b

    def test_negative_rejected(self):
        with pytest.raises(ValueError):
            build_selection_keys(-1)


# ============================================================
# payload_sha256：确定性哈希
# ============================================================

class TestComputePayloadSha256:
    def test_empty_returns_fixed_hash(self):
        h1 = compute_payload_sha256([])
        h2 = compute_payload_sha256([])
        assert h1 == h2
        # 空列表的 SHA256 固定值（预先算好）
        assert h1 == hashlib.sha256(b"").hexdigest()

    def test_same_input_same_hash(self):
        rows = [
            {"selection_key": "c000001", "occurred_at": 100.0,
             "author_name_masked": "用户A3F2", "content": "你好"},
            {"selection_key": "c000002", "occurred_at": 200.0,
             "author_name_masked": "用户B1C3", "content": "在吗"},
        ]
        assert compute_payload_sha256(rows) == compute_payload_sha256(rows)

    def test_different_input_different_hash(self):
        rows_a = [
            {"selection_key": "c000001", "occurred_at": 100.0,
             "author_name_masked": "用户A", "content": "你好"},
        ]
        rows_b = [
            {"selection_key": "c000001", "occurred_at": 100.0,
             "author_name_masked": "用户A", "content": "再见"},
        ]
        assert compute_payload_sha256(rows_a) != compute_payload_sha256(rows_b)

    def test_sorted_by_selection_key_before_hash(self):
        """输入顺序不同，但 selection_key 相同 → 哈希相同（确定性）。"""
        rows_a = [
            {"selection_key": "c000002", "occurred_at": 200.0,
             "author_name_masked": "用户B", "content": "在吗"},
            {"selection_key": "c000001", "occurred_at": 100.0,
             "author_name_masked": "用户A", "content": "你好"},
        ]
        rows_b = [
            {"selection_key": "c000001", "occurred_at": 100.0,
             "author_name_masked": "用户A", "content": "你好"},
            {"selection_key": "c000002", "occurred_at": 200.0,
             "author_name_masked": "用户B", "content": "在吗"},
        ]
        assert compute_payload_sha256(rows_a) == compute_payload_sha256(rows_b)


# ============================================================
# 完整性校验（EXC-011）
# ============================================================

def _snapshot_meta(analyzed_count, payload_sha256):
    return {
        "snapshot_id": "snp_test",
        "analyzed_count": analyzed_count,
        "payload_sha256": payload_sha256,
    }


def _snapshot_comments(rows):
    """构造带 selection_key 的评论行。"""
    return rows


class TestVerifyIntegrity:
    def test_perfect_match(self):
        rows = [
            {"selection_key": "c000001", "occurred_at": 100.0,
             "author_name_masked": "用户A", "content": "你好"},
            {"selection_key": "c000002", "occurred_at": 200.0,
             "author_name_masked": "用户B", "content": "在吗"},
        ]
        meta = _snapshot_meta(len(rows), compute_payload_sha256(rows))
        result = verify_snapshot_integrity(meta, rows)
        assert result.status == SnapshotIntegrityStatus.OK

    def test_count_mismatch(self):
        rows = [{"selection_key": "c000001", "occurred_at": 100.0,
                 "author_name_masked": "用户A", "content": "你好"}]
        # meta 说 analyzed_count=5 但实际只有 1 条
        meta = _snapshot_meta(5, compute_payload_sha256(rows))
        result = verify_snapshot_integrity(meta, rows)
        assert result.status == SnapshotIntegrityStatus.COUNT_MISMATCH

    def test_hash_mismatch(self):
        rows = [{"selection_key": "c000001", "occurred_at": 100.0,
                 "author_name_masked": "用户A", "content": "你好"}]
        # meta 的 payload_sha256 是假的
        meta = _snapshot_meta(len(rows), "deadbeef" * 8)
        result = verify_snapshot_integrity(meta, rows)
        assert result.status == SnapshotIntegrityStatus.HASH_MISMATCH

    def test_empty_comments_zero_count_ok(self):
        rows = []
        meta = _snapshot_meta(0, hashlib.sha256(b"").hexdigest())
        result = verify_snapshot_integrity(meta, rows)
        assert result.status == SnapshotIntegrityStatus.OK

    def test_duplicate_selection_keys_in_rows(self):
        rows = [
            {"selection_key": "c000001", "occurred_at": 100.0,
             "author_name_masked": "用户A", "content": "你好"},
            {"selection_key": "c000001", "occurred_at": 200.0,  # 重复！
             "author_name_masked": "用户B", "content": "在吗"},
        ]
        meta = _snapshot_meta(len(rows), compute_payload_sha256(rows))
        result = verify_snapshot_integrity(meta, rows)
        assert result.status == SnapshotIntegrityStatus.DUPLICATE_KEY

    def test_no_corruption_flags_all_ok_fields(self):
        rows = [
            {"selection_key": "c000001", "occurred_at": 100.0,
             "author_name_masked": "用户A", "content": "你好"},
        ]
        meta = _snapshot_meta(len(rows), compute_payload_sha256(rows))
        result = verify_snapshot_integrity(meta, rows)
        assert result.status == SnapshotIntegrityStatus.OK
        assert result.count_mismatch is False
        assert result.hash_mismatch is False
        assert result.duplicate_keys == []
