"""测试公共 fixture 与辅助函数。"""
from __future__ import annotations

import os
from pathlib import Path

import pytest


# ============================================================
# 安全隔离：pytest 永远走 FakeModelGateway
# 避免系统环境变量 DASHSCOPE_API_KEY 导致 TestClient 启动的 app 误走 Real 网关
# ============================================================

@pytest.fixture(scope="session", autouse=True)
def _force_fake_model_gateway():
    """pytest 会话内强制 LIVEINSIGHT_FORCE_FAKE=1。"""
    os.environ["LIVEINSIGHT_FORCE_FAKE"] = "1"
    yield
    # 清理（恢复 pytest 前的值）
    os.environ.pop("LIVEINSIGHT_FORCE_FAKE", None)


@pytest.fixture
def tmp_project(tmp_path: Path) -> Path:
    """每个测试独占的临时项目根目录（测试数据不写工作区）。"""
    return tmp_path


@pytest.fixture
def settings(tmp_project: Path) -> "object":
    """默认测试配置：指向临时目录，禁用 .env 读取以保证隔离。"""
    return make_settings(tmp_project)


def make_settings(project_root: Path, **overrides) -> "object":
    """构造指向临时目录的 Settings，禁用 .env 读取以保证测试隔离。"""
    from liveinsight.config import Settings

    base = dict(
        project_root=project_root,
        env="test",
        log_level="WARNING",
        host="127.0.0.1",
        port=8765,
    )
    base.update(overrides)
    return Settings(_env_file=None, **base)
