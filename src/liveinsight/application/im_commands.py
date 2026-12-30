"""IM 命令层（DEV-29 S3 第③步 REQ-29-03）：五命令解析、任务提交/查询、结果回发。

职责边界（渠道无关，不接触任何平台 SDK）：
- 命令集：/help /sessions /analyze /ask /task（命令式引用场次）；
- /analyze、/ask 为长任务（分析 4~5 分钟）：先回执任务号，后台线程执行完成后
  把结果发回原会话，并用 TaskService.mark_reply 记回复状态账（回发失败不重复分析）；
- 查询（/task、/sessions）只读持久化结果，不调模型；
- 非命令文本返回 None，由网关按 S3 第②步行为原样回复（echo）。

日志纪律：只记任务号/动作，不记消息正文、问题原文、昵称、凭证。
"""
from __future__ import annotations

import logging
import threading
from collections import Counter
from datetime import datetime

from liveinsight.application.im_gateway import ChannelMessage
from liveinsight.application.task_service import ChannelRef

LOG = logging.getLogger("liveinsight.im")

SESSION_LIST_LIMIT = 10
QUESTION_MAX_CHARS = 200

HELP_TEXT = (
    "可用命令：\n"
    "/help  显示本说明\n"
    "/sessions  列出最近场次（别名 / 场次ID / 名称 / 时间）\n"
    "/analyze <场次ID或别名> [开始~结束] [处理要求]  提交主题分析，完成后在本会话回复\n"
    "/ask <场次ID或别名> <问题>  单轮问答（问题不超过 200 字），完成后在本会话回复\n"
    "/compare <场次1> <场次2> [场次3~5] [| 聚焦问题]  同房间多场对比（2-5 场），完成后回复\n"
    "/keywords <场次ID或别名>  查询 Top 10 关键词（实时统计，不调模型）\n"
    "/trends <场次ID或别名> <关键词1,关键词2,关键词3>  查询关键词时间趋势（最多 5 个）\n"
    "/task <任务号>  查询任务进度或结果\n"
    "说明：场次可用别名或场次ID引用（别名可在网页端设置）；"
    "时间格式如 2026-12-10T14:00~2026-12-10T15:00（不填为全场次，按本机时区）；"
    "分析只针对已导入的评论，不会实时监听直播间。"
)

USAGE = {
    "analyze": "用法：/analyze <场次ID或别名> [开始~结束] [处理要求]，例如 /analyze 双十二 2026-12-10T14:00~2026-12-10T15:00 看负面",
    "ask": "用法：/ask <场次ID或别名> <问题>，例如 /ask 双十二 观众最关心什么",
    "compare": "用法：/compare <场次1> <场次2> [场次3~5] [| 聚焦问题]，例如 /compare ses_a ses_b ses_c | 对比物流时效变化（需同房间，2-5 场）",
    "task": "用法：/task <任务号>，例如 /task 24eb5e6fbd3f",
}

RUN_TYPE_LABELS = {"theme_analysis": "主题分析", "qa": "问答", "compare": "多场对比"}
CONCLUSION_TYPE_LABELS = {"theme": "主题", "answer": "回答"}
COMPARE_CATEGORY_LABELS = {"common": "共同", "appeared": "新出现", "disappeared": "消失", "changed": "变化"}
EVIDENCE_LABELS = {"valid": "证据充分", "insufficient": "证据不足"}
CITATION_LABELS = {"valid": "有效", "invalid": "无效"}

_TIME_FORMATS = ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d")


def parse_command(text: str) -> tuple[str, str]:
    """返回 (命令, 参数原文)；非命令返回 ("text", 全文)，未知命令返回 ("unknown", 全文)。"""
    raw = (text or "").strip()
    if not raw.startswith("/"):
        return "text", raw
    head, _, rest = raw.partition(" ")
    name = head[1:].strip().lower()
    if name not in {"help", "sessions", "analyze", "ask", "compare", "keywords", "trends", "task"}:
        return "unknown", raw
    return name, rest.strip()


def _format_citation_comments(cites: list[dict], limit: int = 3) -> list[str]:
    """DEV-46 R-46-05：每次最多提取 3 条有效引用评论原文；缺失原文不编造。"""
    picked: list[dict] = []
    for c in cites or []:
        if c.get("status") != "valid":
            continue
        content = (c.get("content") or "").strip()
        if not content:
            continue
        picked.append(c)
        if len(picked) >= limit:
            break
    if not picked:
        return []
    lines = [f"   证据评论（{len(picked)} 条）："]
    for index, c in enumerate(picked, 1):
        author = c.get("author_name_masked") or "匿名用户"
        key = c.get("selection_key")
        sid = c.get("source_session_id")
        prefix = f"{sid} " if sid else ""
        key_part = f"#{key} " if key else ""
        one_line = " ".join(str(c.get("content") or "").split())
        lines.append(f"   {index}. [{author}] {prefix}{key_part}{one_line}")
    return lines


def format_task_result(task: dict) -> str:
    """把 TaskService.get_task 的结果转成纯文本；成功与失败都保留可核对信息。"""
    task_id = task.get("task_id", "")
    label = RUN_TYPE_LABELS.get(task.get("run_type"), task.get("run_type") or "")
    status = task.get("status")

    if status == "failed":
        err = task.get("error") or {}
        kind = err.get("kind") or "unknown"
        detail = err.get("detail_masked") or "无详细说明"
        return f"任务 {task_id}（{label}）失败（{kind}）：{detail}"
    if status == "empty":
        return f"任务 {task_id}（{label}）：范围内没有评论，未分析。"

    # ===== compare（多场对比）：四类 category + 证据来源场次 =====
    if task.get("run_type") == "compare":
        lines = [f"任务 {task_id}：完成（{label}）"]
        summary = (task.get("result") or {}).get("summary")
        if summary:
            lines.append(f"📌 {summary}")
        coverage = task.get("coverage") or {}
        if coverage:
            parts = [f"{sid}×{n}" for sid, n in coverage.items()]
            lines.append(f"覆盖 {len(coverage)} 场：" + "、".join(parts))
        items = ((task.get("result") or {}).get("items")) or []
        if not items:
            lines.append("（无对比结论）")
        for index, item in enumerate(items, 1):
            cat = COMPARE_CATEGORY_LABELS.get(item.get("category"), item.get("category") or "")
            label_t = item.get("label") or "（无标签）"
            prefix = f"{index}. [{cat}] {label_t}" if cat else f"{index}. {label_t}"
            lines.append(prefix)
            if item.get("summary"):
                lines.append(f"   {item['summary']}")
            cites = item.get("citations") or []
            if cites:
                # 按 source_session_id 分组展示来源场次 + key
                from collections import defaultdict
                by_session: dict[str, list] = defaultdict(list)
                for c in cites:
                    by_session[c.get("source_session_id", "?")].append(c)
                parts = []
                for sid, cs in by_session.items():
                    statuses = Counter(c.get("status") or "?" for c in cs)
                    stats = " / ".join(
                        f"{CITATION_LABELS.get(k, k)}×{v}" for k, v in sorted(statuses.items())
                    )
                    keys = ", ".join(c.get("selection_key") or "?" for c in cs)
                    parts.append(f"{sid}（{stats}）[{keys}]")
                lines.append(f"   证据：" + "  ".join(parts))
                lines.extend(_format_citation_comments(cites))
            if item.get("evidence_status") and item["evidence_status"] != "sufficient":
                ev = EVIDENCE_LABELS.get(item["evidence_status"], item["evidence_status"])
                lines.append(f"   证据状态：{ev}")
        reply = task.get("reply") or {}
        if reply.get("status") == "failed":
            lines.append("（结果回发曾失败，可重发，不重复对比）")
        return "\n".join(lines)

    # ===== theme_analysis / qa：原有分支不变 =====
    lines = [f"任务 {task_id}：完成（{label}）"]
    rng = task.get("range") or {}
    if rng.get("total_in_range") is not None:
        lines.append(
            f"范围：共 {rng.get('total_in_range')} 条评论，分析 {rng.get('analyzed_count')} 条"
        )

    items = ((task.get("result") or {}).get("items")) or []
    if not items:
        lines.append("（无结论）")
    for index, item in enumerate(items, 1):
        ctype = CONCLUSION_TYPE_LABELS.get(item.get("type"), item.get("type") or "")
        title = item.get("title") or "（无标题）"
        prefix = f"{index}. [{ctype}] " if ctype else f"{index}. "
        lines.append(f"{prefix}{title}")
        if item.get("summary"):
            lines.append(f"   {item['summary']}")
        ev = EVIDENCE_LABELS.get(item.get("evidence_status"), item.get("evidence_status") or "")
        if ev:
            lines.append(f"   证据：{ev}")
        cites = item.get("citations") or []
        if cites:
            counter = Counter(c.get("status") or "?" for c in cites)
            stats = " / ".join(
                f"{CITATION_LABELS.get(k, k)}×{v}" for k, v in sorted(counter.items())
            )
            lines.append(f"   证据引用 {len(cites)} 条（{stats}）")
            lines.extend(_format_citation_comments(cites))

    # DEV-31 T6：追问首轮快照缺失降级 → 明示不带前文（§四；判据在任务视图计算）
    thread = task.get("thread") or {}
    if thread.get("snapshot_degraded"):
        lines.append("（前文快照缺失，本轮为独立问答）")

    reply = task.get("reply") or {}
    if reply.get("status") == "failed":
        lines.append("（结果回发曾失败，可重发，不重复分析）")
    return "\n".join(lines)


def _parse_time(token: str, end: bool) -> float | None:
    """解析时间 token 为时间戳（float）；解析失败返回 None（fail-closed 不猜测）。

    纯日期：起始取当天 00:00:00，结束取当天 23:59:59；按本机时区解释。
    """
    for fmt in _TIME_FORMATS:
        try:
            dt = datetime.strptime(token, fmt)
        except ValueError:
            continue
        if fmt == "%Y-%m-%d":
            dt = dt.replace(hour=23, minute=59, second=59) if end else dt
        return dt.timestamp()
    return None


class CommandRouter:
    """命令分发：查询同步回复；/analyze、/ask 先回执、后台执行后回发结果。

    依赖注入（全部为可替换替身，方便测试）：
      task_service  TaskService（submit_theme_task / submit_qa_task / execute_task / get_task / mark_reply）
      session_lister (limit) -> list[session 对象，需有 session_id/name/started_at/ended_at]
      send_text     (chat_id, text) -> 平台消息编号（与网关共用渠道发送）
      spawn         (fn) -> None 后台执行器（默认守护线程）
    """

    def __init__(self, task_service, session_lister, send_text, spawn=None,
                 keywords_app=None) -> None:
        self._service = task_service
        self._list_sessions = session_lister
        self._send = send_text
        self._spawn = spawn or (lambda fn: threading.Thread(target=fn, daemon=True).start())
        self._keywords = keywords_app

    # ------------------------------------------------------------ 分发

    def dispatch(self, msg: ChannelMessage) -> str | None:
        """处理一条消息；返回立即回复文本；非命令文本返回 None（由网关 echo）。"""
        command, arg = parse_command(msg.text)
        if command == "text":
            return None
        if command == "help":
            return HELP_TEXT
        if command == "unknown":
            return f"未知命令。\n\n{HELP_TEXT}"
        if command == "sessions":
            return self._sessions()
        if command == "analyze":
            return self._analyze(msg, arg)
        if command == "ask":
            return self._ask(msg, arg)
        if command == "compare":
            return self._compare(msg, arg)
        if command == "keywords":
            return self._keywords_cmd(arg)
        if command == "trends":
            return self._trends_cmd(arg)
        return self._task(arg)

    # ------------------------------------------------------------ 各命令

    def _sessions(self) -> str:
        sessions = list(self._list_sessions(SESSION_LIST_LIMIT))
        if not sessions:
            return "还没有场次。请先在网页端导入直播评论数据。"
        lines = [f"最近 {len(sessions)} 个场次："]
        for s in sessions:
            started = _fmt_time(getattr(s, "started_at", None))
            ended = _fmt_time(getattr(s, "ended_at", None))
            span = f"{started} ~ {ended}" if ended else f"{started} 起"
            alias = getattr(s, "alias", None) or "-"
            lines.append(f"{alias}  {s.session_id}  {s.name}  {span}")
        lines.append("")
        lines.append("分析：/analyze <场次ID或别名> [开始~结束] [处理要求]")
        lines.append("问答：/ask <场次ID或别名> <问题>")
        return "\n".join(lines)

    def _analyze(self, msg: ChannelMessage, arg: str) -> str:
        parts = arg.split(maxsplit=1)
        if not parts:
            return USAGE["analyze"]
        session_id = parts[0].strip()
        rest = parts[1].strip() if len(parts) > 1 else ""

        from_at = to_at = None
        if rest:
            head, _, tail = rest.partition(" ")
            if "~" in head:
                from_at, to_at, ok = _parse_range(head)
                if not ok:
                    return f"无法解析时间范围：{head}。{USAGE['analyze']}"
                rest = tail.strip()

        ack = self._submit(msg, session_id, from_at, to_at, question=None)
        if isinstance(ack, str):
            return ack  # 错误/用法文本

        text = f"已受理：任务 {ack.task_id}（主题分析）。完成后我会在本会话发送结果，也可用 /task {ack.task_id} 查询。"
        if ack.deduplicated:
            text += "\n（该消息此前已受理，复用原任务，不重复分析。）"
        if rest:
            text += "\n说明：主题分析为固定流程，处理要求不影响分析内容；需要按要求回答请用 /ask <场次ID> <问题>。"
        self._spawn_finish(msg.chat_id, ack.task_id, question=None)
        return text

    def _ask(self, msg: ChannelMessage, arg: str) -> str:
        parts = arg.split(maxsplit=1)
        if len(parts) < 2 or not parts[1].strip():
            return USAGE["ask"]
        session_id, question = parts[0].strip(), parts[1].strip()
        if len(question) > QUESTION_MAX_CHARS:
            return f"问题过长（{len(question)} 字，上限 {QUESTION_MAX_CHARS} 字）。{USAGE['ask']}"

        ack = self._submit(msg, session_id, None, None, question=question)
        if isinstance(ack, str):
            return ack

        text = f"已受理：任务 {ack.task_id}（问答）。完成后我会在本会话发送结果，也可用 /task {ack.task_id} 查询。"
        if ack.deduplicated:
            text += "\n（该消息此前已受理，复用原任务，不重复分析。）"
        # DEV-31 T6：回执标注线程归属（§二；命令语法不变，仅文案）
        if ack.thread_continued:
            text += f"\n已关联前文（第 {ack.turn_no} 轮）。"
        elif ack.thread_continued is False:
            text += "\n本轮为独立问答，不沿用前文。"
        self._spawn_finish(msg.chat_id, ack.task_id, question=question)
        return text

    def _compare(self, msg: ChannelMessage, arg: str) -> str:
        """DEV-32 T10：/compare <场次1> <场次2> [场次3~5] [| 聚焦问题]。

        场次必须全部同房间、每场已有 succeeded 主题分析（fail-closed：不自动触发分析）。
        """
        # 1) 解析场次列表 + 可选 question（用 | 分隔）
        if "|" in arg:
            sessions_part, _, question_part = arg.partition("|")
            compare_question = question_part.strip()
        else:
            sessions_part = arg
            compare_question = ""
        session_ids = sessions_part.split()
        if len(session_ids) < 2:
            return USAGE["compare"] + "\n（至少指定 2 场）"
        if len(session_ids) > 5:
            return USAGE["compare"] + "\n（最多指定 5 场）"
        if compare_question and len(compare_question) > QUESTION_MAX_CHARS:
            return f"聚焦问题过长（{len(compare_question)} 字，上限 {QUESTION_MAX_CHARS} 字）。{USAGE['compare']}"

        # 2) 提交（渠道绑定走既有 ChannelRef 四元组）
        channel = ChannelRef(
            platform=msg.platform, event_id=msg.event_id,
            chat_id=msg.chat_id, user_id=msg.user_id,
        )
        try:
            ack = self._service.submit_compare_task(
                session_ids=session_ids,
                compare_question=compare_question,
                channel=channel,
            )
        except Exception as exc:
            name = type(exc).__name__
            if name == "CompareValidationError":
                return f"提交失败：{exc}"
            if name == "ComparePreconditionError":
                return f"前置条件不满足：{exc}\n（场次需同房间，且每场已有已完成的主题分析）"
            if isinstance(exc, ValueError):
                return f"提交失败：{exc}"
            LOG.exception("compare 提交异常：sessions=%s", session_ids)
            return "提交失败，请稍后重试。"

        text = (
            f"已受理：任务 {ack.task_id}（多场对比）。"
            f"完成后我会在本会话发送结果，也可用 /task {ack.task_id} 查询。"
        )
        if ack.deduplicated:
            text += "\n（该消息此前已受理，复用原任务，不重复对比。）"
        self._spawn_compare(msg.chat_id, ack.task_id)
        return text

    def _spawn_compare(self, chat_id: str, task_id: str) -> None:
        """compare 后台执行（不传 question 参数；TaskService.execute_task 的 compare 分支不需要）。"""
        self._spawn(lambda: self._finish_compare(chat_id, task_id))

    def _finish_compare(self, chat_id: str, task_id: str) -> None:
        try:
            self._service.execute_task(task_id)  # compare 不传 question
        except Exception:
            LOG.exception("compare 执行出错：task=%s", task_id)
            self._deliver(chat_id, task_id, f"任务 {task_id} 执行出错，请用 /task {task_id} 查询。")
            return

        task = self._get_task(task_id)
        text = (
            format_task_result(task)
            if task is not None
            else f"任务 {task_id} 执行后查询失败，请稍后用 /task {task_id} 查询。"
        )
        self._deliver(chat_id, task_id, text)

    def _task(self, arg: str) -> str:
        task_id = arg.strip()
        if not task_id:
            return USAGE["task"]
        try:
            task = self._get_task(task_id)
        except Exception:
            LOG.exception("查询任务失败：task=%s", task_id)
            return f"查询任务 {task_id} 出错，请稍后重试。"
        if task is None:
            return f"找不到任务 {task_id}。用 /help 查看命令说明。"
        if task.get("status") in ("queued", "running"):
            return f"任务 {task_id} 仍在处理（{task['status']}），请稍后再查。"
        return format_task_result(task)

    # ------------------------------------------------------------ 提交与后台执行

    def _submit(self, msg: ChannelMessage, session_id, from_at, to_at, question):
        """提交任务；成功返回 TaskAck，失败/缺参返回回复文本。"""
        if not session_id:
            return USAGE["ask"] if question is not None else USAGE["analyze"]
        channel = ChannelRef(
            platform=msg.platform,
            event_id=msg.event_id,
            chat_id=msg.chat_id,
            user_id=msg.user_id,
        )
        try:
            if question is None:
                return self._service.submit_theme_task(
                    session_id=session_id, from_at=from_at, to_at=to_at, channel=channel
                )
            return self._service.submit_qa_task(
                session_id=session_id,
                from_at=from_at,
                to_at=to_at,
                question=question,
                channel=channel,
            )
        except Exception as exc:
            # 校验失败按业务提示返回；未知异常不向会话泄露堆栈
            name = type(exc).__name__
            if name == "SessionNotFoundError":
                return f"场次引用 {session_id} 不存在。用 /sessions 查看可用场次（支持别名）。"
            if isinstance(exc, ValueError):
                return f"提交失败：{exc}"
            LOG.exception("提交任务失败：session=%s", session_id)
            return "提交失败，请稍后重试。"

    def _spawn_finish(self, chat_id: str, task_id: str, question: str | None) -> None:
        self._spawn(lambda: self._finish(chat_id, task_id, question))

    def _get_task(self, task_id: str) -> dict | None:
        """优先取带证据原文的 IM 任务视图；旧 Fake/替身无此方法时回退旧 get_task。"""
        getter = getattr(self._service, "get_task_for_im", None)
        if callable(getter):
            return getter(task_id)
        return self._service.get_task(task_id)

    def _finish(self, chat_id: str, task_id: str, question: str | None) -> None:
        """后台执行任务并回发结果；回发成败均记回复状态账（mark_reply）。"""
        try:
            self._service.execute_task(task_id, question=question)
        except Exception:
            LOG.exception("任务执行出错：task=%s", task_id)
            self._deliver(chat_id, task_id, f"任务 {task_id} 执行出错，请用 /task {task_id} 查询。")
            return

        task = self._get_task(task_id)
        text = (
            format_task_result(task)
            if task is not None
            else f"任务 {task_id} 执行后查询失败，请稍后用 /task {task_id} 查询。"
        )
        self._deliver(chat_id, task_id, text)

    def _deliver(self, chat_id: str, task_id: str, text: str) -> None:
        try:
            self._send(chat_id, text)
        except Exception as exc:
            LOG.exception("结果回发失败：task=%s", task_id)
            self._mark_reply(task_id, False, f"send:{type(exc).__name__}")
            return
        self._mark_reply(task_id, True, None)

    def _mark_reply(self, task_id: str, ok: bool, error_masked: str | None) -> None:
        try:
            self._service.mark_reply(task_id, ok, error_masked)
        except Exception:
            LOG.exception("回复状态记账失败：task=%s", task_id)

    # --------------------------------------------------------- 关键词 & 趋势

    def _keywords_cmd(self, arg: str) -> str:
        """/keywords <场次ID或别名> —— 同步查询 Top 10 关键词。"""
        if not self._keywords:
            return "关键词功能未启用（缺少 KeywordsAppService）。"
        session_id = arg.strip()
        if not session_id:
            return "用法：/keywords <场次ID或别名>"
        try:
            resp = self._keywords.get_keywords(session_id=session_id, top_n=10)
        except ValueError as e:
            return str(e)
        if resp.total_comments == 0 or not resp.keywords:
            return f"场次 {session_id} 暂无评论可统计。"
        lines = [f"📊 Top {len(resp.keywords)} 关键词（共 {resp.total_comments} 条评论）："]
        for i, kw in enumerate(resp.keywords, 1):
            lines.append(
                f"{i}. {kw.word}  ×{kw.count}  覆盖 {kw.coverage * 100:.1f}%"
                + (f"  相关：{'、'.join(kw.related[:3])}" if kw.related else "")
            )
        return "\n".join(lines)

    def _trends_cmd(self, arg: str) -> str:
        """/trends <场次ID或别名> <关键词1,关键词2...> —— 同步查询时间趋势。"""
        if not self._keywords:
            return "趋势功能未启用（缺少 KeywordsAppService）。"
        parts = arg.split(maxsplit=1)
        if len(parts) < 2:
            return "用法：/trends <场次ID或别名> <关键词1,关键词2,关键词3>（最多 5 个）"
        session_id = parts[0].strip()
        keywords = [k.strip() for k in parts[1].split(",") if k.strip()]
        if not keywords:
            return "请至少指定一个关键词。"
        try:
            resp = self._keywords.get_trends(
                session_id=session_id, keywords=keywords,
            )
        except ValueError as e:
            return str(e)
        if resp.total_buckets == 0:
            return f"场次 {session_id} 暂无趋势数据（可能无评论或关键词不在评论中）。"
        minutes = resp.bucket_size_seconds // 60
        lines = [f"📈 趋势（{len(resp.buckets)} 桶 × {minutes} 分钟，关键词：{'、'.join(keywords[:5])}）："]
        for b in resp.buckets:
            t = datetime.fromtimestamp(b.bucket_start).strftime("%H:%M")
            counts_str = "  ".join(
                f"{kw}×{cnt}" for kw, cnt in b.keyword_counts.items() if cnt > 0
            ) or "（无匹配）"
            lines.append(f"  {t}  {b.total_comments}条  {counts_str}")
        return "\n".join(lines)


def _parse_range(token: str) -> tuple[float | None, float | None, bool]:
    """解析 开始~结束 单 token 时间范围；任一侧解析失败整体拒绝。"""
    left, _, right = token.partition("~")
    from_at = _parse_time(left.strip(), end=False)
    to_at = _parse_time(right.strip(), end=True)
    if from_at is None or to_at is None:
        return None, None, False
    return from_at, to_at, True


def _fmt_time(ts) -> str:
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OSError):
        return "未知时间"
