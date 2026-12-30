"""渠道显式注册表单元测试（DEV-29 S4 REQ-29-04，先红后绿）。

覆盖：注册表显式条目、配置选择（IM_CHANNELS）、未知渠道告警跳过（fail-closed）、
none/默认值/force_fake 语义——"关一方另一方可用"的选择层证据。
"""
from __future__ import annotations

import logging

from liveinsight.adapters.channel.registry import (
    CHANNEL_REGISTRY,
    ChannelContext,
    select_channel_starters,
)


class TestRegistryContents:
    def test_registry_exposes_lark_and_terminal(self):
        assert set(CHANNEL_REGISTRY) == {"lark", "terminal"}


class TestSelectChannelStarters:
    def _select(self, names, force_fake=False, logger=None):
        return [n for n, _ in select_channel_starters(
            names, force_fake=force_fake, logger=logger or logging.getLogger("test"),
        )]

    def test_default_lark_only(self):
        assert self._select(["lark"]) == ["lark"]

    def test_terminal_only(self):
        """关一方另一方可用：只配 terminal 时飞书完全不入选（不读凭证不起线程）。"""
        assert self._select(["terminal"]) == ["terminal"]

    def test_both_selected(self):
        assert self._select(["lark", "terminal"]) == ["lark", "terminal"]

    def test_none_selects_nothing(self):
        assert self._select(["none"]) == []

    def test_unknown_name_warns_and_skips(self, caplog):
        """未注册渠道名 → 告警跳过不崩溃，其余渠道照常（fail-closed）。"""
        with caplog.at_level(logging.WARNING):
            out = self._select(["terminal", "foo"])
        assert out == ["terminal"]
        assert any("foo" in r.message for r in caplog.records)

    def test_force_fake_skips_lark(self):
        """测试环境（FORCE_FAKE）不启动飞书，终端不受影响。"""
        assert self._select(["lark", "terminal"], force_fake=True) == ["terminal"]


class TestChannelContext:
    def test_build_gateway_is_shared_assembly(self):
        """两渠道的网关/命令层由同一装配函数产出（双入口一致性的结构保证）。"""
        sent: list[tuple[str, str]] = []

        ctx = ChannelContext(
            task_service=object(), session_lister=lambda limit: [], spawn=lambda fn: fn(),
        )
        gw1 = ctx.build_gateway(lambda c, t: sent.append((c, t)) or "m1", allowed_users={"a"})
        gw2 = ctx.build_gateway(lambda c, t: sent.append((c, t)) or "m2", allowed_users={"b"})
        assert type(gw1).__name__ == type(gw2).__name__ == "IMGateway"
