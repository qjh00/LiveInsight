"""模型网关端口契约（Ports，架构 §8.5）。

业务层只认这个 Protocol，不认 HttpModelGateway 或 FakeModelGateway 的具体实现。
两个适配器（Http / Fake）都要实现 call_structured 方法。

与仓储端口不同：模型网关的 call_structured 接收 prompt_text（业务层已经组装好的提示词）+ output_schema（Pydantic 类），返回 ModelCallResult（成功时 parsed 是 Pydantic 对象，失败时 error_kind 非空）。
"""
from __future__ import annotations

from pathlib import Path
from typing import Protocol, runtime_checkable

from pydantic import BaseModel

from liveinsight.domain.model_contract import ModelCallResult


@runtime_checkable
class ModelGateway(Protocol):
    """模型网关统一接口。

    约定：
      - prompt_text 是业务层组装好的完整提示词（含指令区 + 数据区块）
      - output_schema 是 Pydantic BaseModel 子类（Gateway 负责校验 schema 匹配）
      - chunk_no / chunk_count / prompt_id / prompt_version 用于日志和运行记录，
        不影响网关行为（只是附加元数据）
      - 返回 ModelCallResult（永远返回，抛异常是适配器内部事）
    """

    def call_structured(
        self,
        prompt_text: str,
        output_schema: type[BaseModel],
        *,
        chunk_no: int | None = None,
        chunk_count: int | None = None,
        prompt_id: str | None = None,
        prompt_version: int | None = None,
    ) -> ModelCallResult: ...
