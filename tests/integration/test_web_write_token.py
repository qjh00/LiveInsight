"""P3 修复回归测试：浏览器写请求令牌闭环。

问题背景（V1.0-R2 QA 问题 P3）：分析页 fetch 写请求的 X-Session-Token 固定为空字符串，
浏览器"生成主题"必被安全中间件 403 拒绝。本文件锁定"页面写请求头令牌 = 启动令牌"的闭环：
服务端把启动令牌注入页面模板，浏览器写请求（fetch 生成主题 / htmx 取消）携带该令牌。
"""
from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from tests.conftest import make_settings

_TOKEN_RE = re.compile(r"X-Session-Token['\"]?\s*[:=]\s*['\"]([A-Za-z0-9_\-]+)['\"]")


@pytest.fixture
def app_client(tmp_path):
    from liveinsight.app import create_app

    settings = make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app, raise_server_exceptions=False)
    return app, client


def _page_token(html: str) -> str:
    m = _TOKEN_RE.search(html)
    assert m is not None, "页面写请求头必须携带 X-Session-Token（不得为空字符串）"
    return m.group(1)


class TestWebWriteToken:
    def test_页面写请求令牌等于启动令牌(self, app_client):
        app, c = app_client
        html = c.get("/").text
        assert _page_token(html) == app.state.boot_token

    def test_htmx写请求头也带令牌(self, app_client):
        """取消按钮走 htmx POST，令牌经 hx-headers 统一下发，不得遗漏。"""
        _, c = app_client
        html = c.get("/").text
        assert "hx-headers" in html, "htmx 写请求（取消按钮）必须带令牌请求头"

    def test_页面令牌提交主题分析不再403(self, app_client):
        """用页面里拿到的令牌走浏览器等效写请求 → 正常 202，而不是 403。"""
        app, c = app_client
        body = c.post(
            "/api/v1/demo/load", headers={"X-Session-Token": app.state.boot_token}
        ).json()
        sid = body["session_id"]

        page_token = _page_token(c.get(f"/?session_id={sid}").text)
        r = c.post(
            "/api/v1/analyses/theme",
            headers={"X-Session-Token": page_token, "Content-Type": "application/json"},
            json={"session_id": sid},
        )
        assert r.status_code == 202, f"页面令牌提交主题分析应 202 排队，实际 {r.status_code}"
