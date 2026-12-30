"""DEV-20 Playwright 端到端测试（真实 Edge + 真实 HTTP 服务器）。

覆盖 Jinja2 server-side 渲染页面：
  1. 健康检查页 /health（JSON via <pre>）
  2. 运行详情页 /api/v1/runs/{run_id}/page（Jinja2）
  3. 报告 HTML（已导出本地 file:// URL）

所有 page.goto() 用 wait_until="domcontentloaded"——Jinja2 页面没有外部资源依赖，
Edge headless 在 wait_until="load"（等图片/CSS）模式下有概率卡住超时。

运行前置：
  - .venv 已装 pytest-playwright + playwright
  - 系统 Edge 可用（或手动 playwright install chromium）
  - conftest.py 会自动起 liveinsight 子进程 + 通过临时文件传递 boot_token
"""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest
import requests

_GOTO_KWARGS = {"wait_until": "domcontentloaded", "timeout": 15000}


# ============================================================
# 辅助：造数（demo → analysis → report）
# ============================================================

def _setup_full_flow(base_url: str, token: str) -> dict:
    """造数：demo_load → theme_analysis → report_export，返回关键 URL。"""
    headers = {"X-Session-Token": token} if token else {}

    r = requests.post(f"{base_url}/api/v1/demo/load", headers=headers, timeout=15)
    assert r.status_code == 201, f"demo load failed: {r.status_code} {r.text[:200]}"
    sid = r.json()["session_id"]

    r = requests.post(
        f"{base_url}/api/v1/analyses/theme",
        json={"session_id": sid, "request_id": f"pw_{int(time.time())}"},
        headers=headers,
        timeout=30,
    )
    assert r.status_code == 202, f"analysis failed: {r.status_code} {r.text[:200]}"
    run_id = r.json()["run_id"]

    # DEV-27 T3（K1）：分析已后台执行 → 轮询至终态再导出（断言变更已记录）
    deadline = time.time() + 120
    status = "queued"
    while time.time() < deadline:
        rr = requests.get(
            f"{base_url}/api/v1/runs/{run_id}", headers=headers, timeout=15
        )
        assert rr.status_code == 200, f"run query failed: {rr.status_code}"
        status = rr.json().get("run", {}).get("status", "")
        if status in {"succeeded", "failed", "empty", "interrupted"}:
            break
        time.sleep(1)
    assert status == "succeeded", f"analysis did not succeed: status={status}"

    r = requests.post(
        f"{base_url}/api/v1/reports/{run_id}/export",
        params={"format": "html", "force": "true"},
        headers=headers,
        timeout=15,
    )
    assert r.status_code == 200, f"report export failed: {r.status_code} {r.text[:200]}"
    report = r.json()
    file_path = report["file_path"]

    return {
        "session_id": sid,
        "run_id": run_id,
        "run_page_url": f"{base_url}/api/v1/runs/{run_id}/page",
        "report_file_path": file_path,
        "report_local_url": f"file:///{file_path.replace(os.sep, '/')}",
    }


# ============================================================
# Playwright 测试
# ============================================================


@pytest.fixture(scope="module")
def flow(base_url, token):
    """造数 fixture（module 级——Playwright 测试共享）。"""
    return _setup_full_flow(base_url, token)


def test_health_page_loaded(page, base_url):
    """浏览器访问 /health → 看到 JSON（degraded 状态）。"""
    page.goto(f"{base_url}/health", **_GOTO_KWARGS)
    content = page.content()
    assert '"status"' in content, "health JSON 缺 status 字段"
    assert '"model"' in content, "health JSON 缺 model 字段"


def test_health_model_degraded(page, base_url):
    """health 页面显示 model.configured=false（无 LITEINSIGHT_MODEL 环境变量）。"""
    page.goto(f"{base_url}/health", **_GOTO_KWARGS)
    content = page.content()
    assert '"configured": false' in content or '"configured":false' in content, \
        f"health 应显示 model.configured=false, got: {content[:200]}"


def test_run_detail_page_renders(page, flow):
    """运行详情页（Jinja2 server-side 渲染）——h1 + 徽章 + 块级 section。"""
    page.goto(flow["run_page_url"], **_GOTO_KWARGS)

    h1 = page.locator("h1").first
    assert h1.is_visible(), "h1 标题不可见"

    badges = page.locator(".badge")
    assert badges.count() > 0, "没有状态徽章"

    chunks_section = page.locator("h2", has_text="块级").first
    assert chunks_section.count() > 0, "块级明细 section 不存在"


def test_report_html_has_sections(page, flow):
    """导出的 HTML 报告有章节 + 模拟数据标识（本地 file:// URL）。"""
    file_path = flow["report_file_path"]
    assert Path(file_path).exists(), f"报告文件不存在: {file_path}"

    page.goto(flow["report_local_url"], **_GOTO_KWARGS)
    html = page.content()

    assert "执行" in html or "摘要" in html, "缺少章节标题"
    assert "模拟" in html, "缺少模拟数据标识"


def test_run_detail_diagnostic_link(page, flow):
    """运行详情页有"复制诊断信息"链接（跳转 /diagnostic JSON）。"""
    page.goto(flow["run_page_url"], **_GOTO_KWARGS)

    link = page.locator("a").first
    assert link.is_visible(), "诊断链接不可见"
    link.click()

    content = page.content()
    assert any(k in content for k in ("error_kind", "run_id", "diagnostic")), \
        f"诊断 JSON 内容不对: {content[:200]}"
