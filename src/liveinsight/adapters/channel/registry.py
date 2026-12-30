"""渠道显式注册表（DEV-29 S4 REQ-29-04）：渠道插件边界。

设计（specs/dev-29-im-service-round.md §十）：
- 渠道 = 消息收发入口（飞书长连接 / 终端 stdin）。平台差异只留在适配器；
  网关（IMGateway）与命令层（CommandRouter）由 ChannelContext.build_gateway
  统一装配——两个渠道共用同一装配路径，这是"双入口一致性"的结构保证；
- 显式注册：仅 CHANNEL_REGISTRY 登记的渠道可启动；未注册名字告警跳过
  （fail-closed，不隐式自动发现）；
- 配置选择：IM_CHANNELS（逗号分隔，如 lark,terminal；none = 不启动任何渠道）
  决定启用哪些渠道；未列出的渠道完全不装配（不读凭证、不起线程）。
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Any, Callable, Protocol

LOG = logging.getLogger("liveinsight.im")


class ChannelHandle(Protocol):
    """渠道句柄：启动/停止最小接口；适配器内部自管线程。"""

    def start(self) -> None: ...
    def stop(self) -> None: ...


@dataclass
class ChannelContext:
    """渠道装配上下文：网关与命令层的统一装配入口（双入口一致性结构保证）。"""

    task_service: Any
    session_lister: Any
    settings: Any = None
    force_fake: bool = False
    stdin: Any = None   # None = sys.stdin（终端渠道用；测试注入 StringIO）
    stdout: Any = None  # None = sys.stdout
    spawn: Callable | None = None  # CommandRouter 后台执行器（测试注入内联执行）
    keywords_app: Any = None  # KeywordsAppService（可选，缺失时 /keywords /trends 返回未启用）

    def build_gateway(self, send_text, allowed_users):
        """两渠道共用的装配：CommandRouter + IMGateway（行为本体不在此复制）。"""
        from liveinsight.application.im_commands import CommandRouter
        from liveinsight.application.im_gateway import IMGateway

        commands = CommandRouter(
            task_service=self.task_service,
            session_lister=self.session_lister,
            send_text=send_text,
            spawn=self.spawn,
            keywords_app=self.keywords_app,
        )
        return IMGateway(allowed_users=allowed_users, send_text=send_text, commands=commands)


def start_lark(ctx: ChannelContext) -> ChannelHandle:
    """飞书长连接渠道（原 app._start_im_channel 逻辑迁入，行为不变）。"""
    from liveinsight.adapters.channel.lark_channel import LarkChannel, build_event_handler

    channel = LarkChannel.from_settings(ctx.settings)  # 凭证缺失 fail-closed 抛 LarkConfigError
    gateway = ctx.build_gateway(
        channel.send_text, allowed_users=ctx.settings.lark_allowed_user_ids()
    )
    ws_client = channel.build_ws_client(build_event_handler(channel, gateway))

    def _run_ws() -> None:
        # lark-oapi 的 ws 模块在导入时用 asyncio.get_event_loop() 抓住"当时的事件循环"，
        # start() 内部直接 loop.run_until_complete——若抓到的是 uvicorn 正在运行的循环，
        # 会抛 RuntimeError: This event loop is already running（真机暴露）。
        # 修法：给后台线程换上独立的新事件循环，并同步替换 SDK 模块级 loop 引用。
        import asyncio

        import lark_oapi.ws.client as _lark_ws_client

        _loop = asyncio.new_event_loop()
        asyncio.set_event_loop(_loop)
        if hasattr(_lark_ws_client, "loop"):
            _lark_ws_client.loop = _loop
        ws_client.start()

    thread = threading.Thread(target=_run_ws, name="lark-ws", daemon=True)

    class _LarkHandle:
        def start(self) -> None:
            thread.start()

        def stop(self) -> None:
            # lark-oapi 长连接无干净停止接口；守护线程随进程退出结束
            pass

    return _LarkHandle()


def start_terminal(ctx: ChannelContext) -> ChannelHandle:
    """终端渠道：stdin 逐行 = 消息，stdout = 回复；本地调试入口。"""
    from liveinsight.adapters.channel.terminal_channel import TERMINAL_USER_ID, TerminalChannel

    channel = TerminalChannel(stdin=ctx.stdin, stdout=ctx.stdout)
    # 终端固定身份恒在允许集 = 不受 IM 白名单过滤（产品负责人决策：本机即信任边界内，
    # Web 写令牌照常把守）；不修改 IMGateway 白名单行为本体。
    gateway = ctx.build_gateway(channel.send_text, allowed_users={TERMINAL_USER_ID})
    channel.bind(gateway)
    return channel


CHANNEL_REGISTRY: dict[str, Callable[[ChannelContext], ChannelHandle]] = {
    "lark": start_lark,
    "terminal": start_terminal,
}


def select_channel_starters(
    names: list[str],
    *,
    force_fake: bool = False,
    logger: logging.Logger | None = None,
) -> list[tuple[str, Callable[[ChannelContext], ChannelHandle]]]:
    """按配置选择渠道启动器；未注册名字告警跳过（fail-closed）。

    none = 不启动任何渠道；测试环境（force_fake）跳过飞书渠道，终端不受影响。
    """
    log = logger or LOG
    selected: list[tuple[str, Callable[[ChannelContext], ChannelHandle]]] = []
    for raw in names:
        name = (raw or "").strip().lower()
        if not name or name == "none":
            continue
        starter = CHANNEL_REGISTRY.get(name)
        if starter is None:
            log.warning("未知渠道名已跳过：%s（可选：%s）", name, sorted(CHANNEL_REGISTRY))
            continue
        if name == "lark" and force_fake:
            log.info("测试环境（FORCE_FAKE）跳过飞书渠道")
            continue
        selected.append((name, starter))
    return selected
