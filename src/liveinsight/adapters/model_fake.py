"""假模型适配器（离线测试用）。

特点：
  - 从 tests/fixtures/fake_responses.json 读确定性 JSON
  - 按 (prompt_id, chunk_no) 路由返回数据
  - 返回的 ModelCallResult.fake=True，明确标记是假结果
  - 不发任何 HTTP 请求，零网络依赖
  - 当 fixture 损坏时返回 MODEL_CONTRACT_ERROR

fixture 结构：
{
  "prompt_id": {
    "chunk_no": {...合法 JSON...},   # chunk_no 为字符串键 "1"/"5"
    "1": {...},
    "2": {...}
  }
}

theme_merge / qa_reduce 不分块 → 用固定键 "1"。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import ValidationError

from liveinsight.domain.model_contract import (
    ModelCallResult,
    ModelErrorKind,
    classify_http_status,
    extract_error_path,
    now_ms,
)

if TYPE_CHECKING:
    from pydantic import BaseModel


def _default_fixtures_path() -> Path:
    # src/liveinsight/adapters/model_fake.py → parents[3] = 项目根
    project_root = Path(__file__).resolve().parents[3]
    return project_root / "tests" / "fixtures" / "fake_responses.json"


class FakeModelGateway:
    """离线假模型，用于集成测试和开发调试。"""

    def __init__(self, fixtures_path: Path | None = None) -> None:
        self._fixtures_path = (fixtures_path or _default_fixtures_path()).resolve()
        self._cache: dict | None = None
        self.fake = True  # Pipeline 读取用（标记假模型结果）
        # 测试强制覆盖（None = 正常走 fixture；非 None = 直接返回指定错误/结果）
        self._forced_error: ModelErrorKind | None = None
        self._forced_latency_ms: int = 0

    # ----------------------------------------------------------
    # 加载 fixture（懒加载，异常时记为 None）
    # ----------------------------------------------------------

    def _load_fixtures(self) -> dict:
        if self._cache is not None:
            return self._cache
        try:
            self._cache = json.loads(self._fixtures_path.read_text(encoding="utf-8"))
            return self._cache
        except (FileNotFoundError, json.JSONDecodeError, OSError) as e:
            # 失败时记为 None，后续 call_structured 会返回 MODEL_UNKNOWN_ERROR
            self._cache = None
            raise

    # ----------------------------------------------------------
    # 核心方法（ModelGateway Protocol 要求）
    # ----------------------------------------------------------

    def call_structured(
        self,
        prompt_text: str,
        output_schema: type["BaseModel"],
        *,
        chunk_no: int | None = None,
        chunk_count: int | None = None,
        prompt_id: str | None = None,
        prompt_version: int | None = None,
    ) -> ModelCallResult:
        t_start = now_ms()

        # 0. 强制时延（模拟网络等待）
        if self._forced_latency_ms > 0:
            import time
            time.sleep(self._forced_latency_ms / 1000.0)

        # 1. 强制错误（绕过 fixture 路由）
        if self._forced_error is not None:
            return ModelCallResult(
                success=False,
                parsed=None,
                error_kind=self._forced_error,
                attempts=1,
                duration_ms=now_ms() - t_start,
                model_id="fake",
                fake=True,
            )

        # 2. fixture 文件可读？
        try:
            fixtures = self._load_fixtures()
        except Exception as e:
            return ModelCallResult(
                success=False,
                parsed=None,
                error_kind=ModelErrorKind.UNKNOWN,
                attempts=0,
                duration_ms=0,
                model_id="fake",
                fake=True,
            )

        if fixtures is None or not isinstance(fixtures, dict):
            return ModelCallResult(
                success=False,
                parsed=None,
                error_kind=ModelErrorKind.UNKNOWN,
                attempts=0,
                duration_ms=0,
                model_id="fake",
                fake=True,
            )

        # 2. 按 prompt_id + chunk_no 路由
        chunk_key = str(chunk_no) if chunk_no is not None else "1"
        prompt_block = fixtures.get(prompt_id or "")
        if not isinstance(prompt_block, dict):
            # prompt_id 在 fixture 里不存在 → 返回失败
            return ModelCallResult(
                success=False,
                parsed=None,
                error_kind=ModelErrorKind.UNKNOWN,
                attempts=1,
                duration_ms=now_ms() - t_start,
                model_id="fake",
                fake=True,
            )

        chunk_data = prompt_block.get(chunk_key)
        if chunk_data is None:
            # chunk_no 不存在（fixture 里没写这一块）
            return ModelCallResult(
                success=False,
                parsed=None,
                error_kind=ModelErrorKind.UNKNOWN,
                attempts=1,
                duration_ms=now_ms() - t_start,
                model_id="fake",
                fake=True,
            )

        # 3. 用 Pydantic 校验
        try:
            parsed = output_schema.model_validate(chunk_data)
        except ValidationError as e:
            # fixture 里的 JSON 合法但 schema 不匹配 → MODEL_CONTRACT_ERROR
            path = extract_error_path(e.errors())
            return ModelCallResult(
                success=False,
                parsed=None,
                error_kind=ModelErrorKind.CONTRACT_ERROR,
                attempts=1,
                duration_ms=now_ms() - t_start,
                model_id="fake",
                fake=True,
            )

        # 4. 成功
        return ModelCallResult(
            success=True,
            parsed=parsed,
            error_kind=None,
            attempts=1,
            duration_ms=now_ms() - t_start,
            model_id="fake",
            fake=True,
        )

    # ----------------------------------------------------------
    # 仅供测试 / 诊断用
    # ----------------------------------------------------------

    def reload_fixtures(self) -> None:
        """清空缓存，下次 call_structured 会重新读文件。"""
        self._cache = None

    def set_fixtures_path(self, path: str | Path) -> None:
        """运行时切换 fixture 文件路径。"""
        self._fixtures_path = Path(path).resolve()
        self._cache = None  # 强制下次 call 时重新加载

    def set_forced_error(self, kind: ModelErrorKind | None) -> None:
        """强制返回指定 ModelErrorKind（绕过 fixture 路由）。传 None 恢复正常。"""
        self._forced_error = kind

    def set_forced_latency(self, ms: int) -> None:
        """强制每次 call_structured sleep N 毫秒（模拟网络时延）。传 0 恢复正常。"""
        self._forced_latency_ms = max(0, int(ms))

    def reset_forced(self) -> None:
        """清除所有强制覆盖设置。"""
        self._forced_error = None
        self._forced_latency_ms = 0

    def list_available(self) -> dict[str, list[str]]:
        """列出 fixture 里有哪些 prompt_id + chunk_no。"""
        fixtures = self._load_fixtures()
        result: dict[str, list[str]] = {}
        for pid, block in fixtures.items():
            if isinstance(block, dict):
                result[pid] = sorted(str(k) for k in block.keys())
        return result
