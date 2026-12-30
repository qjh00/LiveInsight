"""真实 LLM 端到端评估。

接入 RealModelGateway 后，跑完整 Map-Reduce Pipeline + 收集 EVAL-001~EVAL-010 数据。
必须设 DASHSCOPE_API_KEY 或 MODEL_API_KEY 环境变量——否则自动走 FakeModel。

用法：
  python -B scripts/eval_real_llm.py              # 完整评估（5k 评论 × 5 chunk × 2 路径 + 复现性）
  python -B scripts/eval_real_llm.py --lite       # 轻量评估（1k 评论 × 1 chunk，验证 Schema 合规）
  python -B scripts/eval_real_llm.py --only theme # 只跑 theme 路径
  python -B scripts/eval_real_llm.py --only qa    # 只跑 QA 路径
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from liveinsight.adapters.model_real import RealModelGateway, RealModelConfig
from liveinsight.adapters.prompt_loader import PromptLoader
from liveinsight.config import get_settings
from liveinsight.domain.prompt_assembler import assemble_map_prompt, assemble_reduce_prompt
from liveinsight.domain.model_contract import (
    ThemeMapOutput, ThemeMergeOutput,
    QAMapOutput, QAMergeOutput,
)


# ============================================================
# 构造模拟评论（和 demo 同量级，但数据可控）
# ============================================================

def _make_comments(n: int, chunk_target: int = 1000) -> list[dict]:
    """构造 n 条模拟直播评论。

    评论内容故意多样化（赞美、建议、疑问、重复、短词、emoji），
    让 Map-Reduce 有真东西可以分析。
    """
    templates = [
        "好棒啊主播！{topic}",
        "主播说得对，{topic}",
        "{topic}，学到了",
        "666 {topic}",
        "{topic} 这个知识点讲得清楚",
        "主播语速有点快 {topic}",
        "想问一下 {topic}",
        "主播下次能讲一下 {topic} 吗？",
        "{topic} 我之前一直搞不懂",
        "这个 {topic} 真的有用吗？",
        "{topic} 感觉不太对",
        "主播再讲一遍 {topic} 吧",
        "收藏了 {topic}",
        "{topic} 听起来不错但感觉执行起来难",
        "主播能不能出个视频讲 {topic}",
    ]
    topics = [
        "怎么选品", "怎么找达人", "直播话术",
        "开场技巧", "憋单玩法", "排品逻辑",
        "转化率提升", "粉丝互动", "GMV 拆解",
        "短视频引流", "投流 ROI", "数据复盘",
        "供应链管理", "主播培训", "团队搭建",
    ]

    comments = []
    t0 = int(time.time())
    for i in range(n):
        tpl = templates[i % len(templates)]
        topic = topics[i % len(topics)]
        comments.append({
            "comment_id": f"c{i:06d}",
            "selection_key": f"c{i:06d}",
            "occurred_at": t0 + i * 2,
            "content": tpl.format(topic=topic),
            "user_id": f"u{i % 100:03d}",
        })
    return comments


# ============================================================
# 单次评估（一条路径，一次完整 Pipeline 运行）
# ============================================================

def rollup_usage(call_usages) -> dict | None:
    """DEV-28 REQ-28-02：汇总多次模型调用的 usage（token 用量）。

    全部调用都无 usage → 返回 None（缺省降级，不编造 0 冒充真实计量）。
    """
    total = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    seen = False
    for u in call_usages:
        if isinstance(u, dict):
            seen = True
            for k in total:
                total[k] += int(u.get(k) or 0)
    return total if seen else None

def _run_once(
    gw: RealModelGateway,
    prompt_loader: PromptLoader,
    comments: list[dict],
    path: str,
    *,
    user_question: str | None = None,
    prompt_version: int | None = None,
) -> dict:
    """手动 Map-Reduce 两步 —— 收集 ModelCallResult 原始返回。

    绕过 AnalysisPipeline（ThreadPoolExecutor 子线程 print 被 buffering），
    直接调 ModelGateway.call_structured —— 更灵活收集原始指标。
    """
    from liveinsight.domain.chunking import chunk_plan

    t_wall = time.time()
    n = len(comments)

    # 1. 空快照短路
    if n == 0:
        return {"path": path, "success": False, "error_kind": "RANGE_EMPTY",
                "chunk_count": 0, "wall_ms": 0, "themes": [], "qa_answers": [],
                "usage": None}

    # 2. 分块规划
    plan = chunk_plan(n, target=1000, cap=1200, max_chunks=20)
    chunk_count = plan.chunk_count
    map_calls: list[dict] = []

    # 3. Map 阶段（每块串行，简化）
    for i, (start, end) in enumerate(plan.ranges):
        chunk_no = i + 1
        chunk_comments = comments[start:end]
        selection_keys = [c["selection_key"] for c in chunk_comments]

        if path == "theme":
            entry = prompt_loader.load("theme_map", version=prompt_version)
            template = entry.content
            schema = ThemeMapOutput
            prompt_id = "theme_map"
        elif path == "qa":
            entry = prompt_loader.load("qa_map", version=prompt_version)
            template = entry.content
            schema = QAMapOutput
            prompt_id = "qa_map"
        else:
            raise ValueError(f"unknown path: {path}")

        # 组装 Map prompt
        if path == "theme":
            prompt_text = assemble_map_prompt(
                template=template, chunk_comments=chunk_comments,
                selection_keys_in_chunk=selection_keys,
                snapshot_id="snp_eval", chunk_index=chunk_no, chunk_count=chunk_count,
            )
        else:
            prompt_text = assemble_map_prompt(
                template=template, chunk_comments=chunk_comments,
                selection_keys_in_chunk=selection_keys,
                snapshot_id="snp_eval", chunk_index=chunk_no, chunk_count=chunk_count,
                user_question=user_question or "",
            )

        result = gw.call_structured(
            prompt_text=prompt_text, output_schema=schema,
            chunk_no=str(chunk_no), prompt_id=prompt_id,
        )
        map_calls.append({
            "chunk_no": chunk_no,
            "success": result.success,
            "error_kind": str(result.error_kind) if result.error_kind else None,
            "duration_ms": result.duration_ms,
            "attempts": result.attempts,
            "model_id": result.model_id,
            "parsed_dict": result.parsed.model_dump() if result.parsed else None,
            "usage": result.usage,  # DEV-28 REQ-28-02：token 用量留痕（缺省 None）
        })

        if not result.success:
            print(f"  [DEBUG] Map chunk {chunk_no} FAILED: error_kind={result.error_kind} "
                  f"attempts={result.attempts} duration_ms={result.duration_ms}",
                  flush=True)

        if not result.success:
            # 一块失败 → 不再 Reduce
            return {
                "path": path, "success": False,
                "failed_stage": "map",
                "error_kind": map_calls[-1]["error_kind"],
                "error_detail": f"chunk {chunk_no} Map failed: {result.error_kind}",
                "chunk_count": chunk_count,
                "wall_ms": round((time.time() - t_wall) * 1000),
                "map_call_results": map_calls,
                "themes": [], "qa_answers": [],
                "usage": rollup_usage([c.get("usage") for c in map_calls]),
            }

    # 4. Reduce 阶段
    # map_outputs: list[str] —— 各块 Map 的 JSON 字符串
    map_outputs_list = [
        json.dumps(c["parsed_dict"], ensure_ascii=False, indent=2)
        for c in map_calls if c["parsed_dict"]
    ]

    if path == "theme":
        entry = prompt_loader.load("theme_merge", version=prompt_version)
        reduce_template = entry.content
        reduce_schema = ThemeMergeOutput
        reduce_prompt_id = "theme_merge"
        reduce_prompt = assemble_reduce_prompt(
            template=reduce_template,
            map_outputs=map_outputs_list,
            snapshot_id="snp_eval",
            chunk_count=chunk_count,
        )
    else:  # qa
        entry = prompt_loader.load("qa_reduce", version=prompt_version)
        reduce_template = entry.content
        reduce_schema = QAMergeOutput
        reduce_prompt_id = "qa_reduce"
        reduce_prompt = assemble_reduce_prompt(
            template=reduce_template,
            map_outputs=map_outputs_list,
            snapshot_id="snp_eval",
            chunk_count=chunk_count,
            user_question=user_question or "",
        )

    reduce_result = gw.call_structured(
        prompt_text=reduce_prompt, output_schema=reduce_schema,
        prompt_id=reduce_prompt_id,
    )
    if not reduce_result.success:
        print(f"  [DEBUG] Reduce FAILED: error_kind={reduce_result.error_kind} "
              f"duration_ms={reduce_result.duration_ms}",
              flush=True)

    wall_ms = round((time.time() - t_wall) * 1000)
    all_success = reduce_result.success

    # 5. 提取 themes / answers（用于 EVAL-001 引用合法率）
    themes: list[dict] = []
    qa_answers: list[dict] = []

    if all_success and reduce_result.parsed:
        parsed = reduce_result.parsed
        if hasattr(parsed, "themes"):
            for t in parsed.themes:
                themes.append({
                    "theme_id": t.theme_id,
                    "label": t.label,
                    "summary": t.summary,
                    "evidence_keys": list(t.evidence_keys),
                    "salience": t.salience,
                })
        if hasattr(parsed, "answers"):
            for a in parsed.answers:
                qa_answers.append({
                    "qa_id": getattr(a, "qa_id", "q"),
                    "question": getattr(a, "question", ""),
                    "answer_summary": getattr(a, "answer_summary", ""),
                    "evidence_keys": list(a.evidence_keys),
                    "confidence": getattr(a, "confidence", ""),
                })

    return {
        "path": path,
        "success": all_success,
        "failed_stage": "reduce" if not all_success else None,
        "error_kind": (
            str(reduce_result.error_kind) if not all_success else None
        ),
        "chunk_count": chunk_count,
        "wall_ms": wall_ms,
        "fake": gw.fake,
        "model_id": getattr(gw, "_model_id", "?"),
        "map_call_results": map_calls,
        "reduce_success": reduce_result.success,
        "reduce_duration_ms": reduce_result.duration_ms,
        # DEV-28 REQ-28-02：本次 QA/主题运行的 token 用量汇总（Map+Reduce，含重试）
        "usage": rollup_usage(
            [c.get("usage") for c in map_calls] + [reduce_result.usage]
        ),
        "themes": themes,
        "qa_answers": qa_answers,
    }


# ============================================================
# EVAL-001：引用合法率
# ============================================================

def eval_001_citation_validity(comments: list[dict], run_result: dict) -> dict:
    """所有 evidence_keys 能在 comments.selection_key 里查到的比例。"""
    valid_eks = {c["selection_key"] for c in comments}

    all_eks: list[str] = []
    invalid_eks: list[str] = []

    # theme 路径
    for theme in run_result.get("themes", []):
        for ek in theme.get("evidence_keys", []):
            all_eks.append(ek)
            if ek not in valid_eks:
                invalid_eks.append(ek)

    # QA 路径
    for ans in run_result.get("qa_answers", []):
        for ek in ans.get("evidence_keys", []):
            all_eks.append(ek)
            if ek not in valid_eks:
                invalid_eks.append(ek)

    unique_eks = list(set(all_eks))
    invalid_unique = list(set(invalid_eks))
    validity = (len(unique_eks) - len(invalid_unique)) / max(len(unique_eks), 1)

    return {
        "metric": "EVAL-001_citation_validity",
        "value": round(validity, 4),
        "numerator": len(unique_eks) - len(invalid_unique),
        "denominator": len(unique_eks),
        "invalid_examples": invalid_unique[:10],
        "total_comments_in_snapshot": len(comments),
        "path": run_result["path"],
    }


# ============================================================
# EVAL-006：真实模型故障注入（可选——需要先跑成功再模拟）
# ============================================================

def eval_006_error_distribution(run_results: list[dict]) -> dict:
    """统计 RealModelGateway 在真实调用中的错误类型分布。"""
    kinds: Counter = Counter()
    for r in run_results:
        if not r["success"]:
            kinds[r.get("error_kind") or "UNKNOWN"] += 1

    # 统计每次 ModelCallResult 的 error_kind（内部 map_call_results）
    all_map_calls = []
    for r in run_results:
        all_map_calls.extend(r.get("map_call_results", []))

    map_success = sum(1 for c in all_map_calls if c["success"])
    map_fail = sum(1 for c in all_map_calls if not c["success"])

    return {
        "metric": "EVAL-006_error_distribution",
        "path_counts": Counter(r["path"] for r in run_results),
        "success_count": sum(1 for r in run_results if r["success"]),
        "fail_count": sum(1 for r in run_results if not r["success"]),
        "error_kind_distribution": dict(kinds),
        "map_call_success": map_success,
        "map_call_fail": map_fail,
        "map_call_total": len(all_map_calls),
        "map_call_success_rate": round(map_success / max(len(all_map_calls), 1), 4),
    }


# ============================================================
# EVAL-008 / EVAL-009：真实时延和成本估算
# ============================================================

def eval_008_latency(run_results: list[dict]) -> dict:
    """真实 wall-clock 时延统计。"""
    latencies = [r["wall_ms"] for r in run_results if r["success"]]
    if not latencies:
        return {"metric": "EVAL-008_latency", "note": "无成功运行"}

    all_map_calls = []
    for r in run_results:
        all_map_calls.extend(r.get("map_call_results", []))
    map_latencies = [c["duration_ms"] for c in all_map_calls if c["duration_ms"] > 0]

    return {
        "metric": "EVAL-008_latency",
        "pipeline_wall_ms_per_path": {
            "min": min(latencies),
            "max": max(latencies),
            "avg": round(sum(latencies) / len(latencies)),
            "p50": sorted(latencies)[len(latencies) // 2],
        },
        "map_call_ms_per_chunk": {
            "min": min(map_latencies) if map_latencies else 0,
            "max": max(map_latencies) if map_latencies else 0,
            "avg": round(sum(map_latencies) / max(len(map_latencies), 1)) if map_latencies else 0,
        },
        "sample_size": len(latencies),
    }


# qwen3.7-plus 输入￥0.27/M tokens，输出￥1.1/M tokens
# 粗估：Map 调用输入 ~1000 tokens/chunk + 输出 ~200 tokens；Reduce ~5000 输入 + ~800 输出
def eval_009_cost_estimate(n_comments: int, chunk_count: int, paths: list[str]) -> dict:
    """真实 token 消耗成本估算（基于经验值，非精确）。"""
    map_input_per_chunk = 2000          # 含 comments_block JSONL
    map_output_per_chunk = 400
    reduce_input = chunk_count * map_output_per_chunk + 500  # 合并后
    reduce_output = 800

    total_input = 0
    total_output = 0

    for path in paths:
        total_input += chunk_count * map_input_per_chunk + reduce_input
        total_output += chunk_count * map_output_per_chunk + reduce_output

    # 按 qwen3.7-plus 价格估算
    input_cost = total_input / 1_000_000 * 0.27    # ￥0.27/M tokens
    output_cost = total_output / 1_000_000 * 1.1   # ￥1.1/M tokens
    total_cost = input_cost + output_cost

    return {
        "metric": "EVAL-009_cost_estimate",
        "model": "qwen3.7-plus",
        "pricing_input_rmb_per_m": 0.27,
        "pricing_output_rmb_per_m": 1.1,
        "n_comments": n_comments,
        "chunk_count": chunk_count,
        "paths": paths,
        "estimated_input_tokens": total_input,
        "estimated_output_tokens": total_output,
        "estimated_cost_rmb": round(total_cost, 4),
        "note": "基于经验值估算。实际值取决于 Prompt 长度 + 评论内容 + LLM 输出细节。要精确统计需要在 RealModelGateway 里接入 usage 字段（DashScope 返回里有）。",
    }


# ============================================================
# EVAL-010：复现一致性（temperature=0.0 跑 2 次，对比 evidence_keys Jaccard）
# ============================================================

def eval_010_reproducibility(
    gw: RealModelGateway, prompt_loader: PromptLoader,
    comments: list[dict], path: str,
) -> dict:
    """temperature=0.0 跑 2 次，evidence_keys Jaccard 对比。"""

    def _collect_eks(run_result: dict) -> set[str]:
        eks = set()
        for theme in run_result.get("themes", []):
            eks.update(theme.get("evidence_keys", []))
        for ans in run_result.get("qa_answers", []):
            eks.update(ans.get("evidence_keys", []))
        return eks

    question = "观众最关心哪些话题？主播有哪些优点和不足？" if path == "qa" else None
    r1 = _run_once(gw, prompt_loader, comments, path, user_question=question)
    r2 = _run_once(gw, prompt_loader, comments, path, user_question=question)

    eks1 = _collect_eks(r1)
    eks2 = _collect_eks(r2)

    union = eks1 | eks2
    inter = eks1 & eks2
    jaccard = len(inter) / max(len(union), 1)

    # 主题集合对比
    themes1 = {t["theme_id"] for t in r1.get("themes", [])}
    themes2 = {t["theme_id"] for t in r2.get("themes", [])}
    theme_jaccard = len(themes1 & themes2) / max(len(themes1 | themes2), 1)

    return {
        "metric": "EVAL-010_reproducibility",
        "path": path,
        "temperature": 0.0,
        "runs": 2,
        "evidence_keys_jaccard": round(jaccard, 4),
        "theme_id_jaccard": round(theme_jaccard, 4),
        "evidence_keys_run1": len(eks1),
        "evidence_keys_run2": len(eks2),
        "theme_count_run1": len(themes1),
        "theme_count_run2": len(themes2),
        "run1_success": r1["success"],
        "run2_success": r2["success"],
    }


# ============================================================
# 主入口
# ============================================================

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lite", action="store_true", help="轻量评估（1000 条评论 × 1 chunk）")
    ap.add_argument("--only", choices=["theme", "qa"], help="只跑一条路径")
    args = ap.parse_args()

    # ====== 配置 ======
    n_comments = 1000 if args.lite else 5000
    chunk_target = 1000
    model_name = os.environ.get("MODEL_NAME", "qwen3.7-plus")
    paths_to_run = ["theme", "qa"] if not args.only else [args.only]

    settings = get_settings(PROJECT_ROOT)  # DEV-28：走 get_settings 读项目根 .env（Token Plan 新调用方法）
    cfg = RealModelConfig.from_settings(settings)
    # Reduce 阶段处理 5 块 Map 输出，DashScope 可能超过默认 30s → 加大
    cfg.timeout_seconds = 180.0
    if cfg is None:
        print("❌ 没读到 API Key——请设 DASHSCOPE_API_KEY 或 MODEL_API_KEY")
        print("   注意：当前 pytest 会 FORCE_FAKE=1，需要在终端单独运行本脚本")
        sys.exit(1)

    print("=" * 60)
    print(f"LiveInsight 真实 LLM 端到端评估")
    print(f"  模型: {cfg.model_id}")
    print(f"  端点: {cfg.base_url}")
    print(f"  评论数: {n_comments}")
    print(f"  chunk_target: {chunk_target}")
    print(f"  路径: {paths_to_run}")
    print(f"  温度: {cfg.temperature}")
    print("=" * 60)

    gw = RealModelGateway(cfg)
    prompt_loader = PromptLoader(PROJECT_ROOT)
    comments = _make_comments(n_comments, chunk_target)
    print(f"\n📦 构造 {n_comments} 条模拟评论")

    # ====== 跑所有路径 ======
    all_run_results: list[dict] = []
    for path in paths_to_run:
        print(f"\n🚀 路径 [{path}] 开始...")
        question = "观众最关心哪些话题？主播有哪些优点和不足？" if path == "qa" else None
        r = _run_once(gw, prompt_loader, comments, path, user_question=question)
        all_run_results.append(r)

        status = "✅" if r["success"] else "❌"
        print(f"   {status} success={r['success']} wall_ms={r['wall_ms']:.0f}  "
              f"chunk_count={r['chunk_count']}")
        if not r["success"]:
            print(f"      failed_stage={r.get('failed_stage')}  error_kind={r.get('error_kind')}")
            for mc in r.get("map_call_results", []):
                print(f"      map[{mc['chunk_no']}] success={mc['success']} kind={mc.get('error_kind')}")
        else:
            if path == "theme":
                print(f"      themes={len(r.get('themes', []))}")
            elif path == "qa":
                print(f"      qa_answers={len(r.get('qa_answers', []))}")

    # ====== 计算 EVAL 指标 ======
    report = {
        "eval_version": "v0.1-real-llm",
        "eval_date": time.strftime("%Y-%m-%d %H:%M:%S"),
        "model": cfg.model_id,
        "base_url": cfg.base_url,
        "temperature": cfg.temperature,
        "n_comments": n_comments,
        "chunk_count_expected": (n_comments + chunk_target - 1) // chunk_target,
        "paths_run": paths_to_run,
        "run_results": all_run_results,
        "metrics": [],
    }

    # EVAL-001：引用合法率
    print(f"\n{'='*60}")
    print("📊 EVAL 指标计算")
    print("=" * 60)
    for r in all_run_results:
        m = eval_001_citation_validity(comments, r)
        report["metrics"].append(m)
        print(f"  [EVAL-001] {r['path']}: {m['value']:.4f} "
              f"({m['numerator']}/{m['denominator']}) "
              f"invalid={len(m['invalid_examples'])}")

    # EVAL-006：错误分布
    m6 = eval_006_error_distribution(all_run_results)
    report["metrics"].append(m6)
    print(f"  [EVAL-006] success={m6['success_count']} fail={m6['fail_count']} "
          f"map_call_success_rate={m6['map_call_success_rate']:.4f} "
          f"error_kind_dist={m6['error_kind_distribution']}")

    # EVAL-008：时延
    m8 = eval_008_latency(all_run_results)
    report["metrics"].append(m8)
    print(f"  [EVAL-008] pipeline_avg_wall_ms={m8['pipeline_wall_ms_per_path'].get('avg', 'N/A')} "
          f"map_call_avg_ms={m8['map_call_ms_per_chunk'].get('avg', 'N/A')}")

    # EVAL-009：成本估算
    chunk_count = report["chunk_count_expected"]
    m9 = eval_009_cost_estimate(n_comments, chunk_count, paths_to_run)
    report["metrics"].append(m9)
    print(f"  [EVAL-009] estimated_cost_rmb={m9['estimated_cost_rmb']} "
          f"inputs={m9['estimated_input_tokens']} outputs={m9['estimated_output_tokens']}")

    # EVAL-010：复现一致性（lite 模式不跑——省 token）
    if not args.lite and "theme" in paths_to_run:
        print(f"\n🚀 EVAL-010 复现一致性（temperature=0.0 跑 2 次）...")
        m10 = eval_010_reproducibility(gw, prompt_loader, comments, "theme")
        report["metrics"].append(m10)
        print(f"  [EVAL-010] evidence_keys_jaccard={m10['evidence_keys_jaccard']:.4f} "
              f"theme_id_jaccard={m10['theme_id_jaccard']:.4f} "
              f"runs_success={m10['run1_success']}/{m10['run2_success']}")
    else:
        report["metrics"].append({
            "metric": "EVAL-010_reproducibility",
            "note": "lite 模式跳过，或 paths 不含 theme",
        })

    # ====== 输出 ======
    out = PROJECT_ROOT / "data" / f"real_eval_report_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"\n✅ 真实 LLM 评估完成")
    print(f"📄 报告: {out}")

    # ====== 摘要 ======
    print(f"\n{'='*60}")
    print("📋 评估摘要")
    print("=" * 60)
    success_paths = [r["path"] for r in all_run_results if r["success"]]
    fail_paths = [r["path"] for r in all_run_results if not r["success"]]
    print(f"  成功路径: {success_paths}")
    print(f"  失败路径: {fail_paths}")
    if fail_paths:
        print("  ⚠️ 有失败！具体错误类型见报告")

    # Schema 合规率（map_call_results 里 success=True 即 Schema 校验过了）
    total_map = sum(len(r.get("map_call_results", [])) for r in all_run_results)
    ok_map = sum(1 for r in all_run_results for c in r.get("map_call_results", []) if c["success"])
    print(f"  Map 调用 Schema 合规率: {ok_map}/{total_map} = "
          f"{ok_map/max(total_map,1):.4f}")

    # 引用合法率平均值
    e001_vals = [m["value"] for m in report["metrics"] if m["metric"] == "EVAL-001_citation_validity"]
    print(f"  引用合法率平均值: {sum(e001_vals)/max(len(e001_vals),1):.4f}")


if __name__ == "__main__":
    main()
