"""DEV-43 QA-43-03：DEV-39 预算汇总 note 由 actual_usage_total_tokens 自动生成，禁止硬编码错数。"""
from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FINALIZE_SCRIPT = ROOT / "backup" / "dev-39-20261219" / "finalize_dev39.py"
DEV39_RESULTS = ROOT / "backup" / "dev-39-20261219" / "results"


def test_dev39_budget_note_derived_from_actual_usage_total():
    if not FINALIZE_SCRIPT.exists() or not DEV39_RESULTS.exists():
        pytest.skip("DEV-39 历史审计产物不在当前工作区")

    src = FINALIZE_SCRIPT.read_text(encoding="utf-8")
    # 旧硬编码错误口径必须消失
    assert "9,031,915" not in src
    assert "903 万" not in src
    # 预算 note 必须走统一生成函数，而不是手写字符串
    assert "format_budget_note(total" in src

    tree = ast.parse(src)
    funcs = [
        n for n in tree.body
        if isinstance(n, ast.FunctionDef) and n.name == "format_budget_note"
    ]
    assert len(funcs) == 1
    ns: dict = {}
    exec(compile(ast.Module(body=funcs, type_ignores=[]), str(FINALIZE_SCRIPT), "exec"), ns)
    fmt = ns["format_budget_note"]

    under = fmt(8_925_886)
    assert "实际 8,925,886 tokens" in under
    assert "剩余 74,114 tokens" in under
    assert "9,031,915" not in under and "超出" not in under

    over = fmt(9_031_915)
    assert "实际 9,031,915 tokens" in over
    assert "超出原‘约 900 万’口径 31,915 tokens（0.35%）" in over

    exact = fmt(9_000_000)
    assert "剩余 0 tokens" in exact and "超出" not in exact

    # 历史 summary 的字段口径自洽：actual_usage_total_tokens == 逐文件 usage 重算合计
    total = 0
    for f in sorted(DEV39_RESULTS.glob("*.json")):
        if f.name == "summary.json":
            continue
        d = json.loads(f.read_text(encoding="utf-8-sig"))
        usage = ((d.get("_meta") or {}).get("usage_this_run") if isinstance(d, dict) else None) or {}
        total += int(usage.get("total_tokens") or 0)
    summary = json.loads((DEV39_RESULTS / "summary.json").read_text(encoding="utf-8"))
    assert summary["budget"]["actual_usage_total_tokens"] == total == 8_925_886
    generated_note = fmt(summary["budget"]["actual_usage_total_tokens"])
    assert "8,925,886" in generated_note and "9,031,915" not in generated_note
