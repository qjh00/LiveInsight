"""DEV-32 T11：多场对比报告导出编排服务。

职责：消费 CompareAppService.get_compare 的聚合结果（**不复制仓储解析逻辑**）
→ 渲染 HTML / Markdown → 原子写临时文件 → rename → 计算 sha256
→ 更新 compare_runs.report_{html,md}_path / report_sha256。

**不调模型**——只消费 DB 持久化结果。幂等：同 run + format 已有文件且未 force 时直接返回。
"""
from __future__ import annotations

import hashlib
import time
from datetime import datetime
from pathlib import Path
from typing import Literal

from liveinsight.application.compare import CompareAppService

# DEV-46 R-46-04：报告版本标记；旧文件无此标记时自动重生成（补充证据评论原文）
REPORT_VERSION_MARKER = "报告版本：v2"


class CompareReportAppService:
    def __init__(
        self,
        compare_repo,
        compare_app: CompareAppService,
        data_dir: Path,
        snapshot_repo=None,
    ) -> None:
        self._compare_repo = compare_repo
        self._compare_app = compare_app
        self._data_dir = Path(data_dir)
        self._reports_dir = self._data_dir / "reports"
        self._reports_dir.mkdir(parents=True, exist_ok=True)
        self._snapshot_repo = snapshot_repo

    def export_compare_report(
        self,
        compare_run_id: str,
        format: Literal["html", "markdown"],
        *,
        force: bool = False,
    ) -> dict:
        """导出指定 compare_run 的报告。

        抛 ValueError：run 不存在 / run 非 succeeded。
        """
        # 1. run 存在
        crun = self._compare_repo.get_run(compare_run_id)
        if crun is None:
            raise ValueError(f"对比任务不存在：{compare_run_id}")

        # 2. 状态必须 succeeded
        if crun.get("status") != "succeeded":
            raise ValueError(
                f"对比任务状态 {crun.get('status')} 不是 succeeded，不能导出报告"
            )

        # 3. 幂等（不加 force 时返回已有路径；旧版无 v2 标记文件视为需要重生成）
        path_key = "report_html_path" if format == "html" else "report_md_path"
        if not force:
            existing_path = crun.get(path_key)
            if existing_path and Path(existing_path).exists():
                try:
                    existing_text = Path(existing_path).read_text(encoding="utf-8")
                except OSError:
                    existing_text = ""
                if REPORT_VERSION_MARKER in existing_text:
                    return {
                        "compare_run_id": compare_run_id,
                        "format": format,
                        "file_path": existing_path,
                        "file_sha256": crun.get("report_sha256"),
                        "forced": False,
                    }

        # 4. 拉聚合数据（**唯一数据源**，不在报告层复制仓储逻辑）
        data = self._compare_app.get_compare(compare_run_id)
        self._enrich_citations_with_evidence(data)

        # 5. 渲染
        if format == "html":
            from liveinsight.adapters.report_compare_html import render_compare_html
            content = render_compare_html(data)
            ext = ".html"
        elif format == "markdown":
            from liveinsight.adapters.report_compare_markdown import render_compare_markdown
            content = render_compare_markdown(data)
            ext = ".md"
        else:
            raise ValueError(f"不支持的格式：{format}")

        # 6. 原子写（tmp → rename，镜像 reports.py）
        ts = int(time.time())
        file_name = f"compare_{compare_run_id[-12:]}_{format}_{ts}{ext}"
        file_path = self._reports_dir / file_name
        tmp_path = file_path.with_suffix(ext + ".tmp")
        try:
            tmp_path.write_text(content, encoding="utf-8")
            tmp_path.rename(file_path)
        except OSError as e:
            raise RuntimeError(f"对比报告文件写入失败：{e}") from e
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

        # 7. sha256
        file_sha = hashlib.sha256(content.encode("utf-8")).hexdigest()

        # 8. 更新 compare_runs 列（幂等覆盖）
        patch = {path_key: str(file_path), "report_sha256": file_sha}
        self._compare_repo.update_run_status(compare_run_id, None, patch=patch)

        return {
            "compare_run_id": compare_run_id,
            "format": format,
            "file_path": str(file_path),
            "file_sha256": file_sha,
            "forced": force,
        }

    def _enrich_citations_with_evidence(self, data: dict) -> None:
        """R-46-04：按来源场次快照给每条有效引用附带评论原文；缺失不编造。"""
        if self._snapshot_repo is None:
            return
        snap_by_session: dict[str, str] = {}
        for inp in data.get("inputs") or []:
            sid = inp.get("session_id")
            snap = inp.get("snapshot_id")
            if sid and snap:
                snap_by_session[sid] = snap

        keys_by_snapshot: dict[str, list[str]] = {}
        for conc in data.get("conclusions") or []:
            for cit in conc.get("citations") or []:
                if cit.get("status") != "valid":
                    continue
                snap = snap_by_session.get(cit.get("source_session_id") or "")
                key = cit.get("selection_key")
                if snap and key:
                    keys = keys_by_snapshot.setdefault(snap, [])
                    if key not in keys:
                        keys.append(key)
        if not keys_by_snapshot:
            return

        try:
            resolved = self._snapshot_repo.resolve_many(keys_by_snapshot)
        except Exception:  # noqa: BLE001 - 证据解析失败不阻断导出，保持原引用编号
            return

        for conc in data.get("conclusions") or []:
            for cit in conc.get("citations") or []:
                if cit.get("status") != "valid":
                    continue
                snap = snap_by_session.get(cit.get("source_session_id") or "")
                sc = resolved.get((snap, cit.get("selection_key"))) if snap else None
                if sc is None:
                    continue
                cit["evidence_author"] = getattr(sc, "author_name_masked", None) or "匿名用户"
                cit["evidence_content"] = getattr(sc, "content", "") or ""
                occurred = getattr(sc, "occurred_at", None)
                if occurred:
                    try:
                        cit["evidence_time"] = datetime.fromtimestamp(
                            float(occurred)
                        ).strftime("%Y-%m-%d %H:%M")
                    except (TypeError, ValueError, OSError):
                        cit["evidence_time"] = ""
                else:
                    cit["evidence_time"] = ""
