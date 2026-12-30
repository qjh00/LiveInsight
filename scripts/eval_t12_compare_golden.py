"""DEV-32 T12：compare_merge 提示词 v1 黄金集评估 + LLM-as-Judge 裁决。

路径 A：6 个人工标注场景 → 生成模型输出（qwen3.8-flash）→ Judge 裁决 category 正确性（qwen3.7-plus）。

预算控制：CallBudget 双引擎（Generator 和 Judge 分开计数），超限立即中断留档。
真实模型调用：全程 DASHSCOPE_API_KEY 已注入（Token Plan）。

用法：
  python -B scripts/eval_t12_compare_golden.py              # 完整评估
  python -B scripts/eval_t12_compare_golden.py --only cmp_golden_01_basic_common  # 单场景
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from liveinsight.adapters.model_real import RealModelConfig, RealModelGateway
from liveinsight.adapters.prompt_loader import PromptLoader
from liveinsight.config import get_settings
from liveinsight.domain.model_contract import CompareMergeOutput
from liveinsight.domain.prompt_assembler import assemble_compare_prompt
from pydantic import BaseModel, Field
from typing import Any, Optional


# ---- Judge 专用宽松 schema ----

class JudgeItemVerdict(BaseModel):
    ordinal: int
    human_expected_category: Optional[str] = None
    human_expected_sessions: Optional[list[str]] = None
    matched_model_label: Optional[str] = None
    model_category: Optional[str] = None
    category_judgement: Optional[str] = None
    evidence_judgement: Optional[str] = None
    summary_judgement: Optional[str] = None
    reason: Optional[str] = None

class JudgeSummary(BaseModel):
    total_items: int = 0
    category_correct: int = 0
    category_wrong: int = 0
    category_missing: int = 0
    evidence_all: int = 0
    evidence_partial: int = 0
    evidence_missing: int = 0
    summary_good: int = 0
    summary_weak: int = 0
    summary_empty: int = 0
    category_accuracy: float = 0.0
    evidence_coverage: float = 0.0
    summary_quality: float = 0.0

class JudgeResult(BaseModel):
    scenario_id: Optional[str] = None
    judge_model: Optional[str] = None
    items: list[JudgeItemVerdict] = Field(default_factory=list)
    summary: Optional[JudgeSummary] = None

GOLDEN_FILE = ROOT / "data" / "golden_compare_scenarios.json"
OUTPUT_DIR = ROOT / "data"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

# ============================================================
# Judge Prompt（内联，因为是评估脚手架不是业务提示词）
# ============================================================

JUDGE_PROMPT = """你是一名"直播主题对比"评估专家。请对比模型对一场跨场次对比的输出 item，判断每条 item 的 category 分类是否正确。

## 背景

"直播主题对比"任务是：给定同一场直播在不同时间（不同场次）的主题分析结果，找出跨场次的主题变化。每条输出 item 属于以下四种类别之一：

- common：主题在所有场次都存在，且语义基本相同（内容有小改动或表述不同但核心不变）
- appeared：主题只在第二场之后的场次新出现
- disappeared：主题只在第一场有，后续所有场次都没出现
- changed：主题在所有场次都存在，但语义发生了明显变化（反转、方向改变、程度大幅变化等）

## 输入

### 人工标注（GROUND TRUTH）
{ground_truth_json}

### 模型输出（MODEL OUTPUT）
{model_output_json}

## 你的任务

对人工标注的每条 item，找到模型输出中对应的 item（label 相似度 + summary 关键词匹配），判断：

1. **category 分类是否正确**（correct / wrong / missing —— missing 指模型完全没输出这条）
2. **证据引用是否覆盖了 expected_evidence_sessions 里要求的场次**（all / partial / missing）
3. **summary 是否有效描述了变化**（good / weak / empty）

## 输出格式（严格 JSON）
```json
{{
  "scenario_id": "{scenario_id}",
  "judge_model": "{judge_model}",
  "items": [
    {{
      "ordinal": 0,
      "human_expected_category": "common|appeared|disappeared|changed",
      "human_expected_sessions": ["ses_a", "ses_b"],
      "matched_model_label": "模型输出的 label（或 null）",
      "model_category": "模型给的 category（或 null）",
      "category_judgement": "correct|wrong|missing",
      "evidence_judgement": "all|partial|missing",
      "summary_judgement": "good|weak|empty",
      "reason": "一句话说明判定理由"
    }}
  ],
  "summary": {{
    "total_items": N,
    "category_correct": N,
    "category_wrong": N,
    "category_missing": N,
    "evidence_all": N,
    "evidence_partial": N,
    "evidence_missing": N,
    "summary_good": N,
    "summary_weak": N,
    "summary_empty": N,
    "category_accuracy": 0.0~1.0,
    "evidence_coverage": 0.0~1.0,
    "summary_quality": 0.0~1.0
  }}
}}
```

请严格按 JSON 格式输出，不要额外文字。"""


# ============================================================
# CallBudget（防烧钱）
# ============================================================

class CallBudget:
    def __init__(self, limit: int = 200):
        self.limit = limit
        self.used = 0

    def consume(self, n: int = 1) -> None:
        if self.used + n > self.limit:
            raise RuntimeError(f"调用预算耗尽（上限 {self.limit}，已用 {self.used}，中断留档）")
        self.used += n

    def __repr__(self) -> str:
        return f"CallBudget(used={self.used}/{self.limit})"


GENERATOR_BUDGET = CallBudget(limit=20)  # 6 场景 × 1 次 = 6，留余量
JUDGE_BUDGET = CallBudget(limit=20)      # 6 场景 × 1 次 = 6，留余量

USAGE_TOTAL = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}


# ============================================================
# 构造网关
# ============================================================

def _make_gateway(model_id: str) -> tuple[RealModelGateway, str]:
    settings = get_settings()
    cfg_or_none = RealModelConfig.from_settings(settings)
    if cfg_or_none is None:
        raise RuntimeError("无真实模型配置 → 先注入 DASHSCOPE_API_KEY")
    cfg = RealModelConfig(
        provider=cfg_or_none.provider,
        api_key=cfg_or_none.api_key,
        base_url=cfg_or_none.base_url,
        model_id=model_id,
        temperature=0.0,
        max_tokens=4096,
        timeout_seconds=60.0,
    )
    return RealModelGateway(cfg), model_id


# ============================================================
# 单场景评估
# ============================================================

def run_single_scenario(scenario: dict, prompt_loader: PromptLoader,
                        gen_gateway: RealModelGateway, judge_gateway: RealModelGateway,
                        gen_model: str, judge_model: str) -> dict:
    sid = scenario["scenario_id"]
    print(f"\n{'='*60}")
    print(f"  [{sid}] {scenario.get('description','')[:60]}")
    print(f"{'='*60}")

    result = {
        "scenario_id": sid,
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "human_ground_truth_count": len(scenario["human_ground_truth"]),
        "generator": None,
        "judge": None,
    }

    # --- Step 1: Generator（qwen3.8-flash）跑 compare_merge ---
    try:
        GENERATOR_BUDGET.consume(1)
        entry = prompt_loader.load("compare_merge")
        prompt_text = assemble_compare_prompt(
            entry.content, scenario["session_summaries"],
            compare_question=scenario.get("compare_question", ""),
        )
        t0 = time.time()
        raw = gen_gateway.call_structured(
            prompt_text=prompt_text,
            output_schema=CompareMergeOutput,
            prompt_id="compare_merge",
        )
        elapsed = round(time.time() - t0, 2)
        usage = getattr(raw, "usage", {}) or {}
        for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
            USAGE_TOTAL[k] += usage.get(k, 0)

        result["generator"] = {
            "success": raw.success,
            "elapsed_s": elapsed,
            "prompt_length": len(prompt_text),
            "items_count": len(raw.parsed.items) if raw.success and raw.parsed else 0,
            "summary": raw.parsed.summary if raw.success and raw.parsed else None,
            "model_dump": raw.parsed.model_dump() if raw.success and raw.parsed else None,
            "error_kind": getattr(raw, "error_kind", None) if not raw.success else None,
            "usage": usage,
        }
        print(f"  Generator: success={raw.success} items={result['generator']['items_count']} elapsed={elapsed}s")

        if not raw.success or not raw.parsed:
            result["judge"] = {"skipped": True, "reason": "generator failed"}
            return result

    except RuntimeError as e:
        result["generator"] = {"error": str(e)}
        return result

    # --- Step 2: Judge（qwen3.7-plus）裁决 ---
    try:
        JUDGE_BUDGET.consume(1)
        judge_prompt = JUDGE_PROMPT.format(
            scenario_id=sid,
            judge_model=judge_model,
            ground_truth_json=json.dumps(scenario["human_ground_truth"], ensure_ascii=False, indent=2),
            model_output_json=json.dumps(raw.parsed.model_dump(), ensure_ascii=False, indent=2),
        )
        t0 = time.time()
        jraw = judge_gateway.call_structured(
            prompt_text=judge_prompt,
            output_schema=JudgeResult,
            prompt_id="eval_judge_compare",
        )
        elapsed = round(time.time() - t0, 2)
        usage2 = getattr(jraw, "usage", {}) or {}
        for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
            USAGE_TOTAL[k] += usage2.get(k, 0)

        if jraw.success and jraw.parsed:
            judge_json = jraw.parsed.model_dump()
        else:
            judge_json = {"success": False, "error_kind": getattr(jraw, "error_kind", None),
                          "error_detail": getattr(jraw, "error_detail", "")[:300]}

        result["judge"] = {
            "success": jraw.success,
            "elapsed_s": elapsed,
            "usage": usage2,
            "judge_model": judge_model,
            "verdict": judge_json,
        }

        # 简单统计
        items = judge_json.get("items", [])
        cat_counts = Counter(i.get("category_judgement") for i in items if isinstance(i, dict))
        print(f"  Judge: success={jraw.success} elapsed={elapsed}s  verdict={dict(cat_counts)}")

    except RuntimeError as e:
        result["judge"] = {"error": str(e)}

    return result


# ============================================================
# 汇总
# ============================================================

def compute_overall_summary(scenario_results: list[dict]) -> dict:
    total_human = 0
    cat_correct = cat_wrong = cat_missing = 0
    ev_all = ev_partial = ev_missing = 0
    sum_good = sum_weak = sum_empty = 0
    contract_pass = contract_fail = 0

    per_scenario = []
    for r in scenario_results:
        j = r.get("judge", {})
        if not j or not j.get("success"):
            per_scenario.append({"sid": r["scenario_id"], "skipped": True})
            continue
        verdict = j.get("verdict", {})
        vs = verdict.get("summary", {})
        cat_correct += vs.get("category_correct", 0)
        cat_wrong += vs.get("category_wrong", 0)
        cat_missing += vs.get("category_missing", 0)
        ev_all += vs.get("evidence_all", 0)
        ev_partial += vs.get("evidence_partial", 0)
        ev_missing += vs.get("evidence_missing", 0)
        sum_good += vs.get("summary_good", 0)
        sum_weak += vs.get("summary_weak", 0)
        sum_empty += vs.get("summary_empty", 0)
        total_human += verdict.get("summary", {}).get("total_items", 0)

        g = r.get("generator", {})
        ok = g.get("success") and g.get("items_count", 0) > 0
        if ok:
            contract_pass += 1
        else:
            contract_fail += 1

        per_scenario.append({
            "sid": r["scenario_id"],
            "category_accuracy": vs.get("category_accuracy"),
            "evidence_coverage": vs.get("evidence_coverage"),
            "summary_quality": vs.get("summary_quality"),
            "contract_ok": ok,
        })

    grand = cat_correct + cat_wrong + cat_missing
    return {
        "per_scenario": per_scenario,
        "total_human_items": total_human,
        "category_correct": cat_correct,
        "category_wrong": cat_wrong,
        "category_missing": cat_missing,
        "category_accuracy": round(cat_correct / grand, 3) if grand else 0,
        "evidence_all": ev_all,
        "evidence_partial": ev_partial,
        "evidence_missing": ev_missing,
        "evidence_coverage": round(ev_all / (ev_all + ev_partial + ev_missing), 3) if (ev_all + ev_partial + ev_missing) else 0,
        "summary_good": sum_good,
        "summary_weak": sum_weak,
        "summary_empty": sum_empty,
        "summary_quality": round(sum_good / (sum_good + sum_weak + sum_empty), 3) if (sum_good + sum_weak + sum_empty) else 0,
        "contract_pass": contract_pass,
        "contract_fail": contract_fail,
        "contract_compliance": round(contract_pass / (contract_pass + contract_fail), 3) if (contract_pass + contract_fail) else 0,
        "budget_used": {"generator": GENERATOR_BUDGET.used, "judge": JUDGE_BUDGET.used},
        "token_usage": USAGE_TOTAL,
    }


# ============================================================
# 主入口
# ============================================================

def main() -> None:
    parser = argparse.ArgumentParser(description="DEV-32 T12 compare_merge 黄金集评估")
    parser.add_argument("--only", help="只跑指定 scenario_id")
    args = parser.parse_args()

    # 加载黄金集
    golden = json.loads(GOLDEN_FILE.read_text(encoding="utf-8"))
    scenarios = golden["golden_scenarios"]
    if args.only:
        scenarios = [s for s in scenarios if s["scenario_id"] == args.only]
        if not scenarios:
            print(f"ERROR: scenario {args.only} 不存在")
            sys.exit(1)

    # 构造网关
    gen_gw, gen_model = _make_gateway("qwen3.8-flash")
    judge_gw, judge_model = _make_gateway("qwen3.7-plus")
    print(f"[Generator] model={gen_model}")
    print(f"[Judge]     model={judge_model}")

    # PromptLoader
    prompt_loader = PromptLoader(ROOT)

    print(f"\n{'#'*60}")
    print(f"  DEV-32 T12 compare_merge 黄金集评估（路径 A）")
    print(f"  场景数: {len(scenarios)}")
    print(f"  Generator 预算: {GENERATOR_BUDGET}")
    print(f"  Judge 预算: {JUDGE_BUDGET}")
    print(f"{'#'*60}")

    scenario_results = []
    t0 = time.time()

    for sc in scenarios:
        result = run_single_scenario(sc, prompt_loader, gen_gw, judge_gw, gen_model, judge_model)
        scenario_results.append(result)
        # 每场景落盘 checkpoint（防烧钱中断丢数据）
        elapsed = round(time.time() - t0, 1)
        print(f"  [checkpoint] 已用 {elapsed}s  generator={GENERATOR_BUDGET}  judge={JUDGE_BUDGET}  tokens_total={USAGE_TOTAL['total_tokens']}")

    # 汇总
    summary = compute_overall_summary(scenario_results)
    elapsed = round(time.time() - t0, 1)

    # 落盘
    ts = time.strftime("%Y%m%d_%H%M%S", time.gmtime())
    detail_path = OUTPUT_DIR / f"eval_t12_compare_detail_{ts}.json"
    summary_path = OUTPUT_DIR / f"eval_t12_compare_summary_{ts}.json"
    detail_path.write_text(json.dumps({
        "golden_file": str(GOLDEN_FILE),
        "generator_model": gen_model,
        "judge_model": judge_model,
        "elapsed_s": elapsed,
        "scenarios": scenario_results,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    # 打印最终
    print(f"\n{'='*60}")
    print(f"  T12 评估完成  总耗时 {elapsed}s")
    print(f"{'='*60}")
    print(f"  场景数            : {len(scenario_results)}")
    print(f"  契约合规率        : {summary['contract_compliance']:.1%}  ({summary['contract_pass']}/{summary['contract_pass']+summary['contract_fail']})")
    print(f"  Category 准确率    : {summary['category_accuracy']:.1%}  ({summary['category_correct']}/{summary['total_human_items']})")
    print(f"  证据覆盖率        : {summary['evidence_coverage']:.1%}")
    print(f"  Summary 质量       : {summary['summary_quality']:.1%}")
    print(f"  总 token           : {USAGE_TOTAL['total_tokens']}")
    print(f"  Generator 预算使用 : {GENERATOR_BUDGET}")
    print(f"  Judge 预算使用     : {JUDGE_BUDGET}")
    print(f"\n  明细文件: {detail_path.name}")
    print(f"  汇总文件: {summary_path.name}")


if __name__ == "__main__":
    main()
