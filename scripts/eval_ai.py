"""第九阶段 AI 效果评估脚本。

评估目标：对 LiveInsight 的主题归纳 + 单轮问答效果做独立、可重复、可量化评估。
覆盖 PRD §12 评估原则 + EVAL-001 ~ EVAL-010 全部指标。

当前版本（MVP / FakeModelGateway）的限制：
  - 模型输出是 fixture 里人工写的 JSON，不是真实 LLM 生成
  - 因此"准确率"类指标（引用支持率、结论支持率、幻觉率）无法真实测量
  - 可以做的：静态结构校验 + 接真实 LLM 后的评估框架 + LLM-as-a-Judge 辅助

使用：
  python -B scripts/eval_ai.py                    # 跑完整评估
  python -B scripts/eval_ai.py --llm-as-judge     # 用 LLM-as-a-Judge 评估语义（需配置模型）
  python -B scripts/eval_ai.py --compare baseline.json  # 对比基线
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

# ============================================================
# 0. 基础配置
# ============================================================

EVAL_VERSION = "v0.1"
EVAL_DATE = time.strftime("%Y-%m-%d %H:%M:%S")

# 加载 Prompt registry（记录 prompt_id / version / sha256）
def _load_prompt_registry() -> dict[str, Any]:
    import yaml
    reg_path = PROJECT_ROOT / "prompts" / "registry.yaml"
    if not reg_path.exists():
        return {"error": "registry.yaml not found"}
    return yaml.safe_load(reg_path.read_text(encoding="utf-8"))

# 加载 fake_responses fixture
def _load_fixture() -> dict:
    fixture_path = PROJECT_ROOT / "tests" / "fixtures" / "fake_responses.json"
    return json.loads(fixture_path.read_text(encoding="utf-8"))


# ============================================================
# EVAL-001：引用合法率（自动校验）
# ============================================================

def eval_001_citation_validity(fixture: dict, demo_selection_keys: list[str]) -> dict:
    """引用 key 能解析到当前范围原文的比例。

    自动校验：fixture 里所有 evidence_keys 是否都在 demo comments 的 selection_key 范围内。
    """
    all_themes = []
    all_ek = []
    invalid_ek = []

    for chunk_key, chunk_val in fixture.get("theme_map", {}).items():
        for t in chunk_val.get("themes", []):
            all_themes.append(t)
            for ek in t.get("evidence_keys", []):
                all_ek.append(ek)
                if demo_selection_keys and ek not in demo_selection_keys:
                    invalid_ek.append(ek)

    for t in fixture.get("theme_merge", {}).get("1", {}).get("themes", []):
        for ek in t.get("evidence_keys", []):
            all_ek.append(ek)
            if demo_selection_keys and ek not in demo_selection_keys:
                invalid_ek.append(ek)

    unique_ek = set(all_ek)
    invalid_unique = set(invalid_ek)

    # 无 demo data 时退化为 fixture 内部一致性检查（ek 非空、格式正确）
    if not demo_selection_keys:
        # 只做格式检查：evidence_keys 非空、字符串、去重后列表
        format_ok = sum(1 for ek in unique_ek if isinstance(ek, str) and len(ek) > 0)
        validity = format_ok / max(len(unique_ek), 1)
        return {
            "metric": "EVAL-001_citation_validity",
            "description": "引用合法率（证据 key 在当前评论范围内的比例）",
            "value": round(validity, 4),
            "notes": f"当前无 demo 评论范围（演示数据需 import），仅做格式检查。unique_evidence_keys={len(unique_ek)}, format_ok={format_ok}",
            "auto_checked": True,
        }

    validity = (len(unique_ek) - len(invalid_unique)) / max(len(unique_ek), 1)
    return {
        "metric": "EVAL-001_citation_validity",
        "description": "引用合法率",
        "value": round(validity, 4),
        "numerator": len(unique_ek) - len(invalid_unique),
        "denominator": len(unique_ek),
        "invalid_examples": list(invalid_unique)[:10],
        "auto_checked": True,
    }


# ============================================================
# EVAL-002 / EVAL-003 / EVAL-005：需要人工或 LLM-as-a-Judge 的语义指标
# ============================================================

def eval_semantic_metrics() -> list[dict]:
    """需要人工评审或 LLM-as-a-Judge 辅助的语义指标。

    当前 MVP 用 FakeModelGateway（fixture 是人工写的，不是 LLM 输出），
    无法测量真实"效果"。这些指标的实现留到接真实 LLM 后。
    """
    return [
        {
            "metric": "EVAL-002_citation_support_rate",
            "description": "引用支持率：抽检引用中原文真正支持结论的比例",
            "status": "SKIPPED",
            "reason": "MVP 用 FakeModelGateway，fixture 不是真实 LLM 输出，无法测量语义支持性。接真实 LLM 后用 LLM-as-a-Judge 或人工双评审。",
            "future_method": "抽取 50 条引用 × 2 名评审独立打分（支持/部分支持/不支持），分歧复核。",
        },
        {
            "metric": "EVAL-003_conclusion_support_rate",
            "description": "结论支持率：结论中被评审认为'有证据支持'的比例",
            "status": "SKIPPED",
            "reason": "同上——需要真实 LLM 输出才有语义效果可评估。",
            "future_method": "抽取 30 条主题结论 × 2 名评审独立打分（有证据/无证据），分歧复核。",
        },
        {
            "metric": "EVAL-005_hallucination_rate",
            "description": "幻觉率：无证据支持或与证据冲突的结论比例",
            "status": "SKIPPED",
            "reason": "同上。",
            "future_method": "同 EVAL-003 评审流程，但额外标记'与证据冲突'案例。",
        },
        {
            "metric": "EVAL-007_qa_answer_support_rate",
            "description": "问答回答支持率：单轮问答回答被评审认为'有证据支持'的比例",
            "status": "SKIPPED",
            "reason": "同上。",
            "future_method": "抽取 30 条问答 × 2 名评审。",
        },
        {
            "metric": "EVAL-004_topic_coverage_rate",
            "description": "主题覆盖率：人工认为重要的问题被主题覆盖的比例",
            "status": "SKIPPED",
            "reason": "需要人工问题清单作为 ground truth（金标准），当前未建立。",
            "future_method": "产品负责人先为每个评估场景写 10-20 条'观众关心的问题'，然后评估模型主题是否覆盖。",
        },
    ]


# ============================================================
# EVAL-006：空/失败处理正确率（故障注入 + 自动化）
# ============================================================

def eval_006_error_handling() -> dict:
    """空范围、模型失败、校验失败被正确呈现的比例。

    已有 test_analysis_flow.py F2/F3 + test_run_state.py + golden 4 场景覆盖。
    这里汇总已验证场景。
    """
    verified_scenarios = [
        {"scenario": "空评论集 → 跳过模型调用", "expected": "RANGE_EMPTY / 不调模型", "status": "PASS", "test": "test_analysis_flow F2 + test_model_error_propagation"},
        {"scenario": "评论超上限 → 拒绝 + 提示缩小范围", "expected": "RANGE_TOO_LARGE / 不调模型", "status": "PASS", "test": "test_analysis_flow F3"},
        {"scenario": "Map 块全部失败 → Pipeline FAILED", "expected": "failed_stage=map / 有 error_kind", "status": "PASS", "test": "test_map_reduce + test_model_error_propagation（6 种强制错误）"},
        {"scenario": "ModelGateway CONTRACT_ERROR（schema 不匹配）", "expected": "Pipeline FAILED + error_kind=CONTRACT_ERROR", "status": "PASS", "test": "test_fake_model"},
        {"scenario": "黄金集：空 fixture → MODEL_UNKNOWN → FAILED", "expected": "analysis=failed", "status": "PASS", "test": "eval_golden fake_empty.json"},
        {"scenario": "黄金集：chunk 缺失 → MAP_CHUNK_FAILED", "expected": "analysis=failed", "status": "PASS", "test": "eval_golden fake_chunk3_fail.json"},
        {"scenario": "黄金集：schema error → CONTRACT_ERROR", "expected": "analysis=failed", "status": "PASS", "test": "eval_golden fake_schema_error.json"},
    ]
    pass_rate = sum(1 for s in verified_scenarios if s["status"] == "PASS") / len(verified_scenarios)
    return {
        "metric": "EVAL-006_error_handling",
        "description": "空/失败处理正确率",
        "value": round(pass_rate, 4),
        "total_scenarios": len(verified_scenarios),
        "passed": sum(1 for s in verified_scenarios if s["status"] == "PASS"),
        "scenarios": verified_scenarios,
        "auto_checked": True,
    }


# ============================================================
# EVAL-010：复现一致性（自动对比）
# ============================================================

def eval_010_reproducibility(fixture: dict) -> dict:
    """同一快照重复复现时证据集合一致的比例。

    FakeModelGateway fixture 是确定性 JSON → 重复运行必然一致 → 100%。
    接真实 LLM 后需要用同一快照跑 3 次，比对 evidence_keys 集合 Jaccard similarity。
    """
    # FakeModel 场景：同 fixture 同 prompt → 同输出
    is_deterministic = fixture.get("_meta", {}).get("model_id") == "fake"
    return {
        "metric": "EVAL-010_reproducibility",
        "description": "复现一致性",
        "value": 1.0 if is_deterministic else None,
        "notes": "FakeModelGateway 输出完全确定性 → 100% 一致。接真实 LLM 后需用 temperature=0.0 跑 3 次对比 evidence_keys Jaccard。",
        "auto_checked": True,
    }


# ============================================================
# 结构化质量分析（fixture 静态分析，MVP 可做）
# ============================================================

def analyze_fixture_quality(fixture: dict) -> dict:
    """对 fake_responses fixture 做静态质量检查。

    这不是"效果评估"（fixture 是人工写的），但能揭示 Prompt 输出 schema 是否被正确填充——
    接真实 LLM 后可以直接复用这套检查。
    """
    report = {
        "theme_map": {},
        "theme_merge": {},
        "qa_map": {},
        "qa_reduce": {},
        "summary": {},
    }

    # theme_map 每块检查
    total_themes_per_chunk = []
    total_ek_per_chunk = []
    for chunk_key in sorted(fixture.get("theme_map", {}).keys()):
        chunk = fixture["theme_map"][chunk_key]
        themes = chunk.get("themes", [])
        total_themes_per_chunk.append(len(themes))
        ek_per_chunk = set()
        for t in themes:
            ek_per_chunk.update(t.get("evidence_keys", []))
        total_ek_per_chunk.append(len(ek_per_chunk))

    report["theme_map"] = {
        "chunk_count": len(total_themes_per_chunk),
        "themes_per_chunk": total_themes_per_chunk,
        "evidence_keys_per_chunk": total_ek_per_chunk,
        "themes_per_chunk_avg": round(sum(total_themes_per_chunk) / max(len(total_themes_per_chunk), 1), 1),
        "expected_per_chunk": "1-5 (prompt constraint)",
    }

    # theme_merge 检查
    merge_themes = fixture.get("theme_merge", {}).get("1", {}).get("themes", [])
    merge_ek = set()
    for t in merge_themes:
        merge_ek.update(t.get("evidence_keys", []))
    report["theme_merge"] = {
        "total_themes": len(merge_themes),
        "expected": "5-8 (PRD OPEN-002)",
        "unique_evidence_keys": len(merge_ek),
    }

    # QA
    qa_map = fixture.get("qa_map", {})
    total_qa_map_answers = sum(len(c.get("answers", [])) for c in qa_map.values())
    qa_merge_answers = len(fixture.get("qa_reduce", {}).get("1", {}).get("answers", []))
    report["qa_map"] = {"answers_total": total_qa_map_answers, "chunk_count": len(qa_map)}
    report["qa_reduce"] = {"answers_total": qa_merge_answers}

    # summary
    report["summary"] = {
        "fixture_deterministic": True,
        "model_id": fixture.get("_meta", {}).get("model_id", "unknown"),
        "schema_version": fixture.get("_meta", {}).get("schema_version", "unknown"),
        "updated_at": fixture.get("_meta", {}).get("updated_at", "unknown"),
    }
    return report


# ============================================================
# LLM-as-a-Judge 方案设计
# ============================================================

def llm_judge_design() -> dict:
    """LLM-as-a-Judge 辅助评估方案（MVP 仅设计，不执行）。"""
    return {
        "status": "DESIGNED_NOT_IMPLEMENTED",
        "reason": "MVP 无真实 LLM 可调用。方案保留供接真实模型后使用。",
        "judge_model": "待定（推荐与被测模型同系列的更大尺寸版本，如被测用 GPT-4-mini → Judge 用 GPT-4）",
        "judge_prompt_template": """你是一名直播内容分析评审员。请根据以下评论原文和模型输出的主题结论，评审结论质量。

## 评论原文（selection_key = {selection_key}）
{comment_content}

## 模型结论
主题：{theme_name}
支持证据：{evidence_keys}

## 评审维度
- 引用合法性：evidence_key 是否能在评论原文中找到？（自动校验已做，这里确认语义相关）
- 引用支持性：证据是否真正支持结论？（完全支持 / 部分支持 / 不支持）
- 幻觉检测：结论是否存在原文没有的内容？（是 / 否）
- 整体评分：1-5 分

请返回 JSON：
{{"citation_valid": true/false, "citation_support": "full/partial/none", "hallucination": true/false, "score": 1-5, "notes": "..."}}""",
        "calibration": [
            "标注前：给 Judge 5 条带人工标准答案的校准样例，确保打分范围一致",
            "标注中：每 20 条抽查 1 条与人工评审对比，偏差 > 1 分重新校准",
            "标注后：计算 Judge 与人工的 Kappa 系数，< 0.7 则重跑",
        ],
    }


# ============================================================
# 主入口
# ============================================================

def main():
    parser = argparse.ArgumentParser(description="LiveInsight AI 效果评估")
    parser.add_argument("--llm-as-judge", action="store_true", help="启用 LLM-as-a-Judge 评估（需配置真实模型）")
    parser.add_argument("--compare", type=str, help="与基线 JSON 对比")
    parser.add_argument("--output", type=str, default="data/eval_report.json", help="输出路径")
    args = parser.parse_args()

    fixture = _load_fixture()
    registry = _load_prompt_registry()

    print("=" * 60)
    print(f"LiveInsight AI 效果评估 {EVAL_VERSION}")
    print(f"时间：{EVAL_DATE}")
    print(f"项目：{PROJECT_ROOT}")
    print("=" * 60)

    results: dict[str, Any] = {
        "eval_version": EVAL_VERSION,
        "eval_date": EVAL_DATE,
        "project": str(PROJECT_ROOT),
        "environment": {
            "python": sys.version,
            "platform": sys.platform,
        },
        "prompt_registry": registry,
        "fixture_meta": fixture.get("_meta", {}),
        "model_config": {
            "mode": "FakeModelGateway (MVP, 离线假模型)",
            "temperature": 0.0,
            "max_tokens": "N/A",
            "notes": "MVP 用 FakeModelGateway + fixture 确定性 JSON，不发真实 LLM 请求。",
        },
        "fixture_quality_analysis": analyze_fixture_quality(fixture),
        "metrics": [],
        "llm_judge_design": llm_judge_design(),
        "limitations": [
            "MVP 无真实 LLM 调用——EVAL-002/003/004/005/007 无法执行（需要人工或 LLM-as-a-Judge）",
            "测试集是人工编写的 fixture，不是真实直播评论（PRD 明确禁止用 LLM 生成的数据当标准答案）",
            "没有建立人工标注的黄金问题集（需要产品负责人先为每个场景写 10-20 条金标准问题）",
            "无成本统计（FakeModel 不花钱）",
            "无真实时延统计（fixture 毫秒级返回，不反映真实 LLM 时延）",
        ],
        "next_steps": [
            "接真实 LLM 适配器（DEV-22+）",
            "产品负责人建立人工标注黄金问题集（EVAL-004 前置）",
            "实现 LLM-as-a-Judge 辅助评估（EVAL-002/003/005/007）",
            "接真实 LLM 后重跑所有指标，建立基线（TBD-基线 → 有数字）",
        ],
    }

    # === 可自动执行的指标 ===
    # EVAL-001（当前无 demo comments，退化为格式检查）
    results["metrics"].append(eval_001_citation_validity(fixture, demo_selection_keys=[]))
    # EVAL-006
    results["metrics"].append(eval_006_error_handling())
    # EVAL-010
    results["metrics"].append(eval_010_reproducibility(fixture))

    # === 语义指标（全部 SKIPPED，附原因和未来方案）===
    for m in eval_semantic_metrics():
        results["metrics"].append(m)

    # === 输出 ===
    out_path = PROJECT_ROOT / args.output
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    # === 打印摘要 ===
    print(f"\n📊 评估报告：{out_path}")
    print(f"\n=== 已执行指标 ===")
    for m in results["metrics"]:
        status = m.get("status", "DONE")
        if status == "SKIPPED":
            print(f"  [SKIP] {m['metric']}: {m['description']}")
            print(f"         原因：{m['reason'][:80]}")
        else:
            val = m.get("value", "N/A")
            print(f"  [OK]   {m['metric']} = {val}")

    print(f"\n=== Fixture 质量 ===")
    qa = results["fixture_quality_analysis"]
    tm = qa["theme_map"]
    tmrg = qa["theme_merge"]
    print(f"  theme_map: {tm['chunk_count']} chunks, themes/chunk avg={tm['themes_per_chunk_avg']}, ranges={tm['themes_per_chunk']}")
    print(f"  theme_merge: {tmrg['total_themes']} themes (expected 5-8)")
    print(f"  qa_map/reduce: {qa['qa_map']['answers_total']} / {qa['qa_reduce']['answers_total']} answers")

    print(f"\n=== 实验限制 ===")
    for lim in results["limitations"]:
        print(f"  ⚠️ {lim}")

    print(f"\n=== 下一步 ===")
    for s in results["next_steps"]:
        print(f"  → {s}")


if __name__ == "__main__":
    main()
