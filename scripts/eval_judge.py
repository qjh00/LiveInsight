"""DEV-25 EVAL-002/003/005 — LLM-as-a-Judge 语义评估。

EVAL-002 引用支持率：evidence_text 是否真的支持主题
EVAL-003 结论支持率：主题 summary 是否被 evidence_keys 支撑
EVAL-005 幻觉率：模型是否编造了证据里没有的内容

数据来源：eval_004_theme_coverage.py 生成的报告（含真实 LLM 主题输出）。
Judge 模型：qwen3.7-plus、temperature=0.0

用法：
  python -B scripts/eval_judge.py --report data/eval_004_report_20261208_234409.json
  python -B scripts/eval_judge.py --report data/eval_004_report_20261208_234409.json --category 女装
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from liveinsight.adapters.model_real import RealModelConfig, RealModelGateway
from liveinsight.config import get_settings

LOG_FILE = ROOT / "eval_judge.log"

def log(msg=""):
    print(msg, flush=True)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(msg + "\n")


CSV_DIR = ROOT / "评论模拟数据" / "电商直播20种类型_100000条模拟评论"
CATEGORY_FILE_MAP = {
    "女装": "01_女装_5000条评论.csv",
    "食品零食": "05_食品零食_5000条评论.csv",
    "美妆护肤": "08_美妆护肤_5000条评论.csv",
    "数码电子": "16_数码电子_5000条评论.csv",
    "家用电器": "17_家用电器_5000条评论.csv",
}


# ============================================================
# DEV-27 T5：调用预算 + 输入完整性校验（规格 §8.4）
# ============================================================

REQUIRED_CATEGORIES = tuple(CATEGORY_FILE_MAP.keys())


class BudgetExceeded(Exception):
    """单轮评估调用次数达到上限（§8.4.2）。"""


class CallBudget:
    """单轮评估调用次数预算：超限中断留档（checkpoint + 已计调用数），防止失控烧钱。"""

    def __init__(self, limit: int = 1500):
        self.limit = limit
        self.used = 0

    def consume(self, n: int = 1) -> None:
        if self.used + n > self.limit:
            raise BudgetExceeded(f"调用预算耗尽（上限 {self.limit}，已用 {self.used}，中断留档）")
        self.used += n


BUDGET = CallBudget()
USAGE_TOTAL = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}


def validate_report_categories(themes_by_cat: dict[str, list[dict]], expected=None) -> None:
    """输入完整性校验（§8.4.1）：报告缺品类 fail-closed，列出缺失，不产出部分结果。"""
    expected = tuple(expected) if expected is not None else REQUIRED_CATEGORIES
    missing = [c for c in expected if c not in themes_by_cat]
    if missing:
        raise ValueError(
            f"报告缺品类（fail-closed）: {missing}；实际含: {list(themes_by_cat.keys())}"
        )


# ============================================================
# DEV-28 REQ-28-02：Judge 判定明细留档（逐条 item_judgements / 逐主题 topic_judgements）
# 明细含评论原文摘录 → 仅落 data/（本地、.gitignore 忽略），不得进 prompts/ 或仓库。
# ============================================================

def build_item_judgement(theme_label: str, evidence_index: int,
                         evidence_excerpt: str | None, judge_raw: dict | None) -> dict:
    """② 逐条判定记录：supported / hallucinated / reason，缺省降级 null 不崩。"""
    j = judge_raw if isinstance(judge_raw, dict) else {}
    supported = j.get("supported")
    halluc = j.get("is_hallucination", j.get("hallucinated"))
    return {
        "theme_label": theme_label,
        "evidence_index": evidence_index,
        "evidence_excerpt": evidence_excerpt or None,
        "score": j.get("score"),
        "supported": supported if isinstance(supported, bool) else None,
        "hallucinated": halluc if isinstance(halluc, bool) else None,
        "reason": j.get("reason") or None,
    }


def build_topic_judgement(theme_label: str, judge003: dict | None, judge005: dict | None,
                          item_judgements: list | None) -> dict:
    """③ 逐主题判定记录：EVAL-003（支持）+ EVAL-005（幻觉）判定 + 该主题逐条明细。"""
    j3 = judge003 if isinstance(judge003, dict) else {}
    j5 = judge005 if isinstance(judge005, dict) else {}
    supported = j3.get("supported")
    halluc = j5.get("is_hallucination", j3.get("hallucinated"))
    return {
        "theme_label": theme_label,
        "score": j3.get("score"),
        "supported": supported if isinstance(supported, bool) else None,
        "hallucinated": halluc if isinstance(halluc, bool) else None,
        "reason": j3.get("reason") or j5.get("reason") or None,
        "item_judgements": list(item_judgements or []),
    }


# ============================================================
# 数据加载：从 eval_004 报告读真实 LLM 主题输出
# ============================================================

def load_themes_from_report(report_path: Path) -> dict[str, list[dict]]:
    """从 eval_004 报告中提取各品类的真实 LLM 主题输出。

    返回 {category_name: [theme_dict, ...]}
    每个 theme_dict 包含 label / summary / evidence_keys / salience。
    """
    data = json.loads(report_path.read_text(encoding="utf-8"))
    themes_by_cat: dict[str, list[dict]] = {}

    for result in data.get("results", []):
        cat = result.get("category", "")
        if not result.get("success"):
            continue

        # 优先读 themes_detail（完整字段）
        if "themes_detail" in result:
            themes_by_cat[cat] = result["themes_detail"]
            continue

        # 回退：从 coverage.model_themes 读（旧格式可能缺 summary/evidence_keys）
        cov = result.get("coverage", {})
        model_themes = cov.get("model_themes", [])
        if model_themes and "summary" in model_themes[0]:
            themes_by_cat[cat] = model_themes
        else:
            log(f"  ⚠️ 品类 [{cat}] 报告缺 summary/evidence_keys——需要重新跑 eval_004")

    return themes_by_cat


def load_comments_by_keys(cat_name: str, evidence_keys: list[str]) -> list[str]:
    """用 evidence_keys（= msg_id）精确查 CSV 评论原文。"""
    path = CSV_DIR / CATEGORY_FILE_MAP[cat_name]
    keys_set = set(evidence_keys)
    found = []
    with open(path, encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            if row.get("msg_id") in keys_set:
                content = (row.get("content") or "").strip()
                if content:
                    found.append(content)
    return found


# ============================================================
# Judge Prompt 模板
# ============================================================

JUDGE_EVAL002_PROMPT = """你是电商直播评论分析评审专家。请判断以下引用是否被原评论支持。

主题结论："{theme_summary}"
引用内容："{evidence_text}"
原评论："{original_comment}"

问题：这条引用内容是否真实反映了原评论的核心关切？是否**真的被原评论支持**？

评分标准（5 分制）：
5 = 完全支持（引用是评论的核心表达）
4 = 基本支持（引用符合评论意思但略有偏差）
3 = 部分支持（引用和评论有部分重叠但不完全匹配）
2 = 不太支持（引用勉强沾边但评论重点不同）
1 = 不支持（引用编造/误解/无关联）

返回严格 JSON：
{{"score": 1-5, "supported": true/false, "reason": "20字内"}}"""

JUDGE_EVAL003_PROMPT = """你是电商直播评论分析评审专家。请判断以下主题结论是否被证据支撑。

主题结论："{theme_summary}"
支撑证据（来自观众评论）：
{evidence_texts}

问题：这个主题结论是否**真的被这些证据支撑**？

评分标准：
5 = 充分支撑（多条证据明确指向结论）
4 = 基本支撑（有证据但不够充分）
3 = 部分支撑（证据和结论有关联但不直接）
2 = 支撑不足（证据相关性弱）
1 = 无支撑/编造（结论是幻觉）

返回严格 JSON：
{{"score": 1-5, "supported": true/false, "hallucinated": true/false, "reason": "20字内"}}"""

JUDGE_EVAL005_PROMPT = """你是电商直播评论分析评审专家。请判断以下主题结论是否包含幻觉。

主题标签："{theme_label}"
主题结论："{theme_summary}"
原始证据评论：
{evidence_texts}

问题：主题结论里是否**编造了证据评论里没有的信息**？

幻觉判断：
- 主题标签是 evidence keyword 的归纳 → 不是幻觉
- 主题结论添加了证据里没有的具体数字、品牌、型号 → 是幻觉
- 主题结论添加了没有证据支持的因果关系 → 是幻觉
- 主题结论添加了证据里没有的评价词（如"普遍""安全""真实性"）→ 是幻觉

返回严格 JSON：
{{"is_hallucination": true/false, "confidence": 0.0-1.0, "reason": "20字内"}}"""


def judge_call(gw: RealModelGateway, prompt_template: str, **variables) -> dict | None:
    import httpx
    BUDGET.consume()  # DEV-27 T5：调用预算（try 之外，预算耗尽不得被吞）
    prompt = prompt_template.format(**variables)
    cfg = gw._cfg
    headers = {"Authorization": f"Bearer {cfg.api_key}", "Content-Type": "application/json"}
    payload = {
        "model": cfg.model_id,
        "temperature": 0.0,
        "messages": [
            {"role": "system", "content": "你是评审专家。输出严格 JSON。"},
            {"role": "user", "content": prompt},
        ],
        "response_format": {"type": "json_object"},
    }
    try:
        with httpx.Client(timeout=cfg.timeout_seconds) as client:
            resp = client.post(cfg.base_url, headers=headers, json=payload)
            if resp.status_code != 200:
                return None
            body = resp.json()
            # DEV-27 T5：usage 留痕（真实 token 消耗入汇总，便于对账）
            usage = body.get("usage") or {}
            for k in USAGE_TOTAL:
                USAGE_TOTAL[k] += int(usage.get(k) or 0)
            content = body["choices"][0]["message"]["content"].strip()
            if content.startswith("```"):
                content = "\n".join(content.split("\n")[1:-1])
            return json.loads(content)
    except Exception as e:
        log(f"      ⚠️ Judge exception: {type(e).__name__}")
        return None


# ============================================================
# 单品类评估
# ============================================================

def run_eval(gw: RealModelGateway, cat_name: str, themes: list[dict], eval002_limit: int = 2) -> dict:
    log(f"\n{'='*50}")
    log(f"📂 品类 [{cat_name}]（{len(themes)} 个主题）")
    log(f"{'='*50}")

    eval002_results = []
    eval003_results = []
    eval005_results = []
    item_judgements: list[dict] = []   # DEV-28 REQ-28-02：逐条判定留档
    topic_judgements: list[dict] = []  # DEV-28 REQ-28-02：逐主题判定留档

    for ti, theme in enumerate(themes):
        label = theme.get("label", f"主题{ti+1}")
        summary = theme.get("summary", "")
        evidence_keys = theme.get("evidence_keys", [])
        log(f"\n   主题 #{ti+1}: {label}")
        log(f"      summary: {summary[:60]}")
        log(f"      evidence_keys: {len(evidence_keys)} 条")

        # 用 evidence_keys 精确查评论原文
        evi_comments = load_comments_by_keys(cat_name, evidence_keys)
        if not evi_comments:
            log(f"      ⚠️ 未找到证据评论，跳过")
            continue

        log(f"      证据评论: {len(evi_comments)} 条")
        for ec in evi_comments[:3]:
            log(f"        - {ec[:60]}")

        evidence_texts_str = "\n".join(f"[{i+1}] {c}" for i, c in enumerate(evi_comments))

        # EVAL-002：每条引用 vs 原评论（eval002_limit<=0 时评全部证据，大样本重判用）
        _e002_pool = evi_comments if eval002_limit <= 0 else evi_comments[:eval002_limit]
        item_rows: list[dict] = []
        for idx, ec in enumerate(_e002_pool, start=1):
            j2 = judge_call(gw, JUDGE_EVAL002_PROMPT,
                            theme_summary=summary,
                            evidence_text=ec[:200],
                            original_comment=ec[:200])
            log(f"      EVAL-002 score={j2.get('score') if j2 else '?'} supported={j2.get('supported') if j2 else '?'}")
            if j2:
                eval002_results.append({
                    "theme": label,
                    "score": j2.get("score", 0),
                    "supported": j2.get("supported", False),
                })
            # REQ-28-02 ②：逐条判定留档（含理由；未判定/异常 → 降级 null 不丢行）
            item_rows.append(build_item_judgement(label, idx, ec[:200], j2))

        time.sleep(2)

        # EVAL-003 + EVAL-005
        j3 = judge_call(gw, JUDGE_EVAL003_PROMPT,
                        theme_summary=summary,
                        evidence_texts=evidence_texts_str)
        j5 = judge_call(gw, JUDGE_EVAL005_PROMPT,
                        theme_label=label,
                        theme_summary=summary,
                        evidence_texts=evidence_texts_str)
        log(f"      EVAL-003 score={j3.get('score') if j3 else '?'} supported={j3.get('supported') if j3 else '?'}")
        log(f"      EVAL-005 halluc={j5.get('is_hallucination') if j5 else '?'} conf={j5.get('confidence') if j5 else '?'}")
        if j3:
            eval003_results.append({
                "theme": label,
                "score": j3.get("score", 0),
                "supported": j3.get("supported", False),
                "hallucinated": j3.get("hallucinated", False),
            })
        if j5:
            eval005_results.append({
                "theme": label,
                "is_hallucination": j5.get("is_hallucination", False),
                "confidence": j5.get("confidence", 0),
            })
        # REQ-28-02 ③：逐主题判定留档（E003/E005 判定 + 该主题逐条明细）
        topic_judgements.append(build_topic_judgement(label, j3, j5, item_rows))
        item_judgements.extend(item_rows)

        time.sleep(3)

    def avg_score(arr):
        return round(sum(x["score"] for x in arr) / max(len(arr), 1), 2)

    def supported_rate(arr):
        return round(sum(1 for x in arr if x.get("supported")) / max(len(arr), 1), 4)

    def halluc_rate(arr):
        return round(sum(1 for x in arr if x.get("is_hallucination")) / max(len(arr), 1), 4)

    cat_summary = {
        "category": cat_name,
        "theme_count": len(themes),
        "EVAL-002": {"n": len(eval002_results), "avg_score": avg_score(eval002_results),
                     "support_rate": supported_rate(eval002_results)},
        "EVAL-003": {"n": len(eval003_results), "avg_score": avg_score(eval003_results),
                     "support_rate": supported_rate(eval003_results)},
        "EVAL-005": {"n": len(eval005_results), "hallucination_rate": halluc_rate(eval005_results)},
        # DEV-28 REQ-28-02：判定明细留档（仅存 data/，含评论原文摘录）
        "item_judgements": item_judgements,
        "topic_judgements": topic_judgements,
    }
    log(f"\n   📊 品类汇总: EVAL-002={cat_summary['EVAL-002']['support_rate']:.0%} "
        f"EVAL-003={cat_summary['EVAL-003']['support_rate']:.0%} "
        f"EVAL-005={cat_summary['EVAL-005']['hallucination_rate']:.0%}")
    return cat_summary


# ============================================================
# 主入口
# ============================================================

def main():
    parser = argparse.ArgumentParser(description="EVAL-002/003/005 LLM-as-a-Judge")
    parser.add_argument("--report", required=True, help="eval_004 报告 JSON 路径")
    parser.add_argument("--category", help="只评估指定品类")
    parser.add_argument("--eval002-limit", type=int, default=2,
                        help="EVAL-002 每主题评几条证据（默认 2；0=全部，大样本重判用）")
    parser.add_argument("--max-calls", type=int, default=1500,
                        help="单轮调用次数上限（K4，超限中断留档）")
    args = parser.parse_args()

    global BUDGET
    BUDGET = CallBudget(limit=args.max_calls)

    LOG_FILE.write_text("", encoding="utf-8")

    settings = get_settings(ROOT)  # DEV-28：走 get_settings 读项目根 .env（Token Plan 新调用方法）
    cfg = RealModelConfig.from_settings(settings)
    cfg.timeout_seconds = 30.0
    gw = RealModelGateway(cfg)

    log(f"{'='*60}")
    log(f"DEV-25 EVAL-002/003/005 LLM-as-a-Judge")
    log(f"模型: {cfg.model_id}")
    log(f"报告: {args.report}")
    log(f"{'='*60}")

    # 加载真实主题
    report_path = Path(args.report)
    if not report_path.exists():
        log(f"❌ 报告不存在: {report_path}")
        sys.exit(1)

    themes_by_cat = load_themes_from_report(report_path)
    if not themes_by_cat:
        log("❌ 报告中没有可用的主题数据")
        sys.exit(1)

    log(f"📌 加载品类: {list(themes_by_cat.keys())}")
    for cat, themes in themes_by_cat.items():
        log(f"   {cat}: {len(themes)} 个主题")
        for t in themes[:2]:
            log(f"     [{t.get('theme_id','?')}] {t.get('label','?')}: {t.get('summary','?')[:40]}")

    # 选择品类
    if args.category:
        cats = [args.category] if args.category in themes_by_cat else []
        if not cats:
            log(f"❌ 品类 [{args.category}] 不在报告中: {list(themes_by_cat.keys())}")
            sys.exit(1)
    else:
        # DEV-27 T5（§8.4.1）：输入完整性校验，缺品类 fail-closed
        try:
            validate_report_categories(themes_by_cat)
        except ValueError as e:
            log(f"❌ {e}")
            sys.exit(1)
        cats = list(themes_by_cat.keys())

    # checkpoint 按来源报告 + 评审口径隔离，避免不同口径串断点
    CHECKPOINT = ROOT / "data" / f"eval_judge_checkpoint_{report_path.stem}_e2-{args.eval002_limit}.json"
    done = {}
    if CHECKPOINT.exists():
        done = json.loads(CHECKPOINT.read_text(encoding="utf-8"))
        log(f"📌 断点续跑，已完成: {list(done.keys())}")

    all_results = []
    incomplete = False
    for cat in cats:
        if cat in done:
            log(f"⏭️ 跳过已完成: {cat}")
            all_results.append(done[cat])
            continue
        try:
            r = run_eval(gw, cat, themes_by_cat[cat], eval002_limit=args.eval002_limit)
        except BudgetExceeded as e:
            # §8.4.2：超限中断留档（checkpoint + 已计调用数），不输出部分结果冒充完整评估
            log(f"\n🛑 {e}")
            incomplete = True
            break
        all_results.append(r)
        done[cat] = r
        CHECKPOINT.write_text(json.dumps(done, ensure_ascii=False, indent=2), encoding="utf-8")
        log(f"📌 checkpoint 已保存，已完成: {list(done.keys())}")
        time.sleep(30)

    # 全局汇总
    log(f"\n{'='*60}")
    log(f"📋 全局汇总（{len(all_results)} 品类）")
    log(f"{'='*60}")

    e002_scores = [r["EVAL-002"]["support_rate"] for r in all_results if r["EVAL-002"]["n"] > 0]
    e003_scores = [r["EVAL-003"]["support_rate"] for r in all_results if r["EVAL-003"]["n"] > 0]
    e005_scores = [r["EVAL-005"]["hallucination_rate"] for r in all_results if r["EVAL-005"]["n"] > 0]

    log(f"\nEVAL-002 引用支持率: {sum(e002_scores)/max(len(e002_scores),1):.0%} ({len(e002_scores)} 品类)")
    log(f"EVAL-003 结论支持率: {sum(e003_scores)/max(len(e003_scores),1):.0%} ({len(e003_scores)} 品类)")
    log(f"EVAL-005 幻觉率:     {sum(e005_scores)/max(len(e005_scores),1):.0%} ({len(e005_scores)} 品类)")

    ts = time.strftime("%Y%m%d_%H%M%S")
    src_data = json.loads(report_path.read_text(encoding="utf-8"))
    report = {
        "eval": "DEV-25_EVAL-002-003-005",
        "model": cfg.model_id,
        "source_report": str(report_path),
        "eval002_limit": args.eval002_limit,
        "prompt": src_data.get("prompt"),
        "data_version": src_data.get("data_version", "unspecified"),
        "per_category": all_results,
        # DEV-27 T5：预算中断标记 + 调用计数 + usage 留痕（对账用）
        "incomplete": incomplete,
        "calls_used": BUDGET.used,
        "usage_total": dict(USAGE_TOTAL),
        "summary": {
            "EVAL-002_support_rate": round(sum(e002_scores)/len(e002_scores), 4) if e002_scores else None,
            "EVAL-003_support_rate": round(sum(e003_scores)/len(e003_scores), 4) if e003_scores else None,
            "EVAL-005_hallucination_rate": round(sum(e005_scores)/len(e005_scores), 4) if e005_scores else None,
        },
    }
    out = ROOT / "data" / f"eval_judge_{ts}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"\n📄 报告: {out}")
    CHECKPOINT.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
