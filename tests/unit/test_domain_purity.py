"""架构门禁：domain/ 与 ports/ 不得 import sqlalchemy 或 fastapi（验收标准 4）。"""
from __future__ import annotations

import ast
from pathlib import Path

import liveinsight

_PKG_ROOT = Path(liveinsight.__file__).resolve().parent
_FORBIDDEN = {"sqlalchemy", "fastapi"}


def _forbidden_imports(module_dir: Path) -> list[tuple[str, str]]:
    violations: list[tuple[str, str]] = []
    for py_file in module_dir.rglob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] in _FORBIDDEN:
                        violations.append((str(py_file), alias.name))
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module.split(".")[0] in _FORBIDDEN:
                    violations.append((str(py_file), node.module))
    return violations


def test_domain_has_no_framework_imports():
    assert _forbidden_imports(_PKG_ROOT / "domain") == []


def test_ports_has_no_framework_imports():
    assert _forbidden_imports(_PKG_ROOT / "ports") == []
