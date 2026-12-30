r"""EVAL-004 主题覆盖率评估脚本。

方案：
  1. 加载黄金问题集（data/golden_questions.json）
  2. 加载指定品类的真实 CSV 评论
  3. 真实 LLM 跑 Map-Reduce → 得到 themes（含 evidence_keys）
  4. 计算黄金集关键评论 msg_id 被模型 evidence_keys 覆盖的比例
  5. 额外：LLM-as-a-Judge 评判模型主题 vs 黄金集期望主题

用法：
  .\.venv\Scripts\python.exe -B scripts/eval_004_theme_coverage.py --category 女装
  .\.venv\Scripts\python.exe -B scripts/eval_004_theme_coverage.py --all  # 5 品类全跑
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))  # DEV-28：复用 eval_real_llm.rollup_usage

from liveinsight.adapters.model_real import RealModelConfig, RealModelGateway  # noqa: E402
from liveinsight.adapters.prompt_loader import PromptLoader  # noqa: E402
from liveinsight.config import get_settings  # noqa: E402
from liveinsight.domain.prompt_assembler import assemble_map_prompt, assemble_reduce_prompt  # noqa: E402
from liveinsight.domain.model_contract import ThemeMapOutput, ThemeMergeOutput  # noqa: E402
from eval_real_llm import rollup_usage  # noqa: E402 — DEV-28 REQ-28-02：usage 留痕汇总


CSV_DIR = ROOT / "评论模拟数据" / "电商直播20种类型_100000条模拟评论"
GOLDEN_FILE = ROOT / "data" / "golden_questions.json"
REPORT_DIR = ROOT / "data"


CATEGORY_CSV_MAP = {
    "女装": "01_女装_5000条评论.csv",
    "食品零食": "05_食品零食_5000条评论.csv",
    "美妆护肤": "08_美妆护肤_5000条评论.csv",
    "数码电子": "16_数码电子_5000条评论.csv",
    "家用电器": "17_家用电器_5000条评论.csv",
}


def load_csv_comments(csv_path: Path) -> list[dict]:
    """读真实 CSV → 项目内部 comments 格式。"""
    out = []
    with open(csv_path, encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            out.append({
                "comment_id": row["msg_id"],
                "selection_key": row["msg_id"],
                "occurred_at": int(row.get("server_ts") or row.get("recv_at") or time.time()),
                "content": row["content"],
                "user_id": row.get("user_id", ""),
            })
    return out


def load_golden() -> dict:
    return json.loads(GOLDEN_FILE.read_text(encoding="utf-8"))


def run_theme_analysis(
    gw: RealModelGateway,
    prompt_loader: PromptLoader,
    comments: list[dict],
    *,
    snapshot_id: str = "snp_eval004",
    prompt_version: int | None = None,
) -> dict:
    """手动 Map-Reduce（同 eval_real_llm.py）。

    prompt_version: 显式指定提示词版本（A/B 对比用）；None = active。
    """
    from liveinsight.domain.chunking import chunk_plan

    plan = chunk_plan(len(comments), target=1000, cap=1200, max_chunks=20)
    chunk_count = plan.chunk_count
    map_results = []
    call_usages: list = []  # DEV-28 REQ-28-02：usage 留痕（对账）

    # Map
    for i, (start, end) in enumerate(plan.ranges):
        chunk_no = i + 1
        chunk = comments[start:end]
        sel_keys = [c["selection_key"] for c in chunk]
        entry = prompt_loader.load("theme_map", version=prompt_version)
        prompt_text = assemble_map_prompt(
            template=entry.content, chunk_comments=chunk,
            selection_keys_in_chunk=sel_keys,
            snapshot_id=snapshot_id, chunk_index=chunk_no, chunk_count=chunk_count,
        )
        result = gw.call_structured(
            prompt_text=prompt_text, output_schema=ThemeMapOutput,
            chunk_no=str(chunk_no), prompt_id="theme_map",
        )
        call_usages.append(result.usage)
        if not result.success:
            return {"success": False, "failed_stage": "map",
                    "error_kind": str(result.error_kind), "chunk_no": chunk_no,
                    "usage": rollup_usage(call_usages)}
        map_results.append(result.parsed)

    # Reduce
    entry = prompt_loader.load("theme_merge", version=prompt_version)
    map_outputs_list = [json.dumps(m.model_dump(), ensure_ascii=False, indent=2)
                        for m in map_results if m]
    reduce_prompt = assemble_reduce_prompt(
        template=entry.content, map_outputs=map_outputs_list,
        snapshot_id=snapshot_id, chunk_count=chunk_count,
    )
    reduce_result = gw.call_structured(
        prompt_text=reduce_prompt, output_schema=ThemeMergeOutput,
        prompt_id="theme_merge",
    )
    call_usages.append(reduce_result.usage)
    if not reduce_result.success:
        return {"success": False, "failed_stage": "reduce",
                "error_kind": str(reduce_result.error_kind),
                "usage": rollup_usage(call_usages)}

    return {"success": True, "themes": reduce_result.parsed.themes,
            "usage": rollup_usage(call_usages)}


def llm_judge_topic_coverage(
    gw: RealModelGateway,
    golden_cat: dict,
    model_themes: list,
) -> dict:
    """一次 LLM 调用判断：黄金集 20 个问题是否被模型宏观主题覆盖。"""

    # 构造 Judge prompt
    model_theme_text = "\n".join(
        f"- {t.label}（evidence: {', '.join(t.evidence_keys[:3])}...）"
        for t in model_themes
    )

    questions_text = "\n".join(
        f"{q['qid']}. 【{q['key_comments'][0]['theme_tag']}】{q['question']}"
        for q in golden_cat["questions"]
    )

    judge_prompt = f"""你是一个电商直播评论分析评估专家。

模型对【{golden_cat['category']}直播】评论做了主题归纳，归纳出以下宏观主题：
{model_theme_text}

产品团队写了 20 个"黄金问题"（每个问题代表一类观众的真实关注维度）：
{questions_text}

请判断：这 20 个黄金问题是否被模型归纳的宏观主题**语义覆盖**？

判断标准：
- "覆盖"=模型某个主题能回答或解释这个黄金问题——即使模型主题是更宏观的归纳
- "不覆盖"=黄金问题涉及的维度/关切，模型所有主题都没有触达

输出严格 JSON：
```json
{{
  "category": "{golden_cat['category']}",
  "total_questions": 20,
  "covered_count": N,
  "coverage_rate": 0.XX,
  "judgements": [
    {{"qid": "女装-01", "covered": true/false, "covering_theme": "tX | 主题标签", "reason": "10字内理由"}},
    ...20 条
  ]
}}
```"""

    from liveinsight.domain.model_contract import ModelCallResult
    import httpx

    # 直接调 HTTP 拿 JSON
    import json as _json
    url = gw._base_url if hasattr(gw, "_base_url") else None

    # 用 gw.call_structured 但输出 Schema 是宽松的 dict
    # 直接用 httpx
    cfg = gw._cfg
    url = cfg.base_url
    headers = {"Authorization": f"Bearer {cfg.api_key}", "Content-Type": "application/json"}
    payload = {
        "model": cfg.model_id,
        "temperature": 0.0,
        "messages": [
            {"role": "system", "content": "你是评估专家。输出严格 JSON，不要多余文字。"},
            {"role": "user", "content": judge_prompt},
        ],
        "response_format": {"type": "json_object"},
    }
    # 超时/限流重试（DEV-26：ReadTimeout 曾致整轮丢失）
    for attempt in range(3):
        try:
            with httpx.Client(timeout=cfg.timeout_seconds) as client:
                resp = client.post(url, headers=headers, json=payload)
                if resp.status_code != 200:
                    if attempt < 2:
                        time.sleep(60)
                        continue
                    return {"success": False, "error": f"HTTP {resp.status_code}: {resp.text[:200]}"}
                data = resp.json()
                content = data["choices"][0]["message"]["content"]
                # 清理可能的 markdown fence
                content = content.strip()
                if content.startswith("```"):
                    lines = content.split("\n")
                    content = "\n".join(lines[1:-1])
                judge_result = _json.loads(content)
                return {"success": True, "judge": judge_result,
                        "usage": data.get("usage")}  # DEV-28：usage 留痕
        except Exception as e:
            if attempt < 2:
                print(f"   ⚠️ Judge 调用异常（{type(e).__name__}），60s 后重试...", flush=True)
                time.sleep(60)
                continue
            return {"success": False, "error": f"{type(e).__name__}: {e}"}
    return {"success": False, "error": "judge retries exhausted"}


def build_topic_judgements(themes_detail: list, judge_judgements: list | None) -> list[dict]:
    """DEV-28 REQ-28-02 ③：主题逐主题判定明细。

    按模型主题聚合 Judge 的黄金问题覆盖判定行（covering_theme "tX | 标签" 归组），
    供退化定位（如数码电子 E003/E005）看"哪些主题覆盖差"。
    judge_judgements 缺失 → 逐主题判定行降级空列表，不崩。
    """
    js = judge_judgements if isinstance(judge_judgements, list) else []
    rows: list[dict] = []
    for t in themes_detail or []:
        tid = str(t.get("theme_id", ""))
        mine = [j for j in js
                if str(j.get("covering_theme", "")).split("|")[0].strip() == tid]
        rows.append({
            "theme_id": t.get("theme_id"),
            "label": t.get("label", ""),
            "covered_count": sum(1 for j in mine if j.get("covered")),
            "judgements": [
                {"qid": j.get("qid"), "covered": j.get("covered"), "reason": j.get("reason")}
                for j in mine
            ],
        })
    return rows


def compute_topic_coverage(
    model_themes: list, golden_cat: dict, csv_comments: list[dict],
) -> dict:
    """两层覆盖率：主题级（语义）+ 证据级（msg_id 交集）。"""
    csv_ids = {c["selection_key"] for c in csv_comments}

    # 模型主题 → evidence_keys 合集
    all_model_eks: set[str] = set()
    for t in model_themes:
        all_model_eks.update(t.evidence_keys)

    # 黄金集标注的所有 msg_id
    all_golden_msg_ids: set[str] = set()
    all_golden_valid: set[str] = set()
    for q in golden_cat["questions"]:
        q_ids = {kc["msg_id"] for kc in q["key_comments"]}
        all_golden_msg_ids.update(q_ids)
        all_golden_valid.update(q_ids & csv_ids)

    covered_eks = all_golden_valid & all_model_eks
    evidence_coverage_rate = len(covered_eks) / len(all_golden_valid) if all_golden_valid else 0.0

    return {
        "golden_msg_ids_total_unique": len(all_golden_msg_ids),
        "golden_msg_ids_in_csv": len(all_golden_valid),
        "model_evidence_keys_total": len(all_model_eks),
        "evidence_keys_in_csv": len(all_model_eks & csv_ids),
        "golden_ids_covered_by_model": len(covered_eks),
        "evidence_coverage_rate": round(evidence_coverage_rate, 4),
        "model_themes": [
            {"theme_id": t.theme_id, "label": t.label,
             "summary": t.summary,
             "evidence_keys": list(t.evidence_keys),
             "salience": t.salience,
             "evidence_key_count": len(t.evidence_keys)}
            for t in model_themes
        ],
    }


def run_category(cat_name: str, gw: RealModelGateway, prompt_loader: PromptLoader,
                 golden: dict, settings: Settings, prompt_version: int | None = None) -> dict:
    print(f"\n{'='*60}")
    print(f"EVAL-004 品类 [{cat_name}]")
    print(f"{'='*60}")

    # 找 CSV
    csv_file = CATEGORY_CSV_MAP.get(cat_name)
    if not csv_file:
        return {"category": cat_name, "success": False, "error": "未知品类"}
    csv_path = CSV_DIR / csv_file
    if not csv_path.exists():
        return {"category": cat_name, "success": False, "error": f"CSV 不存在: {csv_path}"}

    # 找黄金集
    golden_cat = next((c for c in golden["categories"] if c["category"] == cat_name), None)
    if not golden_cat:
        return {"category": cat_name, "success": False, "error": "黄金集无此品类"}

    # 加载评论
    print(f"📄 加载 CSV: {csv_file}")
    comments = load_csv_comments(csv_path)
    print(f"   评论数: {len(comments)}")

    # 黄金集统计
    total_qs = len(golden_cat["questions"])
    total_kcs = sum(len(q["key_comments"]) for q in golden_cat["questions"])
    print(f"📋 黄金集: {total_qs} 题, {total_kcs} 条关键评论标注")

    # 跑 Map-Reduce
    t0 = time.time()
    print(f"\n🚀 真实 LLM Map-Reduce...")
    result = run_theme_analysis(
        gw, prompt_loader, comments, snapshot_id=f"snp_eval004_{cat_name}",
        prompt_version=prompt_version,
    )
    wall_s = time.time() - t0

    if not result["success"]:
        print(f"   ❌ Map-Reduce 失败: {result.get('error_kind')}")
        return {"category": cat_name, "success": False,
                "error": f"{result.get('failed_stage')}: {result.get('error_kind')}",
                "wall_ms": round(wall_s * 1000)}

    print(f"   ✅ Map-Reduce 成功: {len(result['themes'])} 个主题, wall={wall_s:.1f}s")
    for t in result["themes"]:
        print(f"      {t.theme_id} | {t.label[:30]} | eks={len(t.evidence_keys)}")

    # LLM-as-a-Judge 判断主题覆盖
    print(f"\n🔍 LLM-as-a-Judge 主题覆盖判断...")
    t1 = time.time()
    judge_r = llm_judge_topic_coverage(gw, golden_cat, result["themes"])
    judge_wall = (time.time() - t1) * 1000

    if not judge_r["success"]:
        print(f"   ⚠️ Judge 失败: {judge_r.get('error')}")
        judge_result = None
    else:
        jr = judge_r["judge"]
        judge_result = jr
        print(f"   ✅ Judge 完成 ({judge_wall:.0f}ms)")
        print(f"   黄金问题覆盖: {jr.get('covered_count', '?')}/{jr.get('total_questions', 20)} = {jr.get('coverage_rate', 0):.2%}")

    # 证据密度（保留）
    cov = compute_topic_coverage(result["themes"], golden_cat, comments)
    print(f"\n📊 EVAL-004 主题覆盖率（两层指标）")
    print(f"{'─'*40}")
    print(f"🔹 第一层【LLM-as-a-Judge 主题级覆盖率】EVAL-004 主指标")
    if judge_result:
        print(f"   🎯 Judge 判定覆盖率: {judge_result.get('coverage_rate', 0):.2%}")
        covered = [j for j in judge_result.get("judgements", []) if j.get("covered")]
        uncovered = [j for j in judge_result.get("judgements", []) if not j.get("covered")]
        if uncovered:
            print(f"   ⚠️ Judge 判定未覆盖:")
            for j in uncovered[:5]:
                print(f"      {j['qid']}: {j.get('reason', '')}")
    print(f"{'─'*40}")
    print(f"🔹 第二层【证据密度比】参考指标")
    print(f"   📎 模型 evidence_keys 覆盖黄金集 msg_id: {cov['golden_ids_covered_by_model']}/{cov['golden_msg_ids_in_csv']} = {cov['evidence_coverage_rate']:.2%}")

    themes_detail = [
        {"theme_id": t.theme_id, "label": t.label,
         "summary": t.summary,
         "evidence_keys": list(t.evidence_keys),
         "salience": t.salience}
        for t in result["themes"]
    ]
    return {
        "category": cat_name,
        "success": True,
        "wall_ms": round(wall_s * 1000),
        "theme_count": len(result["themes"]),
        "themes_detail": themes_detail,
        # DEV-28 REQ-28-02 ③：主题逐主题判定明细（Judge 覆盖判定按主题归组）
        "topic_judgements": build_topic_judgements(
            themes_detail, (judge_result or {}).get("judgements")),
        "coverage": cov,
        "judge_result": judge_result,
        "judge_wall_ms": round(judge_wall),
        # DEV-28 REQ-28-02：usage 留痕（主题生成 Map+Reduce / 覆盖 Judge 分开记，缺省 None）
        "usage": result.get("usage"),
        "judge_usage": (judge_r or {}).get("usage"),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--category", help="指定品类（女装/食品零食/美妆护肤/数码电子/家用电器）")
    parser.add_argument("--all", action="store_true", help="跑全 5 品类")
    parser.add_argument("--prompt-version", type=int, default=None,
                        help="显式指定提示词版本（A/B 对比用，如 3 / 4）；不传 = active")
    args = parser.parse_args()

    if not args.category and not args.all:
        parser.print_help()
        return

    settings = get_settings(ROOT)  # DEV-28：走 get_settings 读项目根 .env（Token Plan 新调用方法）
    cfg = RealModelConfig.from_settings(settings)
    cfg.timeout_seconds = 180.0
    gw = RealModelGateway(cfg)
    prompt_loader = PromptLoader(ROOT)
    golden = load_golden()

    cats_to_run = (
        list(CATEGORY_CSV_MAP.keys()) if args.all else [args.category]
    )

    t_all = time.time()
    all_results = []
    for cat in cats_to_run:
        r = run_category(cat, gw, prompt_loader, golden, settings, prompt_version=args.prompt_version)
        all_results.append(r)

    # 汇总
    total_wall = time.time() - t_all
    tm_entry = prompt_loader.load("theme_map", version=args.prompt_version)
    tmg_entry = prompt_loader.load("theme_merge", version=args.prompt_version)
    report = {
        "eval": "EVAL-004",
        "metric": "主题覆盖率（evidence_key 覆盖黄金集关键评论）",
        "model": cfg.model_id,
        "prompt": {
            "theme_map": {"version": tm_entry.version, "sha256": tm_entry.sha256, "file": tm_entry.file},
            "theme_merge": {"version": tmg_entry.version, "sha256": tmg_entry.sha256, "file": tmg_entry.file},
        },
        "data_version": golden.get("data_version") or golden.get("version", "unspecified"),
        "categories_run": cats_to_run,
        "wall_ms_total": round(total_wall * 1000),
        "results": all_results,
    }

    # 总体汇总
    succ = [r for r in all_results if r.get("success")]
    fail = [r for r in all_results if not r.get("success")]
    if succ:
        # 主题级覆盖率从 judge_result 取
        judge_rates = [r["judge_result"]["coverage_rate"]
                       for r in succ if r.get("judge_result")]
        evi_rates = [r["coverage"]["evidence_coverage_rate"] for r in succ]
        avg_topic = sum(judge_rates) / len(judge_rates) if judge_rates else 0.0
        avg_evi = sum(evi_rates) / len(evi_rates) if evi_rates else 0.0

        print(f"\n{'='*60}")
        print(f"📋 EVAL-004 汇总（LLM-as-a-Judge）")
        print(f"{'='*60}")
        print(f"成功/总: {len(succ)}/{len(all_results)}")
        print(f"🎯 平均主题级覆盖率: {avg_topic:.2%}")
        print(f"📎 平均证据密度比: {avg_evi:.2%}")
        for r in succ:
            jrate = r["judge_result"]["coverage_rate"] if r.get("judge_result") else 0
            uncovered = ""
            if r.get("judge_result"):
                us = [j for j in r["judge_result"].get("judgements", []) if not j.get("covered")]
                if us:
                    uncovered = f"（未覆盖: {', '.join(j['qid'] for j in us[:3])}）"
            print(f"   {r['category']}: 主题覆盖 {jrate:.2%} | 证据密度 {r['coverage']['evidence_coverage_rate']:.2%} {uncovered}")
    if fail:
        print(f"\n❌ 失败: {[r['category'] for r in fail]}")

    # 存报告
    ts = time.strftime("%Y%m%d_%H%M%S")
    out = REPORT_DIR / f"eval_004_report_{ts}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n📄 报告: {out}")


if __name__ == "__main__":
    main()
