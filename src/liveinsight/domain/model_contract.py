"""模型网关领域契约（纯函数 + Pydantic Schema + 错误类型，零框架依赖）。

职责：
  1. ModelErrorKind 枚举（8 种错误分类）
  2. ModelGatewayError（带 kind + detail）
  3. 结构化输出 Pydantic Schema：ThemeMapOutput / ThemeMergeOutput / QAMapOutput / QAMergeOutput
  4. ModelCallResult frozen dataclass
  5. extract_error_path / _classify_http_status / _classify_exception 工具函数
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict


# ============================================================
# 错误分类枚举
# ============================================================

class ModelErrorKind(str, Enum):
    """模型网关统一错误分类（架构 §13.1 + 开发计划 DEV-10 + DEV-27 T1 扩展）。

    每种错误有明确 HTTP 状态码映射和失败策略（DEV-27：分类表补全，UNKNOWN 仅兜底）：
      - NOT_CONFIGURED → 前端提示"请先配置模型"，不重试
      - AUTH_ERROR → 检查 API Key，不重试
      - BAD_REQUEST → 请求构造问题，不重试
      - NOT_FOUND → 模型名不存在，不重试
      - RATE_LIMIT → 退避重试（DEV-27 T2：指数退避）
      - TIMEOUT / NETWORK_ERROR → 可重试
      - CONTRACT_ERROR → 不重试（模型输出 schema 不匹配，重试没用）
      - SERVER_ERROR → 可重试
    """
    NOT_CONFIGURED = "MODEL_NOT_CONFIGURED"
    AUTH_ERROR     = "MODEL_AUTH_ERROR"
    TIMEOUT        = "MODEL_TIMEOUT"
    RATE_LIMIT     = "MODEL_RATE_LIMIT"
    NETWORK_ERROR  = "MODEL_NETWORK_ERROR"
    CONTRACT_ERROR = "MODEL_CONTRACT_ERROR"
    SERVER_ERROR   = "MODEL_SERVER_ERROR"
    BAD_REQUEST    = "MODEL_BAD_REQUEST"
    NOT_FOUND      = "MODEL_NOT_FOUND"
    UNKNOWN        = "MODEL_UNKNOWN_ERROR"


# DEV-27 T2（BUG-01）：仅这些错误可退避重试；确定性错误（AUTH/CONTRACT/BAD_REQUEST 等）立即失败
RETRYABLE_ERROR_KINDS: set[ModelErrorKind] = {
    ModelErrorKind.RATE_LIMIT,
    ModelErrorKind.SERVER_ERROR,
    ModelErrorKind.TIMEOUT,
    ModelErrorKind.NETWORK_ERROR,
}


# ============================================================
# ModelGatewayError
# ============================================================

class ModelGatewayError(Exception):
    def __init__(self, kind: ModelErrorKind, detail: str) -> None:
        self.kind = kind
        self.detail = detail
        super().__init__(f"[{kind.value}] {detail}")


# ============================================================
# 结构化输出 Schema（Pydantic，MVP 固定 extra="ignore"）
# ============================================================

class _BaseOutput(BaseModel):
    """所有模型输出 schema 的基类。extra="ignore" 防止多字段报错。"""
    model_config = ConfigDict(extra="ignore", populate_by_name=True)


class ThemeItem(BaseModel):
    """theme_map / theme_merge 返回的单个主题。"""
    model_config = ConfigDict(extra="ignore")

    theme_id: str                    # "t1" / "t2" ...
    label: str                       # 主题名（≤ 15 字，业务层校验）
    summary: str                     # 摘要（≤ 100 字，业务层校验）
    evidence_keys: list[str]         # selection_key 列表（必须属于当前快照，业务层校验）
    salience: Literal["high", "medium", "low"] | None = None


class ThemeMapOutput(_BaseOutput):
    """Map 阶段（每块）主题候选输出。"""
    chunk_id: str = ""                # "b1" / "b2" ...
    themes: list[ThemeItem]


class ThemeMergeOutput(_BaseOutput):
    """Reduce 阶段（全局）主题合并输出。"""
    themes: list[ThemeItem]          # MVP 预期 5-8 个


class QAItem(BaseModel):
    """qa_map / qa_reduce 返回的单个问答。"""
    model_config = ConfigDict(extra="ignore")

    question: str                    # 问题（≤ 30 字，业务层校验）
    answer_summary: str              # 回答摘要（≤ 150 字，业务层校验）
    evidence_keys: list[str]         # 引用的 selection_key
    confidence: Literal["high", "medium", "low"] | None = None


class QAMapOutput(_BaseOutput):
    """Map 阶段（每块）问答候选输出。"""
    chunk_id: str = ""
    answers: list[QAItem]


class QAMergeOutput(_BaseOutput):
    """Reduce 阶段（全局）问答合并输出。"""
    answers: list[QAItem]


# ============================================================
# DEV-32 同房间多场对比：compare_merge 输出契约
# ============================================================

# 对比结论分类：common=共同主题 / appeared=新增（后场出现前场无）/
# disappeared=消失（前场有后场无）/ changed=同主题但重点变化
CompareCategory = Literal["common", "appeared", "disappeared", "changed"]


class CompareEvidenceRef(BaseModel):
    """对比结论的证据引用：来源场次 + 该场次快照内的 selection_key 列表。

    证据校验（EvidenceService，T6）会逐条验证 (session_id, selection_key)
    能在该场次快照中解析到原文；解析失败 → invalid，不展示原文。
    """
    model_config = ConfigDict(extra="ignore")

    session_id: str
    selection_keys: list[str]


class CompareItem(BaseModel):
    """对比输出的单条结论。"""
    model_config = ConfigDict(extra="ignore")

    category: CompareCategory
    label: str
    summary: str
    evidence: list[CompareEvidenceRef]


class CompareMergeOutput(_BaseOutput):
    """compare_merge（对比合并）模型输出：整体摘要 + 对比结论列表。"""
    summary: str
    items: list[CompareItem]


# ============================================================
# ModelCallResult（frozen dataclass，返回给业务层）
# ============================================================

@dataclass(frozen=True)
class ModelCallResult:
    """一次模型调用的完整结果（成功或失败都返回）。

    字段设计：
      - success=True 时 parsed 是 Pydantic 对象，error_kind=None
      - success=False 时 parsed=None，error_kind 必填
      - attempts 记录总尝试次数（包括首次 + 最多 1 次修复重试）
      - fake 区分真模型 vs 假模型（假模型结果绝不冒充真实）
      - model_id 记录供应商 + 模型名（不含密钥）
      - duration_ms 是**首次**尝试的耗时（不是总耗时）
      - error_detail（DEV-27 T1）：失败时携带脱敏后的真实原因摘要（≤200 字符）
      - 绝不记录 api_key / 完整提示词 / 完整请求头
    """
    success: bool
    parsed: BaseModel | None
    error_kind: ModelErrorKind | None
    attempts: int
    duration_ms: int
    model_id: str
    fake: bool
    error_detail: str = ""
    # DEV-27 T2：429 响应的 Retry-After 秒数（0 = 未提供）
    retry_after_seconds: float = 0.0
    # DEV-27 T2：全部失败尝试留痕，元素 = (尝试序号, 错误分类, 脱敏摘要, 时间戳ms)
    retry_log: tuple = ()
    # DEV-28 REQ-28-02：token 用量留痕（{prompt_tokens, completion_tokens, total_tokens}，
    # 取自模型响应 usage；Fake 网关/上游未返回时为 None——缺省降级，不编造数值）
    usage: dict | None = None
    # DEV-38：拼装后完整提示词 SHA-256（由管线在调用后回填；网关不感知）
    assembled_prompt_sha256: str | None = None

    def __repr__(self) -> str:
        status = "OK" if self.success else f"FAIL[{self.error_kind}]"
        return f"ModelCallResult({status}, attempts={self.attempts}, fake={self.fake}, model={self.model_id})"


# ============================================================
# 工具函数（供 adapters 使用）
# ============================================================

def extract_error_path(errors: list[dict]) -> str:
    """从 Pydantic ValidationError.errors() 列表里提取第一个错误的定位路径。

    返回格式："themes.0.theme_id" 或 ".".join(loc)，空列表返回 "."。
    用于 ModelGatewayError.detail，帮助开发者快速定位 schema 不匹配处。
    """
    if not errors:
        return "."
    first = errors[0]
    loc = first.get("loc", ())
    if not loc:
        return "."
    return ".".join(str(x) for x in loc if x not in ("__root__",))


def classify_http_status(status: int) -> ModelErrorKind:
    """HTTP 状态码 → ModelErrorKind 映射（确定性，不依赖框架）。

    DEV-27 T1（DEBT-06）分类表补全：400/4xx → BAD_REQUEST、404 → NOT_FOUND、
    408 → TIMEOUT，UNKNOWN 仅作兜底（不再归类普通 4xx）。
    """
    mapping: dict[int, ModelErrorKind] = {
        400: ModelErrorKind.BAD_REQUEST,
        401: ModelErrorKind.AUTH_ERROR,
        403: ModelErrorKind.AUTH_ERROR,
        404: ModelErrorKind.NOT_FOUND,
        408: ModelErrorKind.TIMEOUT,
        429: ModelErrorKind.RATE_LIMIT,
    }
    if status in mapping:
        return mapping[status]
    if 500 <= status < 600:
        return ModelErrorKind.SERVER_ERROR
    if 400 <= status < 500:
        # 其余 4xx（402/405/422 等）＝ 请求构造问题
        return ModelErrorKind.BAD_REQUEST
    return ModelErrorKind.UNKNOWN


def redact_detail(text: str, max_len: int = 200) -> str:
    """错误详情脱敏 + 截断（DEV-27 T1，规格 §3.5）。

    规则：sk-/sk-sp- 开头 token、Bearer 后内容、邮箱、手机号 → "***"；
    超长截断到 max_len 字符。空输入返回空串。
    """
    import re

    if not text:
        return ""
    s = str(text)
    s = re.sub(r"Bearer\s+\S+", "Bearer ***", s)
    s = re.sub(r"sk-[A-Za-z0-9_\-]{4,}", "***", s)
    s = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "***", s)
    s = re.sub(r"1[3-9]\d{9}", "***", s)
    return s[:max_len]


def classify_exception(exc: Exception) -> ModelErrorKind:
    """httpx 异常 → ModelErrorKind 映射。

    httpx.TimeoutException 继承自 httpx.HTTPError
    httpx.NetworkError / httpx.ConnectError / httpx.SSLError 都归 NETWORK_ERROR
    """
    import httpx

    if isinstance(exc, httpx.TimeoutException):
        return ModelErrorKind.TIMEOUT
    if isinstance(exc, httpx.NetworkError):
        return ModelErrorKind.NETWORK_ERROR
    # 兜底：其他未知异常
    return ModelErrorKind.UNKNOWN


def now_ms() -> int:
    """当前 epoch 毫秒（给 adapters 算耗时用）。"""
    return int(time.time() * 1000)
