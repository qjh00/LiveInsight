"""提示词加载器适配器（读 registry.yaml → 返回 PromptEntry）。

职责：
  - 启动时加载 registry.yaml（YAML 解析）
  - load(prompt_id, version=None) → PromptEntry（领域层已校验完整性）
  - 业务代码**只**通过这里获取提示词（禁止内联）

本层只做文件 I/O + YAML 解析。校验逻辑全部委托 domain/prompt_registry.py 的纯函数。
"""
from __future__ import annotations

import yaml
from pathlib import Path

from liveinsight.domain.prompt_registry import (
    ALLOWED_STATUSES,
    PromptEntry,
    PromptIntegrityError,
    PromptLoaderError,
    PromptNotFoundError,
    PromptRegistryError,
    compute_file_sha256,
    detect_secrets,
    validate_entry,
    validate_variables,
)


class PromptLoader:
    """提示词加载器（项目根目录为基准解析 prompts/registry.yaml）。"""

    def __init__(self, project_root: Path | str) -> None:
        self._root = Path(project_root).resolve()
        self._registry_path = self._root / "prompts" / "registry.yaml"
        self._registry: dict | None = None
        self._loaded_entries: dict[str, PromptEntry] = {}  # 缓存：key = "prompt_id:version"

    # ----------------------------------------------------------
    # 注册表加载
    # ----------------------------------------------------------

    def load_registry(self) -> dict:
        """加载并校验 registry.yaml；异常时抛 PromptRegistryError。"""
        if self._registry is not None:
            return self._registry

        if not self._registry_path.is_file():
            raise PromptRegistryError(
                "REGISTRY_NOT_FOUND",
                f"registry.yaml 不存在: {self._registry_path}",
            )

        try:
            data = yaml.safe_load(self._registry_path.read_text(encoding="utf-8"))
        except yaml.YAMLError as e:
            raise PromptRegistryError(
                "REGISTRY_PARSE_ERROR",
                f"registry.yaml YAML 解析失败: {e}",
            ) from e

        if not isinstance(data, dict) or "entries" not in data:
            raise PromptRegistryError(
                "REGISTRY_BAD_FORMAT",
                f"registry.yaml 必须含 entries 列表",
            )

        # 完整性校验每个 entry
        for entry in data["entries"]:
            validate_entry(entry, base_dir=self._root)

        self._registry = data
        return data

    # ----------------------------------------------------------
    # load：业务代码唯一合法入口
    # ----------------------------------------------------------

    def load(self, prompt_id: str, version: int | None = None) -> PromptEntry:
        """加载指定提示词。

        规则：
          - version=None → 找 status="active" 的那条；多条 active → MULTIPLE_ACTIVE
          - version=N → 找 prompt_id + version 匹配的那条（status 不限 active / deprecated）
          - 找不到 → PromptNotFoundError

        完整性校验在 load_registry() 时已做；这里从缓存返回。
        """
        registry = self.load_registry()

        # 缓存 key
        cache_key = f"{prompt_id}:{version}"
        if cache_key in self._loaded_entries:
            return self._loaded_entries[cache_key]

        entries = registry["entries"]

        if version is None:
            # 找所有 prompt_id 匹配的 active entry
            active = [e for e in entries
                      if e["prompt_id"] == prompt_id and e.get("status") == "active"]
            if len(active) == 0:
                raise PromptNotFoundError(prompt_id)
            if len(active) > 1:
                versions = sorted(e["version"] for e in active)
                raise PromptRegistryError(
                    "MULTIPLE_ACTIVE",
                    f"prompt_id={prompt_id} 存在多条 active（versions={versions}），"
                    f"请显式指定 version 或切换 active 指针",
                )
            raw = active[0]
        else:
            # 找 prompt_id + version 匹配（status 不限）
            matches = [e for e in entries
                       if e["prompt_id"] == prompt_id and e.get("version") == version]
            if len(matches) == 0:
                raise PromptNotFoundError(prompt_id, version=version)
            raw = matches[0]

        # 读文件内容（用 registry 里已校验过的 SHA-256 + 文件路径）
        prompt_file = self._root / raw["file"]
        content = prompt_file.read_text(encoding="utf-8")

        entry = PromptEntry(
            prompt_id=raw["prompt_id"],
            version=raw["version"],
            schema_version=raw["schema_version"],
            model_family=raw["model_family"],
            status=raw["status"],
            file=raw["file"],
            content=content,
            sha256=raw["sha256"],
            template_variables=frozenset(raw.get("template_variables", [])),
        )

        self._loaded_entries[cache_key] = entry
        return entry

    # ----------------------------------------------------------
    # 工具：列出所有 prompt_id（测试 / 诊断用）
    # ----------------------------------------------------------

    def list_all_ids(self) -> list[str]:
        registry = self.load_registry()
        return list({e["prompt_id"] for e in registry["entries"]})
