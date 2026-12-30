"""配置读取单元测试：默认值、环境变量优先级、白名单、密钥不泄露、路径解析、回环检测。"""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from liveinsight.config import DEFAULT_HOST, DEFAULT_PORT, Settings, get_settings


def test_default_host_and_port():
    s = Settings(_env_file=None)
    assert s.host == "127.0.0.1"
    assert s.port == 8765
    assert DEFAULT_HOST == "127.0.0.1"
    assert DEFAULT_PORT == 8765


def test_env_var_overrides_default(monkeypatch):
    monkeypatch.setenv("LIVEINSIGHT_PORT", "9000")
    s = Settings(_env_file=None)
    assert s.port == 9000


def test_invalid_port_raises(monkeypatch):
    monkeypatch.setenv("LIVEINSIGHT_PORT", "not-a-number")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_api_key_not_in_repr_or_str(monkeypatch):
    monkeypatch.setenv("MODEL_API_KEY", "sk-secret-12345")
    s = Settings(_env_file=None)
    assert "sk-secret-12345" not in repr(s)
    assert "sk-secret-12345" not in str(s)


def test_data_dirs_resolve_under_project_root(tmp_project):
    s = Settings(_env_file=None, project_root=tmp_project)
    assert s.data_dir == (tmp_project / "data").resolve()
    assert s.backup_dir == (tmp_project / "backup").resolve()
    assert s.log_dir == (tmp_project / "data" / "logs").resolve()
    assert s.db_path == (tmp_project / "data" / "liveinsight.db").resolve()


def test_absolute_data_dir_not_forced_under_root(tmp_project):
    abs_dir = tmp_project / "elsewhere"
    s = Settings(_env_file=None, project_root=tmp_project, data_dir=abs_dir)
    assert s.data_dir == abs_dir.resolve()


def test_im_channels_default_lark(tmp_project):
    from liveinsight.config import Settings

    s = Settings(_env_file=None, project_root=tmp_project)
    assert s.im_channel_names() == ["lark"]


def test_im_channels_parse_and_none(tmp_project):
    from liveinsight.config import Settings

    s = Settings(_env_file=None, project_root=tmp_project, im_channels=" lark , TERMINAL ")
    assert s.im_channel_names() == ["lark", "terminal"]
    s2 = Settings(_env_file=None, project_root=tmp_project, im_channels="none")
    assert s2.im_channel_names() == ["none"]


def test_binding_is_loopback():
    assert Settings(_env_file=None, host="127.0.0.1").binding_is_loopback() is True
    assert Settings(_env_file=None, host="localhost").binding_is_loopback() is True
    assert Settings(_env_file=None, host="::1").binding_is_loopback() is True
    assert Settings(_env_file=None, host="0.0.0.0").binding_is_loopback() is False
    assert Settings(_env_file=None, host="192.168.1.10").binding_is_loopback() is False


def test_env_file_loaded_when_no_env_var(tmp_project, monkeypatch):
    monkeypatch.delenv("LIVEINSIGHT_PORT", raising=False)
    (tmp_project / ".env").write_text("LIVEINSIGHT_PORT=1111\n", encoding="utf-8")
    s = get_settings(project_root=tmp_project)
    assert s.port == 1111


def test_real_env_var_overrides_env_file(tmp_project, monkeypatch):
    monkeypatch.delenv("LIVEINSIGHT_PORT", raising=False)
    (tmp_project / ".env").write_text("LIVEINSIGHT_PORT=1111\n", encoding="utf-8")
    monkeypatch.setenv("LIVEINSIGHT_PORT", "2222")
    s = get_settings(project_root=tmp_project)
    assert s.port == 2222


def test_unknown_env_keys_ignored(monkeypatch):
    monkeypatch.setenv("LIVEINSIGHT_TOTALLY_UNKNOWN_KEY", "x")
    monkeypatch.setenv("RANDOM_GARBAGE", "y")
    # 不应抛错；白名单外的键被忽略
    s = Settings(_env_file=None)
    assert not hasattr(s, "totally_unknown_key")
