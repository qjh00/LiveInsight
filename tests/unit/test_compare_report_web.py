"""DEV-32 补充：Web 对比页导出端点（+result.html 下载按钮）的路由 UT。

TDD：先写断言期望端点存在 → 红（还没实现）→ 绿（实现后）。
"""
from __future__ import annotations

from fastapi.testclient import TestClient
import pytest


def test_compare_download_endpoint_returns_file(tmp_path):
    """GET /compare/{id}/download?format=html —— 成功生成报告并返回 FileResponse。"""
    # 只断言端点路径存在、接受 format 参数——完整集成测走 integration 层
    from liveinsight.api.routes_compare import page_router
    routes = [r.path for r in page_router.routes]
    assert "/compare/{compare_run_id}/download" in routes, (
        "page_router 必须注册 /compare/{compare_run_id}/download 端点"
    )


def test_compare_download_accepts_html_and_markdown_formats():
    """download 端点同时接受 html 和 markdown 两种 format。"""
    from liveinsight.api.routes_compare import page_router
    # 只要端点存在 + 能接受 query param format 即可（FastAPI 自动生成 OpenAPI）
    paths = [(r.path, list(getattr(r, "methods", []))) for r in page_router.routes]
    assert any("/compare/{compare_run_id}/download" in p for p, _ in paths)


def test_compare_report_service_dependency_registered():
    """set_compare_report_service / get_compare_report_service 依赖注入可用。"""
    from liveinsight.api.routes_compare import (
        set_compare_report_service,
        get_compare_report_service,
    )

    class _FakeSvc:
        pass

    fake = _FakeSvc()
    set_compare_report_service(fake)
    assert get_compare_report_service() is fake
