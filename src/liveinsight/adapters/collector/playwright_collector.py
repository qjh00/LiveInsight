"""PlaywrightCollector：基于 Playwright 浏览器 WebSocket 拦截的真实采集器（FR-COL-002）。

与 FakeCollector 并列实现 LiveCollector Protocol：
  - FakeCollector：线程同步，硬编码产出模拟评论，无网络
  - PlaywrightCollector：AsyncIO + Playwright，真实浏览器旁听直播间 WS，解析真实弹幕

架构：
  LiveCollector.start()  [同步]
    → 后台线程 → asyncio.run(_async_main())
      → async_playwright().launch()
      → page.goto(room_url)    // domcontentloaded（直播页不用 networkidle）
      → page.on("websocket", _on_websocket)
        → 保存第一个命中的直播弹幕 WS（active_ws）
        → ws.on("framereceived", _handle_ws_frame)
          → {BilibiliWSParser | DouyinWSParser | KuaishouWSParser}.parse(raw)
            → on_comment(CommentEvent)   // 回调到 CollectionAppService
      → 心跳循环：定时往 active_ws 发心跳包

合规约束（由应用层 gate 强制保证）：
  - LIVEINSIGHT_ALLOW_REAL_COLLECTION=true 才能调用 start
  - 不自动登录、不绕过风控、不抓取 cookie
  - 默认有头浏览器（headless=False）便于调试、降低被风控概率

经验教训（项目内踩坑）：
  - Browser 和 BrowserContext 不能混用变量名（launch vs launch_persistent_context 返回类型不同）
  - 直播页不用 networkidle 等待（长连接导致永远到不了 networkidle）
  - persistent context 用 user_data_dir 复用登录态
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from liveinsight.domain.models import CommentEvent
from liveinsight.ports.live_collector import (
    CollectorStatus,
    GapType,
    LiveCollector,
    RecordingGap,
)


LOG = logging.getLogger("liveinsight.collector.playwright")


def _new_collector_id() -> str:
    return f"col_{uuid.uuid4().hex[:12]}"


def _system_edge_available() -> bool:
    """Windows 上是否存在系统 Edge（通常不在 PATH 中）。"""
    if sys.platform != "win32":
        return False
    paths = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe",
    ]
    if any(os.path.exists(os.path.expandvars(p)) for p in paths):
        return True
    return bool(shutil.which("msedge"))


def _resolve_browser_channel(explicit: str = "") -> str:
    """决定浏览器渠道：显式配置优先，否则系统 Edge → Chrome → Playwright 自带 chromium。

    DEV-46 追加二：旧实现把空配置直接当 "chromium"，
    在未下载 Playwright 自带 headless-shell 的机器上会启动失败。
    """
    channel = (explicit or "").strip().lower()
    if channel:
        return channel
    if _system_edge_available():
        return "msedge"
    if shutil.which("chrome"):
        return "chrome"
    return "chromium"


def _effective_headless(platform: str, headless: bool) -> bool:
    """抖音网页端在无头模式下不下发弹幕 WebSocket，必须使用有头浏览器。"""
    if (platform or "").lower() == "douyin":
        return False
    return bool(headless)


# ---------------------------------------------------------------- Parser 工厂

def _make_parser(platform: str) -> Any:
    """按平台返回对应 WS 协议解析器。"""
    p = platform.lower()
    if p == "bilibili":
        from .bilibili_parser import BilibiliWSParser
        return BilibiliWSParser()
    if p == "douyin":
        from .douyin_parser import DouyinWSParser
        return DouyinWSParser()
    if p == "kuaishou":
        from .kuaishou_parser import KuaishouWSParser
        return KuaishouWSParser()
    return None  # 未知平台


# ---------------------------------------------------------------- 运行时状态

@dataclass
class _CollectorRuntime:
    """单个采集实例的运行时状态。"""
    collector_id: str
    room_id: str
    platform: str
    room_url: str
    on_comment: Callable
    on_gap: Callable
    parser: Any = None

    thread: threading.Thread | None = None
    loop: asyncio.AbstractEventLoop | None = None

    status: CollectorStatus = CollectorStatus.STOPPED
    stop_event: threading.Event = field(default_factory=threading.Event)
    lock: threading.Lock = field(default_factory=threading.Lock)

    # 第一个命中的直播弹幕 WS（用于发心跳）
    # 用通用 Any 类型：各平台 WS 都是 playwright 的 WebSocket 对象
    active_ws: Any = None
    # 心跳协程 handle
    heartbeat_handle: asyncio.Handle | None = None

    def set_status(self, s: CollectorStatus) -> None:
        with self.lock:
            self.status = s

    def get_status(self) -> CollectorStatus:
        with self.lock:
            return self.status


# ---------------------------------------------------------------- Playwright 实现

class PlaywrightCollector:
    """真实采集器。

    构造参数（建议通过 Settings 注入）：
      headless: bool           无头模式；默认 False（有头便于调试 + 降低风控）
      user_data_dir: str       Playwright 持久化 profile 路径；留空则用临时 profile
      platform: str            bilibili / douyin / kuaishou
      room_url: str            默认直播间 URL（start() 传入的 room_id 是完整 URL 则覆盖）
    """

    def __init__(
        self,
        *,
        headless: bool = False,
        user_data_dir: str = "",
        platform: str = "bilibili",
        room_url: str = "",
        browser_channel: str = "",
    ) -> None:
        self._headless = headless
        self._user_data_dir = user_data_dir
        self._platform = platform.lower()
        self._room_url = room_url
        self._browser_channel = browser_channel  # "msedge" / "chrome" / "" (用 Playwright 自带 chromium)
        self._instances: dict[str, _CollectorRuntime] = {}
        self._instances_lock = threading.Lock()

    # ------------------------------------------------------------------ Protocol

    def start(
        self,
        room_id: str,
        *,
        on_comment: Callable,
        on_gap: Callable,
        collector_id: str | None = None,
    ) -> str:
        cid = collector_id or _new_collector_id()
        room_url = self._resolve_room_url(room_id)
        if room_url is None:
            room_url = room_id

        runtime = _CollectorRuntime(
            collector_id=cid,
            room_id=room_id,
            platform=self._platform,
            room_url=room_url,
            on_comment=on_comment,
            on_gap=on_gap,
            parser=_make_parser(self._platform),
        )
        with self._instances_lock:
            self._instances[cid] = runtime

        runtime.set_status(CollectorStatus.STARTING)
        runtime.thread = threading.Thread(
            target=self._thread_main,
            args=(runtime,),
            daemon=True,
            name=f"PlaywrightCollector-{cid}",
        )
        runtime.thread.start()
        return cid

    def stop(self, collector_id: str) -> None:
        with self._instances_lock:
            runtime = self._instances.get(collector_id)
        if runtime is None:
            return

        runtime.stop_event.set()

        loop = runtime.loop
        if loop is not None and not loop.is_closed():
            try:
                asyncio.run_coroutine_threadsafe(
                    self._async_cleanup(runtime), loop
                ).result(timeout=5.0)
            except Exception:  # noqa: BLE001
                pass

        if runtime.thread is not None:
            runtime.thread.join(timeout=5.0)
        runtime.set_status(CollectorStatus.STOPPED)

        # 清理 _instances 字典条目（status() 对不存在 collector_id 已返回 STOPPED，
        # 所以 pop 是安全的；active_count 等统计基于 len(_instances)，需要及时清理）
        with self._instances_lock:
            self._instances.pop(collector_id, None)

    def status(self, collector_id: str) -> CollectorStatus:
        with self._instances_lock:
            runtime = self._instances.get(collector_id)
        if runtime is None:
            return CollectorStatus.STOPPED
        return runtime.get_status()

    # ------------------------------------------------------------------ 线程主循环

    def _thread_main(self, runtime: _CollectorRuntime) -> None:
        loop = asyncio.new_event_loop()
        runtime.loop = loop
        try:
            asyncio.set_event_loop(loop)
            loop.run_until_complete(self._async_main(runtime))
        except Exception as exc:  # noqa: BLE001
            LOG.exception(
                "Playwright 采集线程异常退出 platform=%s room=%s: %s",
                runtime.platform, runtime.room_id, exc,
            )
            runtime.set_status(CollectorStatus.ERROR)
        finally:
            loop.close()
            runtime.loop = None
            # ERROR 是可供上层查询的真实故障状态，不能被正常收尾覆盖成 STOPPED
            if runtime.get_status() != CollectorStatus.ERROR:
                runtime.set_status(CollectorStatus.STOPPED)

    async def _async_main(self, runtime: _CollectorRuntime) -> None:
        try:
            from playwright.async_api import async_playwright
        except ImportError:
            runtime.set_status(CollectorStatus.ERROR)
            gap = RecordingGap(
                collector_id=runtime.collector_id,
                gap_type=GapType.BLOCKED,
                started_at=time.time(),
                reason_detail="playwright 未安装",
            )
            try:
                runtime.on_gap(gap)
            except Exception:
                pass
            return

        channel = _resolve_browser_channel(self._browser_channel)
        effective_headless = _effective_headless(self._platform, self._headless)
        if self._platform == "douyin" and self._headless:
            LOG.warning(
                "抖音网页端在无头模式下不下发弹幕 WebSocket，自动切换为有头模式 platform=douyin url=%s",
                runtime.room_url,
            )
        LOG.info(
            "Playwright 采集启动 platform=%s channel=%s headless=%s url=%s",
            self._platform, channel, effective_headless, runtime.room_url,
        )

        async with async_playwright() as pw:
            # 启动浏览器（失败必须记录日志 + 上报 BLOCKED gap，不能静默吞掉）
            try:
                if self._user_data_dir:
                    # 持久化 profile
                    from pathlib import Path
                    p = Path(self._user_data_dir)
                    p.mkdir(parents=True, exist_ok=True)
                    context = await pw.chromium.launch_persistent_context(
                        user_data_dir=str(p),
                        headless=effective_headless,
                        channel=channel if channel != "chromium" else None,
                    )
                else:
                    if channel == "chromium":
                        browser = await pw.chromium.launch(headless=effective_headless)
                    else:
                        # msedge / chrome channel
                        browser = await pw.chromium.launch(
                            channel=channel, headless=effective_headless,
                        )
                    context = await browser.new_context()
            except Exception as e:  # noqa: BLE001
                LOG.error(
                    "Playwright 浏览器启动失败 platform=%s channel=%s headless=%s url=%s: %s",
                    self._platform, channel, effective_headless, runtime.room_url, e,
                )
                runtime.set_status(CollectorStatus.ERROR)
                gap = RecordingGap(
                    collector_id=runtime.collector_id,
                    gap_type=GapType.BLOCKED,
                    started_at=time.time(),
                    reason_detail=f"浏览器启动失败: {e}",
                )
                try:
                    runtime.on_gap(gap)
                except Exception:
                    pass
                return

            page = await context.new_page()

            # WS 拦截
            page.on("websocket", lambda ws: self._on_websocket(ws, runtime))

            # 直播页！不用 networkidle（长连接导致永远到不了）
            try:
                await page.goto(runtime.room_url, wait_until="domcontentloaded", timeout=30000)
            except Exception as e:
                LOG.error(
                    "Playwright 页面导航失败 platform=%s url=%s: %s",
                    self._platform, runtime.room_url, e,
                )
                runtime.set_status(CollectorStatus.ERROR)
                gap = RecordingGap(
                    collector_id=runtime.collector_id,
                    gap_type=GapType.BLOCKED,
                    started_at=time.time(),
                    reason_detail=f"页面导航失败: {e}",
                )
                try:
                    runtime.on_gap(gap)
                except Exception:
                    pass
                return

            LOG.info(
                "Playwright 采集页面已打开 platform=%s url=%s",
                self._platform, runtime.room_url,
            )
            runtime.set_status(CollectorStatus.RUNNING)

            # 启动心跳循环（等 active_ws 出现后才能真的发心跳）
            runtime.heartbeat_handle = asyncio.ensure_future(
                self._heartbeat_loop(runtime)
            )

            # 等待 stop 信号
            while not runtime.stop_event.is_set():
                await asyncio.sleep(0.5)

            # 停止心跳
            if runtime.heartbeat_handle is not None and not runtime.heartbeat_handle.done():
                runtime.heartbeat_handle.cancel()

            try:
                await page.close()
                await context.close()
            except Exception:
                pass

    async def _async_cleanup(self, runtime: _CollectorRuntime) -> None:
        if runtime.heartbeat_handle is not None and not runtime.heartbeat_handle.done():
            runtime.heartbeat_handle.cancel()

    # ------------------------------------------------------------------ WS 拦截

    def _on_websocket(self, ws, runtime: _CollectorRuntime) -> None:
        """Playwright 拦截到新 WebSocket 时触发。

        选择策略（保存第一个符合条件的直播弹幕 WS）：
          1. 如果 runtime.active_ws 已经有了，不再覆盖
          2. 否则看 URL：bilibili 要包含 broadcastlv，douyin 要包含 webcast，kuaishou 要包含 livews
          3. 都匹配不上就保存第一个（兜底）
        """
        try:
            url = getattr(ws, "url", "")
        except Exception:
            url = ""

        LOG.info("Playwright 拦截到 WebSocket platform=%s url=%s", self._platform, url[:160])

        should_save = False
        if runtime.active_ws is None:
            if self._platform == "bilibili" and "broadcastlv" in url:
                should_save = True
            elif self._platform == "douyin" and ("webcast" in url or "douyin" in url):
                should_save = True
            elif self._platform == "kuaishou" and ("livews" in url or "kuaishou" in url):
                should_save = True
            elif url:  # 兜底：有 URL 就存
                should_save = True

        if should_save:
            runtime.active_ws = ws

        # 永远注册帧监听（即使已经有 active_ws，其他 WS 里的弹幕也要解析）
        try:
            ws.on("framereceived", lambda frame: self._handle_ws_frame(frame, runtime))
            ws.on("close", lambda: self._handle_ws_close(runtime))
        except Exception:
            pass

    def _handle_ws_frame(self, frame: bytes | str, runtime: _CollectorRuntime) -> None:
        if runtime.parser is None:
            return
        if not frame:
            return

        try:
            # DEV-46 R-46-08：Playwright 可能给 str 帧，统一转 bytes 避免解析器 TypeError
            if isinstance(frame, str):
                frame = frame.encode("utf-8", errors="ignore")
            elif isinstance(frame, (bytearray, memoryview)):
                frame = bytes(frame)
            events = runtime.parser.parse(frame)
        except Exception:
            return

        for ev in events:
            self._emit_from_parsed_event(ev, runtime)

    def _emit_from_parsed_event(self, ev: Any, runtime: _CollectorRuntime) -> None:
        """统一把各平台 parser 输出转成 CommentEvent。"""
        from .bilibili_parser import BiliDanmakuEvent
        from .douyin_parser import DouyinChatEvent
        from .kuaishou_parser import KuaishouChatEvent

        content = ""
        author_id = ""
        author_name = ""
        ts = time.time()
        metadata: dict = {"platform": self._platform}

        if isinstance(ev, BiliDanmakuEvent):
            if not ev.content:
                return
            content = ev.content
            author_id = str(ev.user_id)
            author_name = ev.username
            ts = ev.timestamp or ts
            metadata.update({
                "color": f"#{ev.color:06X}",
                "mode": ev.mode,
                "medal": ev.medal_name,
                "medal_level": ev.medal_level,
            })
        elif isinstance(ev, DouyinChatEvent):
            if not ev.content:
                return
            content = ev.content
            author_id = str(ev.user_id)
            author_name = ev.nickname
            ts = ev.timestamp or ts
        elif isinstance(ev, KuaishouChatEvent):
            if not ev.content:
                return
            content = ev.content
            author_id = ev.user_id
            author_name = ev.username
            ts = ev.timestamp or ts
        else:
            return  # 非弹幕类型不 emit

        comment = CommentEvent(
            source="playwright_collect",
            source_type="live_comment",
            channel_id=runtime.room_id,
            author_id=author_id,
            author_name=author_name,
            content=content,
            occurred_at=ts,
            message_id=f"{runtime.collector_id}_{self._platform}_{author_id}_{ts}",
            metadata=metadata,
        )
        try:
            runtime.on_comment(comment)
        except Exception:
            pass

    def _handle_ws_close(self, runtime: _CollectorRuntime) -> None:
        if runtime.active_ws is not None:
            runtime.active_ws = None
        gap = RecordingGap(
            collector_id=runtime.collector_id,
            gap_type=GapType.DISCONNECTED,
            started_at=time.time(),
            reason_detail="WebSocket 连接关闭",
        )
        try:
            runtime.on_gap(gap)
        except Exception:
            pass
        runtime.set_status(CollectorStatus.GAPPED)

    # ------------------------------------------------------------------ 心跳

    async def _heartbeat_loop(self, runtime: _CollectorRuntime) -> None:
        """通用心跳循环：等 active_ws 出现后，按平台协议定时发心跳。"""
        # 先等 WS 建立（最多 120s）
        waited = 0.0
        while runtime.active_ws is None and waited < 120 and not runtime.stop_event.is_set():
            await asyncio.sleep(0.5)
            waited += 0.5

        if runtime.active_ws is None or runtime.stop_event.is_set():
            return

        # 按平台定时发心跳
        if self._platform == "bilibili":
            from .bilibili_parser import make_heartbeat_packet
            interval = 30  # B 站 30s
            payload = make_heartbeat_packet()
        elif self._platform == "douyin":
            # DEV-46 R-46-08：抖音 webcast 协议的心跳/ACK 由直播间页面自身 JS 维护；
            # 旧实现会向页面 WS 注入裸 b"ping"，与 PushFrame 协议不兼容且可能触发断连。
            return
        elif self._platform == "kuaishou":
            interval = 15  # 快手 15s
            payload = json.dumps({"type": "ping"}).encode("utf-8")
        else:
            return  # 未知平台不发心跳

        while not runtime.stop_event.is_set():
            await asyncio.sleep(interval)
            if runtime.active_ws is None:
                continue
            try:
                await runtime.active_ws.send(payload)
            except Exception:
                # WS 可能已关闭，等 framereceived 或 close 事件触发 gap
                pass

    # ------------------------------------------------------------------ 工具

    def _resolve_room_url(self, room_id: str) -> str | None:
        if not room_id:
            return None
        if room_id.startswith(("http://", "https://")):
            return room_id
        # 纯数字 → 按平台拼 URL
        if room_id.isdigit():
            if self._platform == "bilibili":
                return f"https://live.bilibili.com/{room_id}"
            if self._platform == "douyin":
                return f"https://live.douyin.com/{room_id}"
            if self._platform == "kuaishou":
                return f"https://live.kuaishou.com/u/{room_id}"
        return self._room_url or None


# ------------------------------------------------------------------ 便捷工厂

def create_playwright_collector(
    *,
    platform: str = "bilibili",
    room_url: str = "",
    headless: bool = False,
    user_data_dir: str = "",
) -> LiveCollector:
    return PlaywrightCollector(
        platform=platform,
        room_url=room_url,
        headless=headless,
        user_data_dir=user_data_dir,
    )
