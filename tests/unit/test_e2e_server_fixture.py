"""E2E 子进程 fixture 的隔离、超时与诊断单元测试。"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest


_CONFTEST_PATH = Path(__file__).resolve().parents[1] / "e2e" / "conftest.py"
_SPEC = importlib.util.spec_from_file_location("liveinsight_e2e_conftest", _CONFTEST_PATH)
assert _SPEC and _SPEC.loader
e2e_conftest = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(e2e_conftest)


def test_startup_timeout_defaults_to_90_and_can_be_configured(monkeypatch):
    monkeypatch.delenv("LIVEINSIGHT_E2E_STARTUP_TIMEOUT", raising=False)
    assert e2e_conftest.startup_timeout_seconds() == 90.0

    monkeypatch.setenv("LIVEINSIGHT_E2E_STARTUP_TIMEOUT", "120.5")
    assert e2e_conftest.startup_timeout_seconds() == 120.5

    monkeypatch.setenv("LIVEINSIGHT_E2E_STARTUP_TIMEOUT", "0")
    with pytest.raises(ValueError, match="LIVEINSIGHT_E2E_STARTUP_TIMEOUT"):
        e2e_conftest.startup_timeout_seconds()

    monkeypatch.setenv("LIVEINSIGHT_E2E_STARTUP_TIMEOUT", "not-a-number")
    with pytest.raises(ValueError, match="LIVEINSIGHT_E2E_STARTUP_TIMEOUT"):
        e2e_conftest.startup_timeout_seconds()


def test_port_selection_defaults_to_ephemeral_and_allows_fixed_port(monkeypatch):
    monkeypatch.delenv("LIVEINSIGHT_E2E_PORT", raising=False)
    first = e2e_conftest.choose_server_port()
    second = e2e_conftest.choose_server_port()
    assert 1 <= first <= 65535
    assert 1 <= second <= 65535

    monkeypatch.setenv("LIVEINSIGHT_E2E_PORT", "8877")
    assert e2e_conftest.choose_server_port() == 8877

    monkeypatch.setenv("LIVEINSIGHT_E2E_PORT", "0")
    with pytest.raises(ValueError, match="LIVEINSIGHT_E2E_PORT"):
        e2e_conftest.choose_server_port()


def test_child_env_is_hermetic_and_uses_temp_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("MODEL_API_KEY", "model-secret")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "dashscope-secret")
    monkeypatch.setenv("DB_URL", "postgresql://user:password@example.invalid/live")
    monkeypatch.setenv("LARK_APP_SECRET", "lark-secret")
    monkeypatch.setenv("IM_CHANNELS", "lark")
    monkeypatch.setenv("LIVEINSIGHT_LOG_DIR", "C:/should-not-be-used/logs")

    env = e2e_conftest.build_child_env(tmp_path)

    assert env["LIVEINSIGHT_DATA_DIR"] == str(tmp_path)
    assert env["LIVEINSIGHT_BACKUP_DIR"] == str(tmp_path / "backup")
    assert env["LIVEINSIGHT_DB_PATH"] == str(tmp_path / "liveinsight-e2e.db")
    assert env["LIVEINSIGHT_LOG_DIR"] == str(tmp_path / "logs")
    assert env["LITEINSIGHT_BOOT_TOKEN_FILE"] == str(tmp_path / "boot_token.txt")
    assert env["IM_CHANNELS"] == "none"
    assert env["LIVEINSIGHT_FORCE_FAKE"] == "1"

    for name in (
        "DB_URL",
        "MODEL_API_KEY",
        "MODEL_BASE_URL",
        "MODEL_NAME",
        "MODEL_PROVIDER",
        "DASHSCOPE_API_KEY",
        "LARK_APP_ID",
        "LARK_APP_SECRET",
        "LARK_ALLOWED_USERS",
    ):
        assert not env.get(name), name


def test_sanitize_child_output_masks_common_secret_shapes():
    raw = (
        "MODEL_API_KEY=sk-model-secret\n"
        "DASHSCOPE_API_KEY: sk-dashscope-secret\n"
        "postgresql://alice:db-password@db.example.invalid/live\n"
        "X-Session-Token: boot-secret\n"
        "normal startup line"
    )

    clean = e2e_conftest.sanitize_child_output(raw)

    assert "sk-model-secret" not in clean
    assert "sk-dashscope-secret" not in clean
    assert "db-password" not in clean
    assert "boot-secret" not in clean
    assert "normal startup line" in clean
    assert "***" in clean


def test_startup_failure_reports_phase_and_sanitized_output(tmp_path, monkeypatch):
    """用假进程验证超时诊断，不等待真实 90 秒，也不启动服务。"""
    monkeypatch.setenv("LIVEINSIGHT_E2E_STARTUP_TIMEOUT", "0.1")

    class FakeProcess:
        pid = 4242
        returncode = None

        def poll(self):
            return None

        def terminate(self):
            self.returncode = -15

        def wait(self, timeout):
            return self.returncode

        def kill(self):
            self.returncode = -9

        def communicate(self, timeout):
            return "stdout tail", "MODEL_API_KEY=must-not-leak\nstderr tail"

    fake = FakeProcess()
    monkeypatch.setattr(e2e_conftest.subprocess, "Popen", lambda *a, **kw: fake)
    monkeypatch.setattr(e2e_conftest.time, "sleep", lambda _seconds: None)
    clock = {"now": 0.0}
    monkeypatch.setattr(e2e_conftest.time, "monotonic", lambda: clock["now"])

    class FakeResponse:
        status_code = 503

    class FakeHttp:
        def __init__(self):
            self.trust_env = True

        def get(self, *_args, **_kwargs):
            clock["now"] += 1.0
            return FakeResponse()

        def close(self):
            pass

    monkeypatch.setattr(e2e_conftest.requests, "Session", FakeHttp)

    class FakeTempPathFactory:
        def mktemp(self, name):
            path = tmp_path / name
            path.mkdir(parents=True, exist_ok=True)
            return path

    with pytest.raises(RuntimeError) as exc_info:
        gen = e2e_conftest._liveinsight_server.__wrapped__(FakeTempPathFactory())
        next(gen)

    message = str(exc_info.value)
    assert "上限 0.1s" in message
    assert "pid=4242" in message
    assert "token_written=False" in message
    assert "last_probe=HTTP 503" in message
    assert "stderr tail" in message
    assert "must-not-leak" not in message
    assert "***" in message
