"""终端渠道适配器（DEV-29 S4 REQ-29-04）：stdin/stdout 形态的消息渠道插件。

与飞书渠道（lark_channel）对等：只做"平台细节 ↔ 渠道中立消息"转换与收发，
不碰业务库、任务服务、模型；网关与命令层由 registry.ChannelContext 统一装配。

- stdin 逐行文本 = 一条消息（ChannelMessage 口径固定：platform/chat_id/user_id 均为 terminal）；
- stdout 打印 = 回复（与飞书同一 format_task_result 文案，双入口一致性）；
- EOF 或 stop() 干净退出；后台任务结果回发同一输出流。

日志纪律：与飞书渠道一致，只记事件序号与动作，不记消息正文。
"""
from __future__ import annotations

import logging
import sys
import threading

from liveinsight.application.im_gateway import ChannelMessage

LOG = logging.getLogger("liveinsight.im")

PLATFORM = "terminal"
CHAT_ID = "terminal"
TERMINAL_USER_ID = "terminal"


class TerminalChannel:
    """终端渠道适配器（实现 registry.ChannelHandle：start/stop）。"""

    def __init__(self, gateway=None, stdin=None, stdout=None) -> None:
        self._gateway = gateway
        self._stdin = stdin
        self._stdout = stdout
        self._seq = 0
        self._lock = threading.Lock()
        self._stopped = False
        self._thread: threading.Thread | None = None

    def bind(self, gateway) -> None:
        """接线网关（registry.build_gateway 产出）；分离构造与装配避免循环依赖。"""
        self._gateway = gateway

    # ------------------------------------------------------------ 收发

    def send_text(self, chat_id: str, text: str) -> str:
        """回复打印到 stdout（chat_id 忽略：终端只有一个会话）。"""
        print(
            text,
            file=self._stdout if self._stdout is not None else sys.stdout,
            flush=True,
        )
        return f"term_msg_{self._next_seq():06d}"

    def make_message(self, text: str) -> ChannelMessage:
        """终端一行文本 → 渠道中立消息（固定口径，身份不取自正文）。"""
        return ChannelMessage(
            platform=PLATFORM,
            event_id=f"term:{self._next_seq():06d}",
            chat_id=CHAT_ID,
            user_id=TERMINAL_USER_ID,
            text=text,
        )

    def run_line(self, text: str) -> str:
        """处理一行输入，返回网关动作分类（duplicate/guided/command/echoed/...）。"""
        return self._gateway.handle(self.make_message(text))

    # ------------------------------------------------------------ 生命周期

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="terminal-im", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stopped = True

    def _loop(self) -> None:
        """stdin 逐行处理；空行跳过；EOF 或 stop() 干净退出（线程不挂死）。"""
        stream = self._stdin if self._stdin is not None else sys.stdin
        try:
            for line in stream:
                if self._stopped:
                    break
                text = line.strip()
                if not text:
                    continue
                self.run_line(text)
        except Exception:
            LOG.exception("终端渠道读取出错，已退出")
        LOG.info("终端渠道已退出")

    def _next_seq(self) -> int:
        with self._lock:
            self._seq += 1
            return self._seq
