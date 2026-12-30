"""日志单元测试：结构化 JSON、字段白名单、密钥与 PII（个人可识别信息）脱敏。"""
from __future__ import annotations

import json
import logging

from liveinsight.logging import JsonFormatter, redact, configure_logging


def test_redact_masks_sensitive_keys():
    out = redact({"api_key": "sk-abc", "token": "t1", "password": "p1"})
    assert out["api_key"] == "***MASKED***"
    assert out["token"] == "***MASKED***"
    assert out["password"] == "***MASKED***"


def test_redact_masks_pii_keys():
    out = redact({"content": "评论原文", "author_name": "张三", "count": 3})
    assert out["content"] == "***MASKED***"
    assert out["author_name"] == "***MASKED***"
    assert out["count"] == 3


def test_redact_masks_nested_structures():
    out = redact({"outer": {"api_key": "sk-x", "keep": 1}, "list": [{"content": "原文"}]})
    assert out["outer"]["api_key"] == "***MASKED***"
    assert out["outer"]["keep"] == 1
    assert out["list"][0]["content"] == "***MASKED***"


def test_redact_masks_secret_value_pattern_in_string():
    out = redact({"msg": "the key is sk-abcdef123456 done"})
    assert "sk-abcdef123456" not in out["msg"]


def test_json_formatter_contains_required_fields():
    record = logging.LogRecord("liveinsight", logging.INFO, "x.py", 1, "hello", None, None)
    line = JsonFormatter().format(record)
    obj = json.loads(line)
    assert obj["level"] == "INFO"
    assert obj["module"] == "liveinsight"
    assert obj["message"] == "hello"
    assert "timestamp" in obj


def test_json_formatter_masks_extra_fields():
    record = logging.LogRecord("liveinsight", logging.WARNING, "x", 1, "msg", None, None)
    record.__dict__["api_key"] = "sk-leak-0001"
    record.__dict__["content"] = "评论原文"
    line = JsonFormatter().format(record)
    assert "sk-leak-0001" not in line
    assert "评论原文" not in line
    obj = json.loads(line)
    assert obj["api_key"] == "***MASKED***"
    assert obj["content"] == "***MASKED***"


def test_configure_logging_creates_log_file(tmp_project):
    from liveinsight.config import Settings

    s = Settings(_env_file=None, project_root=tmp_project, env="test", log_level="INFO")
    logger = configure_logging(s)
    logger.info("a line")
    assert (s.log_dir / "liveinsight.log").exists()
    text = (s.log_dir / "liveinsight.log").read_text(encoding="utf-8")
    assert "a line" in text
