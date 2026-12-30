"""DEV-42 T1：直播间地址规则纯函数单元测试（先红后绿）。

覆盖规格 A-42-11/14/17/18/23 的规则侧与 §2.3.1：
  - supports_real_collection 平台支持判断
  - normalize_room_target 数字/URL 规范化、白名单、协议/端口/长度/内网/userinfo 拒绝
  - resolve_room_target 优先级 explicit > session > global 且不回退
  - normalize_room_if_address_like PATCH 保存用（普通房间标签原样、custom 原样）
  - CollectionTargetError 错误码与中文消息不回显原始输入
"""
from __future__ import annotations

import pytest

from liveinsight.domain.collection_target import (
    CollectionTargetError,
    normalize_room_if_address_like,
    normalize_room_target,
    resolve_room_target,
    supports_real_collection,
)


class TestSupportsRealCollection:
    @pytest.mark.parametrize("platform", ["bilibili", "douyin", "kuaishou", "BILIBILI", " Douyin "])
    def test_supported_platforms(self, platform):
        assert supports_real_collection(platform) is True

    @pytest.mark.parametrize("platform", ["custom", "web", "", "  ", None, "xigua"])
    def test_unsupported_platforms(self, platform):
        assert supports_real_collection(platform) is False


class TestNormalizeNumeric:
    @pytest.mark.parametrize(
        ("platform", "expected"),
        [
            ("bilibili", "https://live.bilibili.com/22637261"),
            ("douyin", "https://live.douyin.com/22637261"),
            ("kuaishou", "https://live.kuaishou.com/u/22637261"),
        ],
    )
    def test_numeric_to_platform_url(self, platform, expected):
        assert normalize_room_target(platform, "22637261") == expected

    def test_numeric_with_surrounding_spaces(self):
        assert normalize_room_target("bilibili", "  22637261  ") == "https://live.bilibili.com/22637261"

    def test_numeric_too_long_rejected(self):
        with pytest.raises(CollectionTargetError) as exc:
            normalize_room_target("bilibili", "1" * 21)
        assert exc.value.code == "COLLECTOR_ROOM_URL_INVALID"

    def test_unsupported_platform_numeric(self):
        with pytest.raises(CollectionTargetError) as exc:
            normalize_room_target("custom", "22637261")
        assert exc.value.code == "COLLECTOR_PLATFORM_UNSUPPORTED"
        assert exc.value.field == "room_url"


class TestNormalizeUrl:
    def test_valid_url_kept(self):
        assert (
            normalize_room_target("bilibili", "https://live.bilibili.com/22637261")
            == "https://live.bilibili.com/22637261"
        )

    def test_url_normalized_host_default_port_query_fragment(self):
        raw = "  https://LIVE.Bilibili.COM:443/22637261?from=x&token=secret#frag  "
        out = normalize_room_target("bilibili", raw)
        assert out == "https://live.bilibili.com/22637261"
        assert "secret" not in out and "from" not in out and "#" not in out

    def test_url_douyin_and_kuaishou(self):
        assert normalize_room_target("douyin", "https://live.douyin.com/888") == "https://live.douyin.com/888"
        assert (
            normalize_room_target("kuaishou", "https://live.kuaishou.com/u/abc_1")
            == "https://live.kuaishou.com/u/abc_1"
        )

    def test_path_case_preserved(self):
        assert (
            normalize_room_target("kuaishou", "https://live.kuaishou.com/u/AbC")
            == "https://live.kuaishou.com/u/AbC"
        )

    def test_empty_path_normalized_to_slash(self):
        assert normalize_room_target("bilibili", "https://live.bilibili.com") == "https://live.bilibili.com/"

    def test_exact_domain_required_for_platform(self):
        with pytest.raises(CollectionTargetError) as exc:
            normalize_room_target("bilibili", "https://live.douyin.com/123")
        assert exc.value.code == "COLLECTOR_ROOM_URL_INVALID"

    @pytest.mark.parametrize(
        "raw",
        [
            "http://live.bilibili.com/1",
            "javascript:alert(1)",
            "file:///etc/passwd",
            "data:text/html,hi",
            "ftp://live.bilibili.com/1",
            "https://evil.example.com/1",
            "https://live.bilibili.com.evil.com/1",
            "https://sub.live.bilibili.com/1",
            "https://127.0.0.1/1",
            "https://localhost/1",
            "https://10.0.0.1/1",
            "https://192.168.1.1/1",
            "https://live.bilibili.com:8443/1",
            "https://user:pass@live.bilibili.com/1",
            "https://live.bilibili.com/1 2",
            "https://live.bilibili.com/1\n2",
            "https://live.bilibili.com/../evil",
            "not-a-room-target",
            "https://live.bilibili.com/" + "a" * 500,
        ],
    )
    def test_invalid_inputs_rejected(self, raw):
        with pytest.raises(CollectionTargetError) as exc:
            normalize_room_target("bilibili", raw)
        assert exc.value.code == "COLLECTOR_ROOM_URL_INVALID"
        assert exc.value.field == "room_url"

    def test_invalid_message_does_not_echo_input(self):
        secret = "javascript:alert('SECRET-TOKEN-123')"
        with pytest.raises(CollectionTargetError) as exc:
            normalize_room_target("bilibili", secret)
        assert "SECRET-TOKEN-123" not in exc.value.message
        assert "javascript" not in exc.value.message.lower()
        assert "官方直播域名" in exc.value.message

    @pytest.mark.parametrize("raw", ["", None])
    def test_empty_raises_required(self, raw):
        with pytest.raises(CollectionTargetError) as exc:
            normalize_room_target("bilibili", raw)
        assert exc.value.code == "ROOM_URL_REQUIRED"

    @pytest.mark.parametrize("raw", ["   ", "\t\n"])
    def test_whitespace_only_raises_invalid(self, raw):
        with pytest.raises(CollectionTargetError) as exc:
            normalize_room_target("bilibili", raw)
        assert exc.value.code == "COLLECTOR_ROOM_URL_INVALID"

    def test_unsupported_platform_url(self):
        with pytest.raises(CollectionTargetError) as exc:
            normalize_room_target("web", "https://live.bilibili.com/1")
        assert exc.value.code == "COLLECTOR_PLATFORM_UNSUPPORTED"


class TestResolveRoomTarget:
    def test_priority_explicit_over_session_over_global(self):
        url, source = resolve_room_target(
            "bilibili",
            "123",
            "https://live.bilibili.com/456",
            "https://live.bilibili.com/789",
        )
        assert (url, source) == ("https://live.bilibili.com/123", "explicit")

    def test_session_used_when_explicit_empty(self):
        url, source = resolve_room_target(
            "douyin", "", "https://live.douyin.com/456", "https://live.douyin.com/789"
        )
        assert (url, source) == ("https://live.douyin.com/456", "session")

    def test_global_used_when_both_empty(self):
        url, source = resolve_room_target("kuaishou", None, "", "999")
        assert (url, source) == ("https://live.kuaishou.com/u/999", "global")

    def test_missing_when_all_empty(self):
        assert resolve_room_target("bilibili", None, None, "") == (None, "missing")

    def test_invalid_explicit_does_not_fall_back(self):
        with pytest.raises(CollectionTargetError) as exc:
            resolve_room_target(
                "bilibili",
                "https://evil.example.com/1",
                "https://live.bilibili.com/456",
                "https://live.bilibili.com/789",
            )
        assert exc.value.code == "COLLECTOR_ROOM_URL_INVALID"

    def test_invalid_session_does_not_fall_back_to_global(self):
        with pytest.raises(CollectionTargetError) as exc:
            resolve_room_target(
                "bilibili", "", "http://live.bilibili.com/1", "https://live.bilibili.com/789"
            )
        assert exc.value.code == "COLLECTOR_ROOM_URL_INVALID"

    def test_invalid_global_raises(self):
        with pytest.raises(CollectionTargetError) as exc:
            resolve_room_target("bilibili", None, None, "https://other.example.com/x")
        assert exc.value.code == "COLLECTOR_ROOM_URL_INVALID"

    def test_whitespace_explicit_does_not_fall_back(self):
        with pytest.raises(CollectionTargetError) as exc:
            resolve_room_target(
                "bilibili", "   ", "https://live.bilibili.com/456", "https://live.bilibili.com/789"
            )
        assert exc.value.code == "COLLECTOR_ROOM_URL_INVALID"


class TestNormalizeRoomIfAddressLike:
    def test_plain_labels_unchanged(self):
        for label in ("room_real_live", "ROOM-EVD", "测试房间", "room_001"):
            assert normalize_room_if_address_like("bilibili", label) == label

    def test_address_like_numeric_normalized(self):
        assert (
            normalize_room_if_address_like("bilibili", "22637261")
            == "https://live.bilibili.com/22637261"
        )

    def test_address_like_url_normalized(self):
        assert (
            normalize_room_if_address_like("douyin", "https://live.douyin.com/123?x=1")
            == "https://live.douyin.com/123"
        )

    def test_address_like_invalid_raises(self):
        for bad in (
            "http://live.bilibili.com/1",
            "javascript:alert(1)",
            "file:///etc/passwd",
            "https://evil.example.com/1",
        ):
            with pytest.raises(CollectionTargetError) as exc:
                normalize_room_if_address_like("bilibili", bad)
            assert exc.value.code == "COLLECTOR_ROOM_URL_INVALID"

    def test_unsupported_platform_returns_raw(self):
        assert normalize_room_if_address_like("custom", "22637261") == "22637261"
        assert normalize_room_if_address_like("custom", "https://evil.example.com/1") == "https://evil.example.com/1"
        assert normalize_room_if_address_like("web", "http://x") == "http://x"

    def test_empty_returns_raw(self):
        assert normalize_room_if_address_like("bilibili", "") == ""

    def test_whitespace_only_raises_invalid(self):
        for platform in ("bilibili", "custom"):
            with pytest.raises(CollectionTargetError) as exc:
                normalize_room_if_address_like(platform, "   ")
            assert exc.value.code == "COLLECTOR_ROOM_URL_INVALID"
