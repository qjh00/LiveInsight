"""任务服务（TaskService）：渠道无关的"提交任务 / 查询任务"门面（DEV-29 REQ-29-01）。

规格：specs/dev-29-im-service-round.md §二/§三。职责边界：

  1. 任务号复用 run_id，不建第二套任务库（结果单一事实源在 runs/conclusions）；
  2. 幂等双轨：渠道事件 (platform, event_id) 持久化去重 + 确定性 request_id
     （chan:{platform}:{event_id}）业务层幂等，并发撞唯一约束时回读既有记录；
  3. channel_tasks 记录回复位置与回复状态——分析完成但回发失败时结果保留，
     重发不重复分析（mark_reply / 查询可见）；
  4. 执行按 run_type 分发到 AnalysisAppService / QAAppService（safe_execute 兜底）；
  5. 查询只读持久化结果（conclusions/citations），不调模型、不二次生成。

业务能力（分析/问答）不感知渠道；平台差异留在渠道适配器（S3+）。
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy.exc import IntegrityError

import logging

from liveinsight.application.analysis import safe_execute
from liveinsight.application.compare import safe_execute_compare
from liveinsight.application.sessions import SessionNotFoundError, resolve_session_ref
from liveinsight.domain.compare import compare_idempotency_key

LOG = logging.getLogger("liveinsight.task")  # 任务流水专用（S5 REQ-29-05），脱敏机制自动生效


@dataclass(frozen=True)
class ChannelRef:
    """渠道消息引用（由渠道适配器从平台事件提取，不信任消息正文自称身份）。"""

    platform: str
    event_id: str
    chat_id: str
    user_id: str
    org_id: str | None = None


@dataclass(frozen=True)
class TaskAck:
    """提交回执：任务号 + 提交时刻状态 + 是否重复事件/幂等命中。

    DEV-31 T6：qa 任务附带线程归属信息（turn_no / thread_continued），
    供 IM 回执文案标注"已关联前文（第 N 轮）/ 本轮为独立问答"；theme 任务为 None。
    """

    task_id: str
    run_type: str
    status: str
    deduplicated: bool
    turn_no: int | None = None
    thread_continued: bool | None = None


class TaskService:
    """提交 / 查询 / 执行分发 / 回复状态账本。

    依赖注入（全部为既有仓储与应用服务，方便测试替换）：
      run_repo           RunRepository
      conclusion_repo    ConclusionRepository
      citation_repo      CitationRepository
      channel_task_repo  ChannelTaskRepository
      analysis_app       AnalysisAppService
      qa_app             QAAppService
      session_repo       SessionRepository（REQ-30-01 场次引用统一解析：别名/编号等价；
                         传 None 时不解析，透传 session_id——兼容不关心别名的调用方）
    """

    def __init__(
        self,
        run_repo,
        conclusion_repo,
        citation_repo,
        channel_task_repo,
        analysis_app,
        qa_app,
        session_repo=None,
        # DEV-32 T10：多场对比（可选；默认 None 表示不支持 compare 任务）
        compare_repo=None,
        compare_app=None,
        # DEV-46 R-46-05：飞书/IM 结果附带证据评论原文（可选；None 时不附加）
        snapshot_repo=None,
    ) -> None:
        self._run_repo = run_repo
        self._conc_repo = conclusion_repo
        self._cit_repo = citation_repo
        self._channel_repo = channel_task_repo
        self._analysis_app = analysis_app
        self._qa_app = qa_app
        self._session_repo = session_repo
        self._compare_repo = compare_repo
        self._compare_app = compare_app
        self._snapshot_repo = snapshot_repo

    # ----------------------------------------------------------
    # 提交
    # ----------------------------------------------------------

    def submit_theme_task(
        self,
        session_id: str,
        from_at: float | None,
        to_at: float | None,
        request_id: str | None = None,
        channel: ChannelRef | None = None,
    ) -> TaskAck:
        session_id = self._resolve_session_id(session_id)
        ch = self._check_channel(channel)
        existing = self._find_existing(ch, request_id)
        if existing is not None:
            self._ensure_channel_task(ch, existing.run_id)
            self._log_event("task_submitted", existing.run_id, existing.run_type, existing.status, deduplicated=True)
            return self._ack(existing, True)

        run_id = self._analysis_app.submit_theme_analysis(
            session_id=session_id,
            from_at=from_at,
            to_at=to_at,
            request_id=self._effective_request_id(ch, request_id),
        )
        self._ensure_channel_task(ch, run_id)
        run = self._run_repo.get(run_id)
        self._log_event("task_submitted", run_id, run.run_type, run.status)
        return self._ack(run, False)

    def submit_qa_task(
        self,
        session_id: str,
        from_at: float | None,
        to_at: float | None,
        question: str,
        request_id: str | None = None,
        channel: ChannelRef | None = None,
    ) -> TaskAck:
        session_id = self._resolve_session_id(session_id)
        ch = self._check_channel(channel)
        existing = self._find_existing(ch, request_id)
        if existing is not None:
            self._ensure_channel_task(ch, existing.run_id)
            self._log_event("task_submitted", existing.run_id, existing.run_type, existing.status, deduplicated=True)
            return self._ack(existing, True)

        run_id = self._qa_app.submit_qa(
            session_id=session_id,
            from_at=from_at,
            to_at=to_at,
            question=question,
            request_id=self._effective_request_id(ch, request_id),
        )
        self._ensure_channel_task(ch, run_id)
        run = self._run_repo.get(run_id)
        self._log_event("task_submitted", run_id, run.run_type, run.status)
        return self._ack(run, False)

    @staticmethod
    def _ack(run, deduplicated: bool) -> TaskAck:
        """构造提交回执；qa 任务附带线程归属信息（DEV-31 T6，回执文案标注用）。

        thread_continued 口径与 decide_thread().continued 等价：turn_no ≥ 2 必为
        延续既有线程，turn_no 为 1/缺失（遗留 run）即独立单轮。
        """
        if run.run_type == "qa":
            return TaskAck(
                run.run_id, run.run_type, run.status, deduplicated,
                turn_no=run.turn_no,
                thread_continued=bool((run.turn_no or 1) >= 2),
            )
        return TaskAck(run.run_id, run.run_type, run.status, deduplicated)

    def submit_compare_task(
        self,
        session_ids: list[str],
        compare_question: str = "",
        request_id: str | None = None,
        channel: ChannelRef | None = None,
    ) -> TaskAck:
        """DEV-32 T10：提交同房间多场对比任务。

        幂等：先查 compare_repo.find_by_request_id，命中且非终态复用；
        否则调 CompareAppService.submit_compare（内部已有数量/同房/前置条件 fail-closed 校验）。
        任务流水 run_type="compare"，任务号=compare_run_id（独立表 compare_runs，不污染 runs 表）。
        """
        if self._compare_app is None or self._compare_repo is None:
            raise ValueError("TaskService 未配置 compare_app / compare_repo，无法提交多场对比")
        if len(session_ids) < 2 or len(session_ids) > 5:
            raise ValueError(f"场次数量必须在 2-5 场之间，当前 {len(session_ids)}")
        if compare_question and len(compare_question) > 200:
            raise ValueError(f"聚焦问题过长（{len(compare_question)} 字，上限 200）")

        ch = self._check_channel(channel)
        req_id = request_id or self._effective_request_id(ch, None)

        # 幂等：三层查找（命中任意一层且非终态就复用）
        existing = None
        # 1) 显式 request_id
        if req_id:
            existing = self._compare_repo.find_by_request_id(req_id)
        # 2) 渠道事件幂等（chan:{platform}:{event_id}）
        if existing is None and ch is not None and req_id is None:
            existing = self._compare_repo.find_by_request_id(
                f"chan:{ch.platform}:{ch.event_id}"
            )
        # 3) compare 语义幂等键（场次集合+问题排序后哈希，跨渠道也能命中）
        if existing is None and self._session_repo is not None:
            try:
                resolved_ids = sorted(
                    s.session_id
                    for s in (resolve_session_ref(self._session_repo, t) for t in session_ids)
                    if s is not None
                )
                if len(resolved_ids) == len(session_ids):  # 全部 resolve 成功
                    semantic_key = compare_idempotency_key(resolved_ids, compare_question)
                    existing = self._compare_repo.find_by_request_id(semantic_key)
            except Exception:
                pass  # resolve 失败 → 跳过语义幂等（提交阶段 CompareAppService 自己会校验）
        # 4) 渠道 dedup（比幂等键更宽：同 chat_id/user_id 短窗口内重复提交）
        if existing is None and ch is not None:
            ct = self._channel_repo.get_by_event(ch.platform, ch.event_id)
            if ct is not None:
                existing = self._compare_repo.get_run(ct["run_id"])

        if existing is not None and existing["status"] not in ("failed",):
            self._ensure_channel_task(ch, existing["compare_run_id"])
            self._log_event(
                "task_submitted", existing["compare_run_id"], "compare",
                existing["status"], deduplicated=True,
            )
            return TaskAck(existing["compare_run_id"], "compare", existing["status"], True)

        # 新建：调 CompareAppService.submit_compare（让它内部用语义幂等键，渠道键只在本层幂等查找用，不传到 compare_app）
        compare_run_id = self._compare_app.submit_compare(
            session_ids,
            compare_question=compare_question or "",
            request_id=request_id if request_id else None,  # 只有显式传的才透传；渠道生成的键不下沉
        )
        self._ensure_channel_task(ch, compare_run_id)
        crun = self._compare_repo.get_run(compare_run_id)
        self._log_event(
            "task_submitted", compare_run_id, "compare",
            crun["status"] if crun else "-",
        )
        return TaskAck(compare_run_id, "compare", crun["status"] if crun else "queued", False)

    def execute_task(self, task_id: str, question: str | None = None) -> None:
        run = self._run_repo.get(task_id)
        # DEV-32 T10：先查 runs 表；没有则查 compare_runs（独立表，compare_run_id 不等于 run_id）
        compare_run = None
        if run is None and self._compare_repo is not None:
            compare_run = self._compare_repo.get_run(task_id)

        if run is None and compare_run is None:
            raise ValueError(f"task 不存在：{task_id}")

        # ===== compare 分支（任务号在 compare_runs 表） =====
        if compare_run is not None:
            self._execute_compare(task_id, compare_run)
            return

        # ===== theme_analysis / qa 分支（原逻辑不变） =====
        if run.run_type not in ("theme_analysis", "qa"):
            raise ValueError(f"不支持的 run_type：{run.run_type}")
        if run.run_type == "qa" and question is None:
            raise ValueError("QA 任务执行需要 question")
        if run.status in ("succeeded", "empty", "failed", "cancelled", "interrupted"):
            # 幂等跳过：终态任务不再执行也不再记流水（不重复"开始分析"），
            # 保持"每任务恰好四条"的查账口径（业务层 execute_run 另有终态保护）
            return

        self._log_event("task_started", task_id, run.run_type, run.status)
        if run.run_type == "theme_analysis":
            safe_execute(self._analysis_app, task_id)
        else:
            safe_execute(self._qa_app, task_id, question=question)

        # S5 任务流水（REQ-29-05）：分析完成 + 第四条（回复环节）着落
        finished = self._run_repo.get(task_id)
        self._log_event(
            "task_finished", task_id,
            finished.run_type if finished else run.run_type,
            finished.status if finished else "-",
            duration_ms=finished.duration_ms if finished else None,
            error_kind=finished.error_kind if finished else None,
        )
        if self._channel_repo.get_by_run(task_id) is None:
            # HTTP 直提无渠道回复位置：第四条记 task_reply_skipped（每任务恒四条）
            self._log_event("task_reply_skipped", task_id, run.run_type, finished.status if finished else "-")

    def _execute_compare(self, task_id: str, compare_run: dict) -> None:
        """DEV-32 T10：compare 任务后台执行（与 safe_execute 同口径：异常兜底落 failed）。"""
        if compare_run.get("status") in ("succeeded", "empty", "failed", "cancelled", "interrupted"):
            return  # 终态幂等跳过
        self._log_event("task_started", task_id, "compare", compare_run.get("status"))
        safe_execute_compare(self._compare_app, task_id)
        finished = self._compare_repo.get_run(task_id)
        self._log_event(
            "task_finished", task_id, "compare",
            finished.get("status") if finished else "-",
            duration_ms=finished.get("duration_ms") if finished else None,
            error_kind=finished.get("error_kind") if finished else None,
        )
        if self._channel_repo.get_by_run(task_id) is None:
            self._log_event("task_reply_skipped", task_id, "compare",
                            finished.get("status") if finished else "-")

    # ----------------------------------------------------------
    # 查询（只读持久化结果）
    # ----------------------------------------------------------

    def get_task(
        self,
        task_id: str,
        include_citation_evidence: bool = False,
    ) -> dict | None:
        """查询任务视图。

        DEV-46 R-46-05：仅当 include_citation_evidence=True（IM/飞书回复层）才附带
        引用的评论原文；默认 False 保持旧 task JSON 契约（不含评论正文）。
        """
        run = self._run_repo.get(task_id)
        # DEV-32 T10：先查 runs 表；没有则查 compare_runs（独立表）
        compare_run = None
        if run is None and self._compare_repo is not None:
            compare_run = self._compare_repo.get_run(task_id)

        if run is None and compare_run is None:
            return None

        # ===== compare 分支 =====
        if compare_run is not None:
            return self._get_compare_task(
                task_id, compare_run,
                include_citation_evidence=include_citation_evidence,
            )

        # ===== theme_analysis / qa 分支（原逻辑不变） =====

        items = []
        conclusions = sorted(
            self._conc_repo.list_by_run(task_id),
            key=lambda x: (x.get("ordinal") or 0),
        )
        snap_by_conc: dict[str, str | None] = {}
        resolved: dict = {}
        if include_citation_evidence:
            keys_by_snapshot: dict[str, list[str]] = {}
            for c in conclusions:
                cid = c["conclusion_id"]
                snap = c.get("snapshot_id") or getattr(run, "snapshot_id", None)
                snap_by_conc[cid] = snap
                if snap:
                    for x in self._cit_repo.list_by_conclusion(cid):
                        if x.get("status") == "valid" and x.get("selection_key"):
                            keys = keys_by_snapshot.setdefault(snap, [])
                            if x["selection_key"] not in keys:
                                keys.append(x["selection_key"])
            resolved = self._resolve_evidence_map(keys_by_snapshot)

        for c in conclusions:
            cites = self._cit_repo.list_by_conclusion(c["conclusion_id"])
            snap = snap_by_conc.get(c["conclusion_id"])
            cite_items = []
            for x in cites:
                item = {"selection_key": x.get("selection_key"), "status": x.get("status")}
                if include_citation_evidence and x.get("status") == "valid" and snap:
                    self._attach_evidence(
                        item, resolved.get((snap, x.get("selection_key")))
                    )
                cite_items.append(item)
            items.append({
                "conclusion_id": c["conclusion_id"],
                "type": c.get("type"),
                "title": c.get("title"),
                "summary": c.get("summary"),
                "evidence_status": c.get("evidence_status"),
                "citations": cite_items,
            })

        out: dict = {
            "task_id": run.run_id,
            "run_type": run.run_type,
            "status": run.status,
            "started_at": run.started_at,
            "finished_at": run.finished_at,
            "duration_ms": run.duration_ms,
            "range": {
                "total_in_range": run.total_in_range,
                "analyzed_count": run.analyzed_count,
            },
            "result": {"items": items} if items else None,
            "error": None,
        }
        if run.error_kind:
            out["error"] = {
                "kind": run.error_kind,
                "stage": run.error_stage,
                "detail_masked": run.error_detail_masked,
            }
        ct = self._channel_repo.get_by_run(task_id)
        if ct is not None:
            out["reply"] = {
                "status": ct.get("reply_status"),
                "error_masked": ct.get("reply_error_masked"),
            }
        if run.run_type == "qa" and run.thread_id:
            out["thread"] = self._thread_view(run)
        return out

    def get_task_for_im(self, task_id: str) -> dict | None:
        """IM/飞书回复层任务视图：附带证据评论原文（最多展示 3 条由 formatter 控制）。"""
        return self.get_task(task_id, include_citation_evidence=True)

    def _resolve_evidence_map(self, keys_by_snapshot: dict[str, list[str]]) -> dict:
        """DEV-46 R-46-05：批量解析引用评论原文；未注入/失败时返回空（不阻断任务查询）。"""
        if self._snapshot_repo is None or not keys_by_snapshot:
            return {}
        resolve_many = getattr(self._snapshot_repo, "resolve_many", None)
        if resolve_many is None:
            return {}
        try:
            return resolve_many(keys_by_snapshot) or {}
        except Exception:  # noqa: BLE001 - 证据原文解析失败不阻断任务结果
            return {}

    @staticmethod
    def _attach_evidence(item: dict, sc) -> None:
        """把快照评论摘要挂到引用条目；缺失不编造。"""
        if sc is None:
            return
        item["content"] = getattr(sc, "content", "") or ""
        item["author_name_masked"] = getattr(sc, "author_name_masked", None) or "匿名用户"
        item["occurred_at"] = getattr(sc, "occurred_at", None)

    def _get_compare_task(
        self,
        task_id: str,
        compare_run: dict,
        include_citation_evidence: bool = False,
    ) -> dict:
        """DEV-32 T10：组装 compare 任务视图（与 theme/qa 统一 dict 结构，多出 coverage）。"""
        # 1) 结论 + 引用
        conclusions = sorted(
            self._compare_repo.list_conclusions(task_id),
            key=lambda c: (c.get("ordinal") or 0),
        )
        inputs = self._compare_repo.list_inputs(task_id)
        snap_by_session = {
            inp["session_id"]: inp.get("snapshot_id")
            for inp in inputs if inp.get("session_id") and inp.get("snapshot_id")
        }
        resolved: dict = {}
        if include_citation_evidence:
            keys_by_snapshot: dict[str, list[str]] = {}
            for conc in conclusions:
                for c in self._compare_repo.list_citations_by_conclusion(
                    conc["compare_conclusion_id"]
                ):
                    if c.get("status") != "valid":
                        continue
                    snap = snap_by_session.get(c.get("source_session_id") or "")
                    key = c.get("selection_key")
                    if snap and key:
                        keys = keys_by_snapshot.setdefault(snap, [])
                        if key not in keys:
                            keys.append(key)
            resolved = self._resolve_evidence_map(keys_by_snapshot)

        items = []
        for conc in conclusions:
            cites = self._compare_repo.list_citations_by_conclusion(
                conc["compare_conclusion_id"]
            )
            cite_items = []
            for c in cites:
                item = {
                    "source_session_id": c.get("source_session_id"),
                    "selection_key": c.get("selection_key"),
                    "status": c.get("status"),
                }
                if include_citation_evidence and c.get("status") == "valid":
                    snap = snap_by_session.get(c.get("source_session_id") or "")
                    self._attach_evidence(
                        item,
                        resolved.get((snap, c.get("selection_key"))) if snap else None,
                    )
                cite_items.append(item)
            items.append({
                "compare_conclusion_id": conc["compare_conclusion_id"],
                "category": conc.get("category"),
                "label": conc.get("label"),
                "summary": conc.get("summary"),
                "evidence_status": conc.get("evidence_status"),
                "citations": cite_items,
            })

        # 2) inputs → coverage（各场 comment_count）
        coverage = {inp["session_id"]: inp.get("comment_count") or 0 for inp in inputs}
        total_comments = sum(coverage.values())

        out: dict = {
            "task_id": task_id,
            "run_type": "compare",
            "status": compare_run.get("status"),
            "started_at": compare_run.get("started_at"),
            "finished_at": compare_run.get("finished_at"),
            "duration_ms": compare_run.get("duration_ms"),
            "range": {
                "session_count": len(inputs),
                "total_comments": total_comments,
            },
            "coverage": coverage,
            "result": {
                "summary": compare_run.get("summary"),
                "items": items if items else None,
            },
            "error": None,
        }
        if compare_run.get("error_kind"):
            out["error"] = {
                "kind": compare_run["error_kind"],
                "stage": compare_run.get("error_stage"),
                "detail_masked": compare_run.get("error_detail_masked"),
            }
        ct = self._channel_repo.get_by_run(task_id)
        if ct is not None:
            out["reply"] = {
                "status": ct.get("reply_status"),
                "error_masked": ct.get("reply_error_masked"),
            }
        return out

    def _thread_view(self, run) -> dict:
        """DEV-31 T6：任务视图的线程信息（IM/Web 标注"已关联前文 / 独立问答 / 快照缺失降级"）。

        snapshot_degraded 判据（§四）：追问 run 的 snapshot_id ≠ 线程首轮快照 ID
        （首轮快照被删后追问会重新冻结快照，与首轮不一致即降级）。
        """
        turn_no = run.turn_no or 1
        degraded = False
        if turn_no >= 2 and run.snapshot_id:
            runs = self._run_repo.list_by_thread(run.thread_id)
            first = min(runs, key=lambda r: r.turn_no or 0) if runs else None
            degraded = first is not None and run.snapshot_id != first.snapshot_id
        return {
            "thread_id": run.thread_id,
            "turn_no": run.turn_no,
            "thread_continued": turn_no >= 2,
            "snapshot_degraded": bool(degraded),
        }

    # ----------------------------------------------------------
    # 回复状态账本
    # ----------------------------------------------------------

    def mark_reply(self, task_id: str, ok: bool, error_masked: str | None = None) -> None:
        """回发结果后登记：ok=True → replied；失败 → failed（结果保留，可重发不重复分析）。"""
        self._channel_repo.update_reply(
            task_id, "replied" if ok else "failed", error_masked
        )
        run = self._run_repo.get(task_id)
        self._log_event(
            "task_replied" if ok else "task_reply_failed",
            task_id,
            run.run_type if run else "-",
            run.status if run else "-",
            error_kind=None if ok else (error_masked or "reply_failed"),
        )

    # ----------------------------------------------------------
    # 内部：任务流水日志（S5 REQ-29-05）
    # ----------------------------------------------------------

    def _log_event(self, event: str, task_id: str, run_type: str = "-", status: str = "-", **fields) -> None:
        """每任务四条流水之一；只记元数据（任务号/事件/状态/耗时/错误分类），不记问题与评论原文。"""
        extras = " ".join(f"{k}={v}" for k, v in fields.items() if v is not None)
        LOG.info(
            "%s task=%s run_type=%s status=%s%s",
            event, task_id, run_type, status, (" " + extras) if extras else "",
            extra={"task_id": task_id, "event": event},
        )

    # ----------------------------------------------------------
    # 内部：场次引用解析（REQ-30-01 统一口径）与去重记账
    # ----------------------------------------------------------

    def _resolve_session_id(self, ref: str) -> str:
        """别名/编号等价引用解析；未命中抛 SessionNotFoundError（路由层映射 404）。"""
        if self._session_repo is None:
            return ref
        session = resolve_session_ref(self._session_repo, ref)
        if session is None:
            raise SessionNotFoundError(f"场次引用不存在：{ref}")
        return session.session_id

    def _check_channel(self, channel: ChannelRef | None) -> ChannelRef | None:
        """渠道字段 fail-closed 早拦：提供了 channel 就必须四项非空。"""
        if channel is None:
            return None
        for field in ("platform", "event_id", "chat_id", "user_id"):
            if not (getattr(channel, field) or "").strip():
                raise ValueError(f"channel.{field} 不能为空")
        return channel

    def _effective_request_id(
        self, ch: ChannelRef | None, request_id: str | None
    ) -> str | None:
        """渠道事件且未显式传 request_id → 确定性幂等键（业务层 UNIQUE 兜底并发）。"""
        if request_id:
            return request_id
        if ch is not None:
            return f"chan:{ch.platform}:{ch.event_id}"
        return None

    def _find_existing(self, ch: ChannelRef | None, request_id: str | None):
        """幂等双轨查询：渠道事件表命中，或业务 request_id 幂等命中 → 复用既有任务。"""
        if ch is not None:
            ct = self._channel_repo.get_by_event(ch.platform, ch.event_id)
            if ct is not None:
                run = self._run_repo.get(ct["run_id"])
                if run is not None:
                    return run
        key = self._effective_request_id(ch, request_id)
        if key:
            return self._run_repo.find_by_idempotency(key)
        return None

    def _ensure_channel_task(self, ch: ChannelRef | None, run_id: str) -> None:
        """登记渠道关联；并发撞 (platform, event_id) 唯一约束 → 回读既有记录，不重复。"""
        if ch is None:
            return
        try:
            self._channel_repo.create({
                "channel_task_id": f"chan_{uuid.uuid4().hex[:12]}",
                "platform": ch.platform,
                "org_id": ch.org_id,
                "chat_id": ch.chat_id,
                "user_id": ch.user_id,
                "event_id": ch.event_id,
                "run_id": run_id,
            })
        except IntegrityError:
            existing = self._channel_repo.get_by_event(ch.platform, ch.event_id)
            if existing is None:
                raise
