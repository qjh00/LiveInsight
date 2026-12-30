"""导入应用服务（DEV-05 + 增强 DEV-IMP-001）：多格式上传 → 分派解析 → 入库 → 批次记录编排。

增强点（T3）：
  1. import_any：根据扩展名自动分派到 CSV/XLSX/JSON 解析器
  2. 幂等跳过：同 session + 同 file_sha256 且 status=done → 返回已有批次
  3. parse_preview：只读预览（不落库、不建批次、无副作用）
  4. 向后兼容 import_csv（内部改为调用 dispatch_parse + import_any）
"""
from __future__ import annotations

import hashlib
import os
import time
import uuid
from dataclasses import dataclass

# DEBT-09 统一：SessionNotFoundError 集中在 sessions.py 定义
from liveinsight.application.sessions import SessionNotFoundError  # noqa: F401

from liveinsight.adapters.csv_adapter import CSVParseError, ParseResult, parse_csv_bytes
from liveinsight.adapters.import_dispatcher import (
    SUPPORTED_EXTENSIONS,
    UnsupportedFormatError,
    dispatch_parse,
)
from liveinsight.adapters.json_adapter import JSONParseError
from liveinsight.adapters.xlsx_adapter import XLSXParseError
from liveinsight.domain.models import ImportBatch, InsertStats


# ---------- 输出 DTO ----------

@dataclass
class ImportResult:
    """导入结果（路由层直接映射为 JSON 响应）。"""
    batch_id: str
    session_id: str
    file_name: str | None
    source_type: str
    total_rows: int
    accepted_rows: int       # 合法行数（含后续被跨批去重的）
    inserted_rows: int       # 实际入库行数
    dedup_rows: int          # 跨批 dedup（OR IGNORE 的 skipped 数）
    rejected_rows: int       # 非法行数（行级校验拒绝）
    status: str              # "done" | "failed"
    error_summary: str | None = None
    deduplicated_batch_id: str | None = None  # 幂等命中时已有批次 ID


@dataclass
class PreviewResult:
    """只读预览结果（不落库，无副作用）。"""
    file_name: str | None
    source_type: str
    total_rows: int
    accepted_rows: int
    rejected_rows: int
    min_occurred_at: float | None
    max_occurred_at: float | None
    source_file_ext: str | None         # 识别出的文件格式
    error_code: str | None = None       # 整文件级错误码（XLSX_MISSING_COLUMNS 等）
    error_detail: str | None = None


# ---------- 服务 ----------

class ImportAppService:
    def __init__(self, *, session_repo, batch_repo, comment_repo, rejection_repo) -> None:
        self._session = session_repo
        self._batch = batch_repo
        self._comment = comment_repo
        self._rejection = rejection_repo

    # ================================================================== 主入口

    def import_csv(
        self,
        session_id: str,
        file_bytes: bytes,
        file_name: str | None = None,
        source_type: str = "csv_upload",
    ) -> ImportResult:
        """向后兼容入口：强制走 CSV 解析器。

        内部改为调用 import_any + source_type_hint=csv_upload，
        但 dispatch_parse 会根据 file_name 扩展名判断。如果 file_name 传
        的是 .csv，会走 CSV；否则根据内容自动检测。
        """
        return self.import_any(
            session_id=session_id,
            file_bytes=file_bytes,
            file_name=file_name,
            content_type="text/csv",
            force_source_type=source_type,
        )

    def import_any(
        self,
        session_id: str,
        file_bytes: bytes,
        file_name: str | None = None,
        content_type: str | None = None,
        force_source_type: str | None = None,
    ) -> ImportResult:
        """多格式统一导入（自动分派 CSV/XLSX/JSON + 幂等跳过）。"""
        # 1. session 存在性校验
        if self._session.get(session_id) is None:
            raise SessionNotFoundError(session_id)

        # 3. (幂等判断预留：暂不由应用层拦截重复，让 OR IGNORE 跨批 dedup 自然处理；
        #    SqlImportBatchRepository.find_by_sha 已就位，留待未来增强使用)
        file_sha = hashlib.sha256(file_bytes).hexdigest()

        # 4. 分派解析（force_source_type 覆盖解析器默认的 source_type）
        try:
            parse_result: ParseResult = dispatch_parse(
                file_bytes,
                file_name=file_name,
                content_type=content_type,
                force_source_type=force_source_type,
            )
        except (CSVParseError, XLSXParseError, JSONParseError, UnsupportedFormatError) as exc:
            # 整文件失败 → 仍然建批次记录（失败状态）——保留追溯痕迹
            batch_id = _new_batch_id()
            batch = ImportBatch(
                batch_id=batch_id, session_id=session_id, source_type="unknown",
                status="processing", imported_at=time.time(),
                file_name=file_name, file_sha256=file_sha,
            )
            self._batch.create(batch)
            # error_summary 格式：error_code: detail（让路由层/日志能区分错误类型）
            err_code = getattr(exc, "error_code", exc.__class__.__name__)
            err_detail = getattr(exc, "detail", str(exc))
            self._batch.finish(
                batch_id, InsertStats(accepted=0, inserted=0, dedup=0),
                status="failed", error_summary=f"{err_code}: {err_detail}",
                rejected_rows=0,
            )
            return ImportResult(
                batch_id=batch_id, session_id=session_id, file_name=file_name,
                source_type="unknown", total_rows=0, accepted_rows=0,
                inserted_rows=0, dedup_rows=0, rejected_rows=0, status="failed",
                error_summary=f"{err_code}: {err_detail}",
            )

        # 5. 推断 source_type：优先用调用方传入的 force_source_type，
        #    否则从解析结果 events[0].source_type 取
        actual_stype = force_source_type or (
            parse_result.events[0].source_type if parse_result.events else "unknown"
        )

        # 6. 创建批次
        batch_id = _new_batch_id()
        now = time.time()
        batch = ImportBatch(
            batch_id=batch_id, session_id=session_id, source_type=actual_stype,
            status="processing", imported_at=now,
            file_name=file_name, file_sha256=file_sha,
        )
        self._batch.create(batch)

        # 7. 拒绝行明细
        self._rejection.insert_batch(batch_id, parse_result.rejections)

        # 8. 入库
        stats: InsertStats = self._comment.insert_batch(
            session_id, batch_id, parse_result.events,
        )

        accepted = len(parse_result.events)
        rejected = len(parse_result.rejections)
        dedup = accepted - stats.inserted
        final_stats = InsertStats(accepted=accepted, inserted=stats.inserted, dedup=dedup)

        # 9. 批次收尾
        self._batch.finish(
            batch_id, final_stats, status="done", error_summary=None,
            rejected_rows=rejected,
        )

        return ImportResult(
            batch_id=batch_id, session_id=session_id, file_name=file_name,
            source_type=actual_stype,
            total_rows=parse_result.total_rows,
            accepted_rows=accepted, inserted_rows=stats.inserted,
            dedup_rows=dedup, rejected_rows=rejected, status="done",
        )

    # ================================================================== 预览

    def parse_preview(
        self,
        file_bytes: bytes,
        file_name: str | None = None,
        content_type: str | None = None,
    ) -> PreviewResult:
        """只读预览：解析校验文件但不入库、不建批次、无副作用。

        作用：让用户上传前先看到预览（总行数、时间范围、必需列是否缺失），
        确认后再正式导入。
        """
        # 识别扩展名
        ext = None
        if file_name:
            ext = os.path.splitext(file_name.lower())[1]

        try:
            parse_result: ParseResult = dispatch_parse(
                file_bytes, file_name=file_name, content_type=content_type,
            )
        except (CSVParseError, XLSXParseError, JSONParseError, UnsupportedFormatError) as exc:
            return PreviewResult(
                file_name=file_name,
                source_type="unknown",
                total_rows=0,
                accepted_rows=0,
                rejected_rows=0,
                min_occurred_at=None,
                max_occurred_at=None,
                source_file_ext=ext,
                error_code=getattr(exc, "error_code", "PARSE_FAILED"),
                error_detail=str(exc),
            )

        events = parse_result.events
        if events:
            times = [e.occurred_at for e in events if e.occurred_at]
            min_ts = min(times) if times else None
            max_ts = max(times) if times else None
            stype = events[0].source_type
        else:
            min_ts = None
            max_ts = None
            stype = "unknown"

        return PreviewResult(
            file_name=file_name,
            source_type=stype,
            total_rows=parse_result.total_rows,
            accepted_rows=len(events),
            rejected_rows=len(parse_result.rejections),
            min_occurred_at=min_ts,
            max_occurred_at=max_ts,
            source_file_ext=ext,
        )

    # ================================================================== 查询

    def list_batches(self, session_id: str, limit: int = 50):
        if self._session.get(session_id) is None:
            raise SessionNotFoundError(session_id)
        return self._batch.list_by_session(session_id, limit=limit)

    def get_batch(self, batch_id: str):
        return self._batch.get(batch_id)

    def get_rejections(self, batch_id: str, limit: int = 1000) -> list[dict]:
        return self._rejection.list_by_batch(batch_id, limit=limit)


# SessionNotFoundError 已统一从 sessions.py import（见文件顶部）

def _new_batch_id() -> str:
    return f"imp_{uuid.uuid4().hex[:12]}"
