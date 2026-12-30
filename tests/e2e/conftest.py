"""DEV-20 Playwright 端到端测试配置。

起 LiveInsight 子进程（干净 Jinja2 环境），
通过 LITEINSIGHT_BOOT_TOKEN_FILE 让子进程把 boot_token 写到临时文件，
等 /health 就绪后让 Playwright（系统 Edge）访问页面。

Playwright 默认用系统 Edge——沙箱网络限速导致官方 Chromium 下载失败时，
Edge 可直接用。
"""
from __future__ import annotations

import os
import re
import signal
import socket
import subprocess
import time
from pathlib import Path

import pytest
import requests


PROJECT_ROOT = Path(__file__).resolve().parents[2]
SERVER_HOST = "127.0.0.1"
SERVER_PORT = 8766  # 显式 LIVEINSIGHT_E2E_PORT 时的默认值；未设置则自动选空闲端口
SERVER_URL = f"http://{SERVER_HOST}:{SERVER_PORT}"
DEFAULT_STARTUP_TIMEOUT_SECONDS = 90.0

# 系统已装 Edge（沙箱网络限速导致 playwright install chromium 失败时兜底）
EDGE_PATH = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"


# 模块级变量：供 test_playwright.py 直接用
boot_token: str = ""
_token_file_path: Path | None = None
_proc: subprocess.Popen | None = None


def choose_server_port() -> int:
    """默认让系统分配空闲端口；需要固定端口时显式设置 LIVEINSIGHT_E2E_PORT。"""
    raw = os.environ.get("LIVEINSIGHT_E2E_PORT", "").strip()
    if raw:
        try:
            port = int(raw)
        except ValueError as exc:
            raise ValueError("LIVEINSIGHT_E2E_PORT 必须是 1-65535 的整数") from exc
        if not 1 <= port <= 65535:
            raise ValueError("LIVEINSIGHT_E2E_PORT 必须是 1-65535 的整数")
        return port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((SERVER_HOST, 0))
        return int(sock.getsockname()[1])


def startup_timeout_seconds() -> float:
    """启动超时可通过环境变量调整，避免慢机器的固定 20 秒误杀。"""
    raw = os.environ.get("LIVEINSIGHT_E2E_STARTUP_TIMEOUT")
    if raw is None or not raw.strip():
        return DEFAULT_STARTUP_TIMEOUT_SECONDS
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError("LIVEINSIGHT_E2E_STARTUP_TIMEOUT 必须是正数（秒）") from exc
    if value <= 0:
        raise ValueError("LIVEINSIGHT_E2E_STARTUP_TIMEOUT 必须是正数（秒）")
    return value


def build_child_env(tmp_data: Path, port: int = SERVER_PORT) -> dict[str, str]:
    """构造不依赖开发库、开发日志、真实模型或 IM 的子进程环境。"""
    env = os.environ.copy()
    env.update({
        "LIVEINSIGHT_HOST": SERVER_HOST,
        "LIVEINSIGHT_PORT": str(port),
        "LIVEINSIGHT_DATA_DIR": str(tmp_data),
        "LIVEINSIGHT_BACKUP_DIR": str(tmp_data / "backup"),
        "LIVEINSIGHT_DB_PATH": str(tmp_data / "liveinsight-e2e.db"),
        "LIVEINSIGHT_LOG_DIR": str(tmp_data / "logs"),
        "LITEINSIGHT_BOOT_TOKEN_FILE": str(tmp_data / "boot_token.txt"),
        "LIVEINSIGHT_FORCE_FAKE": "1",
        "IM_CHANNELS": "none",
        # 防止 DB_URL 覆盖显式 DB_PATH，或兼容变量绕过 MODEL_* 清空。
        "DB_URL": "",
        "MODEL_API_KEY": "",
        "MODEL_BASE_URL": "",
        "MODEL_NAME": "",
        "MODEL_PROVIDER": "",
        "DASHSCOPE_API_KEY": "",
        "LARK_APP_ID": "",
        "LARK_APP_SECRET": "",
        "LARK_ALLOWED_USERS": "",
        "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost",
    })
    return env


def sanitize_child_output(text: str) -> str:
    """子进程诊断可能包含配置 repr/连接串；展示前隐藏常见密钥形态。"""
    if not text:
        return ""
    patterns = (
        (r"(?i)((?:api[_-]?key|app[_-]?secret|session[_-]?token|boot[_-]?token)\s*[:=]\s*)([^\s,;]+)", r"\1***"),
        (r"(?i)(sk-[A-Za-z0-9_.\-]{4})[A-Za-z0-9_.\-]+", r"\1***"),
        (r"(?i)\b(postgresql|postgres|mysql|mariadb)(\+[a-zA-Z0-9_]+)?://([^:/@\s]+):([^@\s]+)@", r"\1\2://\3:***@"),
    )
    clean = text
    for pattern, replacement in patterns:
        clean = re.sub(pattern, replacement, clean)
    return clean


# ------------------------------------------------------------
# pytest-playwright 覆盖：用系统 Edge
# ------------------------------------------------------------

@pytest.fixture(scope="session")
def browser_type_launch_args():
    """覆盖 pytest-playwright 的启动参数——指定 executable_path 到系统 Edge。"""
    args = {"headless": True}
    edge = Path(EDGE_PATH)
    if edge.exists():
        args["executable_path"] = str(edge)
    return args


@pytest.fixture(scope="session", autouse=True)
def _liveinsight_server(tmp_path_factory):
    """起 LiveInsight 子进程——token 通过临时文件传递。"""
    global boot_token, _token_file_path, _proc, SERVER_PORT, SERVER_URL

    boot_token = ""
    timeout = startup_timeout_seconds()  # 配置错误应在创建子进程前失败。
    SERVER_PORT = choose_server_port()
    SERVER_URL = f"http://{SERVER_HOST}:{SERVER_PORT}"
    tmp_data = tmp_path_factory.mktemp("liveinsight_data")
    _token_file_path = tmp_data / "boot_token.txt"

    # 数据库、日志、模型和 IM 均与开发环境隔离。
    env = build_child_env(tmp_data, SERVER_PORT)

    py_exe = PROJECT_ROOT / ".venv" / "Scripts" / "python.exe"
    _proc = subprocess.Popen(
        [str(py_exe), "-m", "liveinsight"],
        cwd=str(PROJECT_ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    # 等 /health 就绪。慢机器上依赖导入和首次迁移可能超过 20 秒。
    started_at = time.monotonic()
    deadline = started_at + timeout
    ok = False
    last_probe = "尚未探测"
    http = requests.Session()
    http.trust_env = False  # 回环健康检查不经过开发机 HTTP 代理。
    try:
        while time.monotonic() < deadline:
            returncode = _proc.poll()
            if returncode is not None:
                last_probe = f"子进程已提前退出，returncode={returncode}"
                break
            try:
                r = http.get(f"http://{SERVER_HOST}:{SERVER_PORT}/health", timeout=1)
                last_probe = f"HTTP {r.status_code}"
                if r.status_code == 200:
                    ok = True
                    break
            except requests.RequestException as exc:
                last_probe = f"{type(exc).__name__}: {exc}"
            time.sleep(0.5)
    finally:
        http.close()

    if not ok:
        if _proc.poll() is None:
            _proc.terminate()
        try:
            _proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            _proc.kill()
            _proc.wait(timeout=5)
        out, err = _proc.communicate(timeout=5)
        elapsed = time.monotonic() - started_at
        token_written = _token_file_path.exists()
        raise RuntimeError(
            f"LiveInsight 子进程启动失败（等待 {elapsed:.1f}s / 上限 {timeout:.1f}s）\n"
            f"pid={_proc.pid} returncode={_proc.returncode} "
            f"token_written={token_written} last_probe={last_probe}\n"
            f"临时数据目录: {tmp_data}\n"
            f"stderr 末尾:\n{sanitize_child_output(err[-6000:])}\n"
            f"stdout 末尾:\n{sanitize_child_output(out[-2000:])}"
        )

    # 健康检查通过但令牌缺失时，不能让后续写请求以 403 的形式莫名其妙失败。
    token_error = None
    if not _token_file_path.exists():
        token_error = "启动令牌文件不存在"
    else:
        boot_token = _token_file_path.read_text(encoding="utf-8").strip()
        if not boot_token:
            token_error = "启动令牌文件为空"

    if token_error:
        if _proc.poll() is None:
            _proc.terminate()
        try:
            _proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            _proc.kill()
            _proc.wait(timeout=5)
        out, err = _proc.communicate(timeout=5)
        raise RuntimeError(
            f"LiveInsight 已通过健康检查，但{token_error}；path={_token_file_path}\n"
            f"stderr 末尾:\n{sanitize_child_output(err[-4000:])}\n"
            f"stdout 末尾:\n{sanitize_child_output(out[-1000:])}"
        )

    yield SERVER_URL

    # 关闭
    try:
        _proc.send_signal(signal.SIGTERM)
    except Exception:
        pass
    try:
        _proc.wait(timeout=5)
    except Exception:
        _proc.kill()


@pytest.fixture(scope="session")
def base_url(_liveinsight_server):
    """覆盖 pytest-playwright 的类方法 fallback，避免 pytest 10 弃用警告。"""
    return _liveinsight_server


@pytest.fixture(scope="session")
def token(_liveinsight_server):
    return boot_token


@pytest.fixture(scope="session")
def api(_liveinsight_server, token):
    """requests 会话——自动带 X-Session-Token header。"""
    s = requests.Session()
    s.base_url = _liveinsight_server  # type: ignore[attr-defined]
    if token:
        s.headers["X-Session-Token"] = token
    return s
