"""DEV-16 报告应用编排服务。

职责：把 report_data.build_report_data + report_html/render_markdown + SqlReportRepository
串成完整的导出链路。**不调模型**——只消费 DB 持久化结果。
"""
from __future__ import annotations

import hashlib
import os
import time
import uuid
from pathlib import Path
from typing import Literal


class ReportAppService:
    def __init__(
        self,
        run_repo,
        snapshot_repo,
        conclusion_repo,
        citation_repo,
        run_chunk_repo,
        report_repo,
        data_dir: Path,
        templates_dir: Path,
    ) -> None:
        self._run_repo = run_repo
        self._snap_repo = snapshot_repo
        self._conc_repo = conclusion_repo
        self._cit_repo = citation_repo
        self._chunk_repo = run_chunk_repo
        self._report_repo = report_repo
        self._data_dir = Path(data_dir)
        self._templates_dir = Path(templates_dir)
        # 报告文件落到 data/reports/ 子目录（data_dir 本身就是 data/ 路径）
        self._reports_dir = self._data_dir / "reports"
        self._reports_dir.mkdir(parents=True, exist_ok=True)

    # ----------------------------------------------------------
    # 导出
    # ----------------------------------------------------------

    # format → 文件扩展名
    _FORMAT_EXT: dict[str, str] = {
        "html": ".html",
        "markdown": ".md",
        "pdf": ".pdf",
        "pptx": ".pptx",
    }
    # 文本格式 vs 二进制格式
    _TEXT_FORMATS: set[str] = {"html", "markdown"}
    _BINARY_FORMATS: set[str] = {"pdf", "pptx"}

    def export_report(
        self,
        run_id: str,
        format: Literal["html", "markdown", "pdf", "pptx"],
        *,
        force: bool = False,
    ) -> dict:
        """导出指定 run 的报告。

        幂等：同一 run + format 已有报告 → 直接返回已有记录（force=True 时覆盖）。

        返回：dict 包含 report_id / file_path / file_sha256 等。
        抛：ValueError — run 不存在 / run 状态非 SUCCEEDED / run 无 snapshot。
        """
        from liveinsight.domain.run_state import RunStatus

        # 1. run 存在性
        run = self._run_repo.get(run_id)
        if run is None:
            raise ValueError(f"run 不存在：{run_id}")

        # 2. 状态必须是 SUCCEEDED
        status = getattr(run, "status", None) or run.get("status")
        if status != RunStatus.SUCCEEDED.value:
            raise ValueError(
                f"run 状态 {status} 不是 succeeded，不能导出报告"
            )

        # 3. 幂等检查（不加 force 时返回已有）
        if not force:
            existing = self._report_repo.find_by_run_and_format(run_id, format)
            if existing:
                return existing

        # 4. 拉取 snapshot
        snap_id = getattr(run, "snapshot_id", None) or run.get("snapshot_id")
        if not snap_id:
            raise ValueError(f"run {run_id} 没有 snapshot，无法导出报告")
        snapshot = self._snap_repo.get(snap_id)
        if snapshot is None:
            raise ValueError(f"snapshot {snap_id} 不存在")

        # 5. 拉取 conclusions + citations
        conclusions = self._conc_repo.list_by_run(run_id)
        citations_by_conc: dict[str, list[dict]] = {}
        for c in conclusions:
            cid = c.get("conclusion_id") if isinstance(c, dict) else getattr(c, "conclusion_id")
            citations_by_conc[cid] = self._cit_repo.list_by_conclusion(cid)

        # 6. 拉取 snapshot_comments（citation 对应的原文）
        comments_by_key: dict[str, dict] = {}
        all_keys = set()
        for cits in citations_by_conc.values():
            for cit in cits:
                k = cit.get("selection_key") if isinstance(cit, dict) else getattr(cit, "selection_key")
                if k:
                    all_keys.add(k)
        if all_keys and hasattr(self._snap_repo, "resolve"):
            resolved = self._snap_repo.resolve(snap_id, list(all_keys))
            # resolve 返回 dict[str, SnapshotComment] 或 dict[str, dict]
            for comment_obj in resolved.values():
                key = None
                if isinstance(comment_obj, dict):
                    key = comment_obj.get("selection_key")
                else:
                    key = getattr(comment_obj, "selection_key", None)
                if key:
                    comments_by_key[key] = comment_obj

        # 7. run_chunks
        try:
            run_chunks = self._chunk_repo.list_by_run(run_id)
        except Exception:
            run_chunks = []

        # 8. 覆盖声明 JSON
        coverage_json_str = None
        if isinstance(snapshot, dict):
            coverage_json_str = snapshot.get("coverage_json")
        elif hasattr(snapshot, "coverage_json"):
            coverage_json_str = snapshot.coverage_json

        # 9. 关键词（可选：从快照评论做 Top N 统计，不调模型）
        keywords_result = None
        if comments_by_key:
            try:
                from liveinsight.domain.keyword_stats import extract_keywords
                # SnapshotComment dict 需确保有 content 字段
                raw_comments = []
                for sc in comments_by_key.values():
                    if isinstance(sc, dict) and sc.get("content"):
                        raw_comments.append({"content": sc["content"], "occurred_at": sc.get("occurred_at", 0)})
                    elif hasattr(sc, "content") and sc.content:
                        raw_comments.append({"content": sc.content, "occurred_at": getattr(sc, "occurred_at", 0)})
                if raw_comments:
                    keywords_result = extract_keywords(raw_comments, top_n=20)
            except Exception:
                keywords_result = None  # 关键词统计失败不阻断报告生成

        # 10. 组装 ReportData
        from liveinsight.domain.report_data import build_report_data
        data = build_report_data(
            run=run,
            snapshot=snapshot,
            conclusions=conclusions,
            citations_by_conclusion=citations_by_conc,
            coverage_json_str=coverage_json_str,
            run_chunks=run_chunks,
            snapshot_comments_by_key=comments_by_key,
            keywords=keywords_result,
        )

        # 10. 渲染（支持文本格式和二进制格式）
        if format == "html":
            from liveinsight.adapters.report_html import render_html
            content = render_html(data, self._templates_dir)
        elif format == "markdown":
            from liveinsight.adapters.report_markdown import render_markdown
            content = render_markdown(data)
        elif format == "pdf":
            from liveinsight.adapters.report_pdf import render_pdf
            content = render_pdf(data)  # bytes
        elif format == "pptx":
            from liveinsight.adapters.report_pptx import render_pptx
            content = render_pptx(data)  # bytes
        else:
            raise ValueError(f"不支持的格式：{format}")

        # 11. 写文件（原子操作：写临时文件 → rename；文本 vs 二进制分流）
        ts = int(time.time())
        ext = self._FORMAT_EXT.get(format, f".{format}")
        file_name = f"run_{run_id[-12:]}_{format}_{ts}{ext}"
        file_path = self._reports_dir / file_name
        tmp_path = file_path.with_suffix(ext + ".tmp")
        try:
            if format in self._TEXT_FORMATS:
                tmp_path.write_text(content, encoding="utf-8")  # type: ignore[arg-type]
            elif format in self._BINARY_FORMATS:
                tmp_path.write_bytes(content)  # type: ignore[arg-type]
            else:
                # 兜底：假设文本
                tmp_path.write_text(str(content), encoding="utf-8")
            tmp_path.rename(file_path)
        except OSError as e:
            raise RuntimeError(f"报告文件写入失败：{e}") from e
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

        # 12. 计算 sha256（文本 → encode；二进制 → 直接哈希）
        if format in self._BINARY_FORMATS:
            file_sha = hashlib.sha256(content).hexdigest()  # type: ignore[arg-type]
        else:
            file_sha = hashlib.sha256(content.encode("utf-8")).hexdigest()  # type: ignore[union-attr]

        # 13. DB 记录
        report_id = f"rep_{uuid.uuid4().hex[:12]}"
        record = {
            "report_id": report_id,
            "run_id": run_id,
            "snapshot_id": snap_id,
            "format": format,
            "file_path": str(file_path),
            "file_sha256": file_sha,
            "data_source_type": "db_only",  # 报告不调模型
            "contains_masked_pii": False,   # MVP：评论昵称已掩码；以后检测 prompt 里是否放了敏感名
            "created_at": time.time(),
        }
        # force=True 时先清旧报告
        if force:
            self._report_repo.delete_by_run(run_id)
        self._report_repo.create(record)

        return record

    # ----------------------------------------------------------
    # 查询 / 删除
    # ----------------------------------------------------------

    def list_reports(self, run_id: str) -> list[dict]:
        return self._report_repo.list_by_run(run_id)

    def delete_report(self, report_id: str) -> bool:
        report = self._report_repo.get(report_id)
        if report is None:
            return False
        # 删文件
        fp = report.get("file_path", "")
        if fp:
            try:
                os.remove(fp)
            except OSError:
                pass
        # 删 DB
        return self._report_repo.delete(report_id) > 0

    def get_report(self, report_id: str) -> dict | None:
        return self._report_repo.get(report_id)
