"""领域层：纯 Python 业务对象与确定性规则，不依赖 FastAPI/SQLAlchemy。"""
from liveinsight.domain.errors import DomainError, RangeError
from liveinsight.domain.identity import (
    dedup_key,
    detect_pii,
    mask_author_name,
    normalize_content,
)
from liveinsight.domain.models import (
    CommentEvent,
    ImportBatch,
    InsertStats,
    Run,
    Session,
    Snapshot,
    SnapshotComment,
)
from liveinsight.domain.ranges import in_range, validate_range

__all__ = [
    "CommentEvent",
    "DomainError",
    "ImportBatch",
    "InsertStats",
    "RangeError",
    "Run",
    "Session",
    "Snapshot",
    "SnapshotComment",
    "dedup_key",
    "detect_pii",
    "in_range",
    "mask_author_name",
    "normalize_content",
    "validate_range",
]
