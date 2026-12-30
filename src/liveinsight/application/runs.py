"""运行记录应用服务（DEV-17）。

职责：运行列表筛选、详情聚合、脱敏诊断信息、重试入口。
不直接读写 SQLite，通过仓储接口；不调模型（重试委托给分析/问答服务）。
"""
from __future__ import annotations

from dataclasses import asdict, is_dataclass
from typing import Any

from ..domain.models import Run

# 脱敏白名单（DEV-17 严格控制）
# 原则：只含运行元数据，不含任何评论文本 / 昵称 / selection_key / 密钥
ALLOWED_RUN_FIELDS: set[str] = {
    "run_id", "session_id", "run_type", "status",
    "from_at", "to_at", "total_in_range", "analyzed_count",
    "truncated", "sampling_policy", "chunk_count",
    "prompt_id", "prompt_version", "prompt_sha256", "prompt_assembled_sha256",
    "merge_prompt_id", "merge_prompt_version", "merge_prompt_sha256", "merge_prompt_assembled_sha256",
    "model_id", "model_params",
    "started_at", "finished_at", "duration_ms",
    "error_kind", "error_stage", "error_detail_masked",
    "request_id", "snapshot_id",
}

ALLOWED_CHUNK_FIELDS: set[str] = {
    "chunk_no", "status", "error_kind", "attempts",
    "from_at", "to_at", "comment_count", "token_estimate",
}

ALLOWED_SNAP_FIELDS: set[str] = {
    "snapshot_id", "total_in_range", "analyzed_count",
    "truncated", "sampling_policy", "payload_sha256",
    "from_at", "to_at",
}

ALLOWED_REPORT_FIELDS: set[str] = {
    "report_id", "format", "file_sha256", "created_at",
}


class RunRecordService:
    """运行记录查询 + 诊断 + 重试。

    构造参数全部是仓储/应用服务实例（依赖注入，不直接 import DB 引擎）。
    retry_analysis 只做"新 run_id"语义，实际分析委托给 AnalysisAppService / QAAppService。
    """

    def __init__(
        self,
        run_repo: Any,
        chunk_repo: Any,
        snap_repo: Any,
        report_repo: Any,
        analysis_app: Any | None = None,
        qa_app: Any | None = None,
    ) -> None:
        self._run_repo = run_repo
        self._chunk_repo = chunk_repo
        self._snap_repo = snap_repo
        self._report_repo = report_repo
        self._analysis_app = analysis_app
        self._qa_app = qa_app

    # ================================================================
    # 列表
    # ================================================================

    def list_runs(
        self,
        session_id: str | None = None,
        run_type: str | None = None,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict:
        """运行列表（时间倒序，可选筛选）。

        返回 dict: {items: [RunView], total: int, limit, offset, run_type, status, session_id}
        """
        if session_id:
            items = self._run_repo.list_by_session_with_filter(
                session_id, run_type=run_type, status=status,
                limit=limit, offset=offset,
            )
            total = self._run_repo.count_by_session(session_id)
        else:
            items = self._run_repo.list_all(
                run_type=run_type, status=status,
                limit=limit, offset=offset,
            )
            total = self._run_repo.count_all(run_type=run_type, status=status)

        return {
            "items": [self._run_to_view(r) for r in items],
            "total": total,
            "limit": limit,
            "offset": offset,
            "run_type": run_type,
            "status": status,
            "session_id": session_id,
        }

    # ================================================================
    # 详情（聚合 5 表）
    # ================================================================

    def get_run_detail(self, run_id: str) -> dict | None:
        run = self._run_repo.get(run_id)
        if not run:
            return None

        # 块级明细（chunk_no 排序）
        chunks = self._chunk_repo.list_by_run(run_id)

        # 快照元数据（不读 coverage_json 全文——那是覆盖声明内容）
        snap = None
        if run.snapshot_id:
            snap_obj = self._snap_repo.get(run.snapshot_id)
            if snap_obj:
                snap = {
                    "snapshot_id": snap_obj.snapshot_id,
                    "total_in_range": snap_obj.total_in_range,
                    "analyzed_count": snap_obj.analyzed_count,
                    "truncated": snap_obj.truncated,
                    "sampling_policy": snap_obj.sampling_policy,
                    "payload_sha256": snap_obj.payload_sha256,
                    "from_at": snap_obj.from_at,
                    "to_at": snap_obj.to_at,
                }

        # 关联报告
        reports = self._report_repo.list_by_run(run_id)

        return {
            "run": self._run_to_view(run),
            "chunks": chunks,
            "snapshot": snap,
            "reports": [
                {
                    "report_id": r["report_id"],
                    "format": r["format"],
                    "created_at": r["created_at"],
                }
                for r in reports
            ],
        }

    # ================================================================
    # 脱敏诊断信息（可复制到 issue 的 JSON）
    # ================================================================

    def build_diagnostic_info(self, run_id: str) -> dict:
        """严格白名单脱敏。

        输出只含：
          - run 元数据（prompt_id/version/sha256, model_id, status, error_kind/stage, chunks 数...）
          - snapshot 元数据（total_in_range, payload_sha256...）
          - chunks 块级摘要（chunk_no + status + error_kind，不含 comment_count 以外的正文）
          - reports 入口（report_id + format + file_sha256）

        绝不包含：任何 content 文本、author_name、selection_key、密钥、路径。
        """
        run = self._run_repo.get(run_id)
        if not run:
            raise ValueError(f"run not found: {run_id}")

        run_dict = self._run_to_dict(run)
        safe_run = {k: run_dict[k] for k in ALLOWED_RUN_FIELDS if k in run_dict}

        chunks_raw = self._chunk_repo.list_by_run(run_id)
        safe_chunks = [
            {k: c[k] for k in ALLOWED_CHUNK_FIELDS if k in c}
            for c in chunks_raw
        ]

        snap = None
        if run.snapshot_id:
            snap_obj = self._snap_repo.get(run.snapshot_id)
            if snap_obj:
                snap_dict = asdict(snap_obj)
                snap = {k: snap_dict[k] for k in ALLOWED_SNAP_FIELDS if k in snap_dict}

        reports_raw = self._report_repo.list_by_run(run_id)
        safe_reports = [
            {k: r[k] for k in ALLOWED_REPORT_FIELDS if k in r}
            for r in reports_raw
        ]

        return {
            "_meta": {
                "generated_at": _now(),
                "run_id": run_id,
            },
            "run": safe_run,
            "chunks": safe_chunks,
            "snapshot": snap,
            "reports": safe_reports,
        }

    # ================================================================
    # 重试 = 新 run_id（旧记录保留）
    # ================================================================

    def retry_analysis(self, run_id: str) -> dict:
        """基于原 run 配置创建新 run_id 并执行分析。

        返回 {"new_run_id": str, "old_run_id": str}。
        """
        run = self._run_repo.get(run_id)
        if not run:
            raise ValueError(f"run not found: {run_id}")

        # 生成新幂等键（确保 retry 不撞原 run）
        new_request_id = f"retry:{run_id}:{_now_ns()}"

        if run.run_type in ("theme", "theme_analysis"):
            if not self._analysis_app:
                raise RuntimeError("AnalysisAppService not wired")
            new_run_id = self._analysis_app.submit_theme_analysis(
                session_id=run.session_id,
                from_at=run.from_at,
                to_at=run.to_at,
                request_id=new_request_id,
            )
        elif run.run_type == "qa":
            # QA retry 需原 question 字段（当前 Run 表未存储），MVP 显式拒绝
            raise NotImplementedError("QA retry requires original question storage (DEV-18+)")
        else:
            raise ValueError(f"unknown run_type: {run.run_type}")

        return {"new_run_id": new_run_id, "old_run_id": run_id}

    # ================================================================
    # 内部辅助
    # ================================================================

    @staticmethod
    def _run_to_dict(run: Run) -> dict:
        return asdict(run) if is_dataclass(run) else dict(run)

    @staticmethod
    def _run_to_view(run: Run) -> dict:
        """精简 RunView（列表用，不含 error_detail_masked 这类大字段）。"""
        return {
            "run_id": run.run_id,
            "session_id": run.session_id,
            "run_type": run.run_type,
            "status": run.status,
            "started_at": run.started_at,
            "finished_at": run.finished_at,
            "duration_ms": run.duration_ms,
            "chunk_count": run.chunk_count,
            "analyzed_count": run.analyzed_count,
            "total_in_range": run.total_in_range,
            "prompt_id": run.prompt_id,
            "prompt_version": run.prompt_version,
            "model_id": run.model_id,
            "error_kind": run.error_kind,
            "error_stage": run.error_stage,
            "snapshot_id": run.snapshot_id,
            "request_id": run.request_id,
            "truncated": run.truncated,
            "sampling_policy": run.sampling_policy,
        }


def _now() -> float:
    import time
    return time.time()


def _now_ns() -> str:
    import time
    return str(time.time_ns())
