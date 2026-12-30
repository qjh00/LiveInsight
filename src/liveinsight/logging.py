"""结构化 JSON 日志：控制台 + 轮转文件，字段白名单 + 递归脱敏。

保证（架构 NFR-OBS-001 基础）：
- 每行一条 JSON，含 timestamp/level/module。
- 密钥（api_key/token/password 等键，或 sk-... 值）被掩码。
- 昵称/评论原文（content/author_name 等 PII 键）被掩码。
- 日志写在 data/logs/，不写 C 盘。
"""
from __future__ import annotations

import json
import logging
import re
from logging.handlers import RotatingFileHandler
from typing import Any

_MASK = "***MASKED***"

# 敏感键：命中即整体掩码（不区分大小写）
_SENSITIVE_KEY_RE = re.compile(
    r"(api[_-]?key|token|password|passwd|secret|authorization|cookie)", re.IGNORECASE
)
# PII（个人可识别信息）键：命中即掩码，确保日志无昵称、无评论原文
_PII_KEY_RE = re.compile(
    r"(content|author_name|nickname|author_id|message|phone|address|email)", re.IGNORECASE
)
# 疑似密钥的值模式：sk- 开头、Bearer token 等
_SECRET_VALUE_RE = re.compile(
    r"(sk-[A-Za-z0-9_\-]{8,}|Bearer\s+[A-Za-z0-9_\-\.]+)", re.IGNORECASE
)

# 标准库 LogRecord 自带属性，不作为业务字段输出
_RESERVED_LOG_ATTRS = {
    "name", "msg", "args", "levelname", "levelno", "pathname", "filename",
    "module", "exc_info", "exc_text", "stack_info", "lineno", "funcName",
    "created", "msecs", "relativeCreated", "thread", "threadName",
    "processName", "process", "taskName", "message", "asctime",
}


def _mask_string(value: str) -> str:
    return _SECRET_VALUE_RE.sub(_MASK, value)


def redact(value: Any) -> Any:
    """递归脱敏：敏感键与 PII 键掩码，字符串中的密钥模式掩码。"""
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            key = str(k)
            if _SENSITIVE_KEY_RE.search(key) or _PII_KEY_RE.search(key):
                out[key] = _MASK
            else:
                out[key] = redact(v)
        return out
    if isinstance(value, (list, tuple)):
        return [redact(x) for x in value]
    if isinstance(value, str):
        return _mask_string(value)
    return value


class JsonFormatter(logging.Formatter):
    """把日志记录格式化为单行 JSON，并对 extra 字段递归脱敏。"""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "module": record.name,
            # 消息正文也做值模式掩码，防止密钥被写进自由文本
            "message": _mask_string(record.getMessage()),
        }
        for key, value in record.__dict__.items():
            if key in _RESERVED_LOG_ATTRS or key.startswith("_"):
                continue
            # 先按字段名判断：命中敏感/PII 键则整体掩码（标量值也能被拦截）
            if _SENSITIVE_KEY_RE.search(key) or _PII_KEY_RE.search(key):
                payload[key] = _MASK
            else:
                payload[key] = redact(value)
        if record.exc_info:
            payload["exc"] = (self.formatException(record.exc_info) or "")[:1000]
        return json.dumps(payload, ensure_ascii=False, default=str)


def configure_logging(settings: Any) -> logging.Logger:
    """配置 liveinsight 命名空间日志：控制台 + data/logs/liveinsight.log 轮转。"""
    logger = logging.getLogger("liveinsight")
    level = settings.log_level.upper() if isinstance(settings.log_level, str) else settings.log_level
    logger.setLevel(level)

    # DEBT-09 修复：close 旧 handler（尤其是 RotatingFileHandler），避免文件句柄泄露
    # 导致 pytest 测试间积累 ResourceWarning：unclosed file liveinsight.log
    for h in list(logger.handlers):
        try:
            h.close()
        except Exception:
            pass
    logger.handlers.clear()
    logger.propagate = False  # 避免向 root 重复输出

    formatter = JsonFormatter()

    console = logging.StreamHandler()
    console.setFormatter(formatter)
    logger.addHandler(console)

    settings.log_dir.mkdir(parents=True, exist_ok=True)
    file_handler = RotatingFileHandler(
        settings.log_dir / "liveinsight.log",
        maxBytes=10 * 1024 * 1024,  # 10MB
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    return logger
