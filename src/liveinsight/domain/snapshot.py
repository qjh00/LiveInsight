"""快照冻结领域规则（纯函数，零框架依赖）。

职责：
  1. build_selection_keys() —— 从 c000001 生成稳定短键（模型 Map/Reduce 引用用）
  2. compute_payload_sha256() —— 对快照评论投影计算确定性哈希（完整性校验用）
  3. verify_snapshot_integrity() —— 校验 analyzed_count、payload_sha256、selection_key 唯一性

不负责：写数据库、读评论表、调模型（那些是应用层 + 适配器层的事）。
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from enum import Enum


# ============================================================
# selection_key 常量
# ============================================================

SELECTION_KEY_PREFIX = "c"
SELECTION_KEY_WIDTH = 6  # c000001 的 6 位零填充


def build_selection_keys(n: int) -> list[str]:
    """生成 n 个稳定 selection_key：c000001..c00000N。

    用途：模型在 Map/Reduce 阶段用 selection_key 引用评论，
    比 comment_id（UUID-like）短得多，token 更省。

    格式：前缀 'c' + 6 位零填充十进制序号。
    """
    if n < 0:
        raise ValueError(f"selection_key 数量不能为负：{n}")
    return [f"{SELECTION_KEY_PREFIX}{i+1:0{SELECTION_KEY_WIDTH}d}" for i in range(n)]


# ============================================================
# payload_sha256
# ============================================================

def compute_payload_sha256(comments_sorted: list[dict]) -> str:
    """对快照内评论投影计算确定性 SHA-256 哈希。

    规则：
      1. 按 selection_key 升序排序（不依赖输入顺序）
      2. 每行格式：selection_key|occurred_at|author_name_masked|content
      3. 行间用 \\n 连接，整体 UTF-8 编码后算 SHA-256

    同输入永远同输出；空列表 → SHA-256("")。
    """
    sorted_rows = sorted(comments_sorted, key=lambda x: x["selection_key"])
    lines = [
        f"{r['selection_key']}|{r['occurred_at']}|"
        f"{r['author_name_masked']}|{r['content']}"
        for r in sorted_rows
    ]
    blob = "\n".join(lines).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


# ============================================================
# 完整性校验
# ============================================================

class SnapshotIntegrityStatus(str, Enum):
    OK = "ok"
    COUNT_MISMATCH = "count_mismatch"
    HASH_MISMATCH = "hash_mismatch"
    DUPLICATE_KEY = "duplicate_selection_key"


@dataclass(frozen=True)
class SnapshotIntegrity:
    """快照完整性校验结果。"""
    status: SnapshotIntegrityStatus
    count_mismatch: bool
    hash_mismatch: bool
    duplicate_keys: list[str] = field(default_factory=list)

    @property
    def is_ok(self) -> bool:
        return self.status == SnapshotIntegrityStatus.OK


def verify_snapshot_integrity(
    snapshot_meta: dict,
    snapshot_comments: list[dict],
) -> SnapshotIntegrity:
    """校验快照是否完整（EXC-011）。

    检查项：
      1. analyzed_count == len(snapshot_comments)
      2. payload_sha256 是否匹配重新计算的哈希
      3. selection_key 是否唯一

    校验**失败不修复**——只返回状态，由调用方决定 fail-closed 处理。
    """
    expected_count = snapshot_meta.get("analyzed_count", -1)
    actual_count = len(snapshot_comments)
    count_ok = (expected_count == actual_count)

    expected_hash = snapshot_meta.get("payload_sha256", "")
    actual_hash = compute_payload_sha256(snapshot_comments)
    hash_ok = (expected_hash == actual_hash)

    seen: dict[str, int] = {}
    duplicates: list[str] = []
    for r in snapshot_comments:
        key = r["selection_key"]
        seen[key] = seen.get(key, 0) + 1
        if seen[key] == 2:  # 只记录重复键一次
            duplicates.append(key)

    if not count_ok:
        status = SnapshotIntegrityStatus.COUNT_MISMATCH
    elif not hash_ok:
        status = SnapshotIntegrityStatus.HASH_MISMATCH
    elif duplicates:
        status = SnapshotIntegrityStatus.DUPLICATE_KEY
    else:
        status = SnapshotIntegrityStatus.OK

    return SnapshotIntegrity(
        status=status,
        count_mismatch=not count_ok,
        hash_mismatch=not hash_ok,
        duplicate_keys=duplicates,
    )
