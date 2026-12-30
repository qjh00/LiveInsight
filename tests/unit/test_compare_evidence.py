"""DEV-32 T6：多快照证据校验（纯函数 check_compare_evidence）。

零信任确定性校验：模型输出的每条证据引用 (source_session_id, selection_key)
必须能在**对应场次**的快照 key 集合里解析，否则标 invalid。结论不丢弃，
全部引用无效时标 evidence_status="insufficient" 但保留（BR-32-04）。

UT-32-20：key 不在该场快照 → invalid / reason=key_not_in_snapshot
UT-32-21：一条结论全部引用 invalid → 保留但 evidence_status=insufficient
UT-32-22：source_session 不在输入内 → 该引用所有 key 全 invalid
"""
from __future__ import annotations

from liveinsight.domain.evidence import check_compare_evidence

# ses_a 快照有 c001/c002；ses_b 快照有 c003
SNAPSHOT_KEYS = {
    "ses_a": {"c001", "c002"},
    "ses_b": {"c003"},
}


def _item(evidence, label="x"):
    return {"category": "common", "label": label, "summary": "s", "evidence": evidence}


class TestCheckCompareEvidence:
    def test_有效引用标记valid且sufficient(self):
        res = check_compare_evidence([_item([{"session_id": "ses_a", "selection_keys": ["c001"]}])], SNAPSHOT_KEYS)
        assert len(res) == 1
        assert res[0].evidence_status == "sufficient"
        assert res[0].citations[0].status == "valid"
        assert res[0].citations[0].reason is None
        assert res[0].valid_keys == ["c001"]

    def test_key不在该场快照标记invalid(self):  # UT-32-20
        res = check_compare_evidence([_item([{"session_id": "ses_a", "selection_keys": ["c999"]}])], SNAPSHOT_KEYS)
        assert res[0].evidence_status == "insufficient"
        assert res[0].citations[0].status == "invalid"
        assert res[0].citations[0].reason == "key_not_in_snapshot"

    def test_source_session不在输入全标invalid(self):  # UT-32-22
        res = check_compare_evidence([_item([{"session_id": "ses_z", "selection_keys": ["c001", "c002"]}])], SNAPSHOT_KEYS)
        assert res[0].evidence_status == "insufficient"
        assert all(c.status == "invalid" for c in res[0].citations)
        assert all(c.reason == "source_session_not_in_inputs" for c in res[0].citations)

    def test_全部引用invalid结论保留但标insufficient(self):  # UT-32-21
        res = check_compare_evidence([_item([
            {"session_id": "ses_a", "selection_keys": ["c999"]},
            {"session_id": "ses_z", "selection_keys": ["c001"]},
        ])], SNAPSHOT_KEYS)
        assert len(res) == 1  # 结论保留，不丢弃
        assert res[0].evidence_status == "insufficient"
        assert res[0].total_violations == 2

    def test_混合有效无效_sufficient且只保留有效key(self):
        res = check_compare_evidence([_item([
            {"session_id": "ses_a", "selection_keys": ["c001", "c999"]},
            {"session_id": "ses_b", "selection_keys": ["c003"]},
        ])], SNAPSHOT_KEYS)
        assert res[0].evidence_status == "sufficient"
        assert sorted(res[0].valid_keys) == ["c001", "c003"]
        assert res[0].invalid_keys == ["c999"]
        assert res[0].total_violations == 1

    def test_跨场不能借用别场的key(self):
        # c001 在 ses_a 存在，但引用的是 ses_b → ses_b 快照里没有 c001 → invalid
        res = check_compare_evidence([_item([{"session_id": "ses_b", "selection_keys": ["c001"]}])], SNAPSHOT_KEYS)
        assert res[0].citations[0].status == "invalid"
        assert res[0].citations[0].reason == "key_not_in_snapshot"

    def test_同一引用内重复key去重保持顺序(self):
        res = check_compare_evidence([_item([{"session_id": "ses_a", "selection_keys": ["c001", "c001", "c002"]}])], SNAPSHOT_KEYS)
        assert [c.selection_key for c in res[0].citations] == ["c001", "c002"]

    def test_非字符串key被忽略不计违规(self):
        res = check_compare_evidence([_item([{"session_id": "ses_a", "selection_keys": ["c001", 123, None]}])], SNAPSHOT_KEYS)
        assert res[0].evidence_status == "sufficient"
        assert len(res[0].citations) == 1
        assert res[0].total_violations == 0

    def test_空evidence列表_insufficient无引用(self):
        res = check_compare_evidence([_item([])], SNAPSHOT_KEYS)
        assert res[0].evidence_status == "insufficient"
        assert res[0].citations == []

    def test_evidence缺失_insufficient(self):
        res = check_compare_evidence([{"label": "x"}], SNAPSHOT_KEYS)
        assert res[0].evidence_status == "insufficient"

    def test_空items返回空列表(self):
        assert check_compare_evidence([], SNAPSHOT_KEYS) == []

    def test_多条结论各自独立校验(self):
        res = check_compare_evidence([
            _item([{"session_id": "ses_a", "selection_keys": ["c001"]}], label="A"),  # sufficient
            _item([{"session_id": "ses_z", "selection_keys": ["c001"]}], label="B"),  # insufficient
        ], SNAPSHOT_KEYS)
        assert [r.evidence_status for r in res] == ["sufficient", "insufficient"]
