"""提示词注册表领域规则（纯函数 + frozen dataclass，零框架依赖）。

职责：
  1. PromptEntry —— 提示词加载后的统一返回结构
  2. validate_status / validate_variables / validate_entry —— 加载时的静态校验
  3. compute_file_sha256 —— 确定性 SHA-256 计算
  4. detect_secrets —— 提示词文件密钥 / 绝对路径检测（SEC-006）
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path


# ============================================================
# 错误类型（prompt_loader.py 运行时抛这些）
# ============================================================

class PromptLoaderError(Exception):
    """提示词加载错误基类。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message


class PromptRegistryError(PromptLoaderError):
    """注册表本身问题：YAML 解析 / 重复 ID / 非法状态 / 未知变量 / SHA 不符 / 密钥泄露。"""


class PromptNotFoundError(PromptRegistryError):
    """prompt_id + version 找不到。"""

    def __init__(self, prompt_id: str, version: int | None = None) -> None:
        v = f"v{version}" if version is not None else "active"
        super().__init__("PROMPT_NOT_FOUND", f"提示词 {prompt_id}@{v} 不存在")


class PromptIntegrityError(PromptRegistryError):
    """文件完整性问题：不存在 / 非 UTF-8 / SHA-256 不符 / 密钥。"""

    def __init__(self, reason: str) -> None:
        super().__init__("PROMPT_INTEGRITY_ERROR", reason)


# ============================================================
# 合法 status
# ============================================================

ALLOWED_STATUSES = {"active", "deprecated", "experimental"}


# ============================================================
# 可疑密钥 / 绝对路径模式（SEC-006）
# ============================================================

SUSPICIOUS_SECRET_PATTERNS: list[tuple[str, str]] = [
    # OpenAI / 通用 API key：sk- / pk- 开头
    ("api_key_sk", r"(sk|pk)-[A-Za-z0-9]{20,}"),
    # AWS Access Key
    ("aws_access_key", r"AKIA[A-Z0-9]{16}"),
    # 常见密钥变量名（不含值）
    ("openai_api_key_var", r"OPEN[_-]?API[_-]?KEY\s*="),
    ("api_key_var", r"API[_-]?KEY\s*="),
    # Windows 绝对路径（提示词里不该出现）
    ("windows_absolute_path", r"[A-Za-z]:\\[A-Za-z0-9_\-\\]+\.(py|yaml|yml|json|db|sqlite|env)"),
    # Unix 绝对路径
    ("unix_absolute_path", r"/home/[A-Za-z0-9_]+/[A-Za-z0-9_/\-]+\.(py|yaml|yml|json|db|sqlite|env)"),
]


# ============================================================
# PromptEntry（加载后返回的统一结构）
# ============================================================

@dataclass(frozen=True)
class PromptEntry:
    """提示词加载后的完整元信息 + 文本。

    应用层只拿这个对象，不直接读文件 / 读 registry.yaml。
    """
    prompt_id: str
    version: int
    schema_version: str
    model_family: str
    status: str
    file: str              # 相对项目根的路径（如 "prompts/theme_map.v1.md"）
    content: str           # 完整文本（含 markdown 元信息头）
    sha256: str            # 文件 SHA-256（hex 小写 64 位）
    template_variables: frozenset[str]


# ============================================================
# 核心校验函数（纯函数）
# ============================================================

def validate_status(status: str | None) -> bool:
    """status 必须是 active 或 deprecated。"""
    return status in ALLOWED_STATUSES


def validate_variables(text: str, allowed: set[str]) -> list[str]:
    """扫描 {xxx} 占位符，不在 allowed 里的返回。

    规则：
      - 占位符格式：{A-Za-z_}开头，后跟 [A-Za-z0-9_]*
      - 不匹配 {comments_block}（保留原样传给模型，业务层拼）
    """
    placeholders = re.findall(r'\{([A-Za-z_]\w*)\}', text)
    # 数据区块占位符（保留原样传给模型，业务层拼）：不在模板变量白名单里但合法
    DATA_BLOCK_NAMES = {
        "comments_block", "comments",          # Map 阶段：评论块
        "theme_summaries", "qa_summaries",     # Reduce 阶段：Map 输出合并区
        "map_outputs",                         # Reduce 阶段：通用 Map 输出
        "session_summaries",                   # DEV-32 对比阶段：每场主题合并区
    }
    unknown: list[str] = []
    seen = set()
    for ph in placeholders:
        if ph in DATA_BLOCK_NAMES:
            continue
        if ph in allowed:
            continue
        if ph not in seen:
            unknown.append(ph)
            seen.add(ph)
    return unknown


def compute_file_sha256(path: Path) -> str:
    """计算文件 SHA-256（确定性，UTF-8 编码）。"""
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def detect_secrets(text: str) -> list[str]:
    """检测提示词文本里是否含密钥 / 绝对路径（SEC-006 fail-closed）。"""
    hits: list[str] = []
    seen_patterns = set()
    for name, pattern in SUSPICIOUS_SECRET_PATTERNS:
        matches = re.findall(pattern, text, re.IGNORECASE)
        if matches and name not in seen_patterns:
            hits.append(f"{name}:{matches[0][:40]}")
            seen_patterns.add(name)
    return hits


def validate_entry(entry: dict, base_dir: Path) -> None:
    """校验单个 registry entry 的完整性。任一失败抛 PromptIntegrityError。

    检查项：
      1. status ∈ {active, deprecated}
      2. 文件存在 + 可读
      3. 文件是 UTF-8（无非法字节）
      4. SHA-256 匹配
      5. 无密钥 / 绝对路径
      6. 模板变量都在白名单
    """
    # 1. status
    if not validate_status(entry.get("status")):
        raise PromptRegistryError(
            "ILLEGAL_STATUS",
            f"prompt_id={entry.get('prompt_id')}: status 必须是 active、deprecated 或 experimental，当前={entry.get('status')!r}",
        )

    prompt_file = base_dir / entry["file"]
    pid = entry["prompt_id"]

    # 2. 文件存在
    if not prompt_file.is_file():
        raise PromptIntegrityError(f"PROMPT {pid} 文件不存在: {prompt_file}")

    # 3. UTF-8 + 读内容
    try:
        content = prompt_file.read_text(encoding="utf-8")
    except UnicodeDecodeError as e:
        raise PromptIntegrityError(f"PROMPT {pid} 文件不是合法 UTF-8: {e}") from e

    # 4. SHA-256
    actual_hash = compute_file_sha256(prompt_file)
    expected_hash = entry.get("sha256", "")
    if actual_hash != expected_hash:
        raise PromptIntegrityError(
            f"PROMPT {pid} SHA-256 不匹配（registry={expected_hash[:12]}..., 实际={actual_hash[:12]}...）。"
            f"文件可能被篡改，请检查并更新 registry.yaml。"
        )

    # 5. 密钥 / 绝对路径
    secrets = detect_secrets(content)
    if secrets:
        raise PromptIntegrityError(
            f"PROMPT {pid} 疑似泄露密钥或绝对路径: {secrets}"
        )

    # 6. 模板变量白名单
    allowed_vars = set(entry.get("template_variables", []))
    unknown = validate_variables(content, allowed_vars)
    if unknown:
        raise PromptRegistryError(
            "UNKNOWN_VARIABLE",
            f"PROMPT {pid} 含未在白名单里的模板变量: {unknown}。"
            f"请把变量加入 registry.yaml 的 template_variables 或改用数据区块方式拼入。"
        )
