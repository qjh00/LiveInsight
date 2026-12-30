"""DEV-25 LLM-as-a-Judge 校准脚本（v2 — 独立 log，绕开 PowerShell 管道问题）。

策略：
  1. 所有 print → 同时写 judge_calib.log（flush=True）
  2. 支持 --category 跑单品类、--all 跑全品类
  3. 每完成一个品类就写 JSON checkpoint
"""
from __future__ import annotations

import json
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from liveinsight.adapters.model_real import RealModelConfig, RealModelGateway
from liveinsight.config import get_settings

LOG_FILE = ROOT / "judge_calib.log"
CHECKPOINT_FILE = ROOT / "data" / "judge_calib_checkpoint.json"

# 覆盖 print → log
_original_print = print

def log(msg=""):
    _original_print(msg, flush=True)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(msg + "\n")


LABELED_DIR = ROOT / "评论模拟数据" / "主意图高置信度_按20种直播分类"

CATEGORY_FILE_MAP = {
    "女装": "01_女装_主意图高置信度_3059条.csv",
    "食品零食": "05_食品零食_主意图高置信度_3393条.csv",
    "美妆护肤": "08_美妆护肤_主意图高置信度_3184条.csv",
    "数码电子": "16_数码电子_主意图高置信度_3026条.csv",
    "家用电器": "17_家用电器_主意图高置信度_3102条.csv",
}

PRIMARY_INTENTS_TOP16 = [
    "商品咨询", "主播互动", "纯噪声", "商品展示请求", "无关闲聊",
    "库存咨询", "优惠活动", "价格质疑", "售后咨询", "消费者需求",
    "福利互动", "自报下单", "购买犹豫", "退换货", "发货物流",
    "其他",
]


def map_intent(intent: str) -> str:
    return intent if intent in PRIMARY_INTENTS_TOP16 else "其他"


def load_labeled(cat_name: str, n_per_cat: int = 20) -> list[dict]:
    """随机抽样 + 平衡 is_evidence（各一半）。"""
    import csv
    import random
    random.seed(42)
    path = LABELED_DIR / CATEGORY_FILE_MAP[cat_name]
    rows = []
    with open(path, encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            content = (row.get("content") or row.get("evidence_text") or "").strip()
            if not content or len(content) < 4:
                continue
            rows.append({
                "msg_id": row["msg_id"],
                "content": content,
                "primary_intent": map_intent((row.get("primary_intent") or "").strip()),
                "is_evidence": row.get("is_evidence", "false").lower() == "true",
            })

    random.shuffle(rows)
    # 各取 n//2 条，确保 is_evidence 有 True 和 False
    n_true = [r for r in rows if r["is_evidence"]][: n_per_cat // 2]
    n_false = [r for r in rows if not r["is_evidence"]][: n_per_cat - len(n_true)]
    selected = n_true + n_false
    random.shuffle(selected)
    return selected


JUDGE_INTENT_PROMPT = f"""你是电商直播评论意图标注专家。

请为以下这条直播评论标注 primary_intent（主意图），只能从以下列表中选一个：
{PRIMARY_INTENTS_TOP16}

评论：{{comment}}

返回严格 JSON（不要输出多余文字）：
{{"primary_intent": "以上列表中的一个值", "confidence": 0.0-1.0}}"""

JUDGE_EVIDENCE_PROMPT = """你是电商直播评论分析评审专家。

"证据"定义：这条评论是否是"观众真实关切"的有效表达（可被模型归纳为主题的核心支撑）。
以下类型通常不是有效证据：点赞、刷表情、噪声、无意义重复、纯主播互动。

评论：{comment}

请判断这条评论是否是有效证据。返回严格 JSON：
{{"is_evidence": true/false, "reason": "10字内理由"}}"""


def judge_one(gw: RealModelGateway, prompt_template: str, comment: str) -> dict | None:
    import httpx
    prompt = prompt_template.replace("{comment}", comment)
    cfg = gw._cfg
    url = cfg.base_url
    headers = {"Authorization": f"Bearer {cfg.api_key}", "Content-Type": "application/json"}
    payload = {
        "model": cfg.model_id,
        "temperature": 0.0,
        "messages": [
            {"role": "system", "content": "你是标注专家。输出严格 JSON，不要多余文字。"},
            {"role": "user", "content": prompt},
        ],
        "response_format": {"type": "json_object"},
    }
    # 重试 2 次（超时类）
    for attempt in range(3):
        try:
            with httpx.Client(timeout=cfg.timeout_seconds) as client:
                resp = client.post(url, headers=headers, json=payload)
                if resp.status_code != 200:
                    log(f"      ⚠️ HTTP {resp.status_code} (attempt {attempt+1})")
                    if "rate" in resp.text.lower() or resp.status_code == 429:
                        time.sleep(30)
                    continue
                content = resp.json()["choices"][0]["message"]["content"].strip()
                if content.startswith("```"):
                    lines = content.split("\n")
                    content = "\n".join(lines[1:-1])
                return json.loads(content)
        except httpx.ReadTimeout:
            log(f"      ⚠️ ReadTimeout (attempt {attempt+1})")
            if attempt < 2:
                time.sleep(10)
        except Exception as e:
            log(f"      ⚠️ Exception (attempt {attempt+1}): {type(e).__name__}")
    return None


def compute_kappa(y_true: list, y_pred: list, classes: list) -> float:
    n = len(y_true)
    if n == 0:
        return 0.0
    cm = {c: {d: 0 for d in classes} for c in classes}
    for t, p in zip(y_true, y_pred):
        if t in cm and p in cm[t]:
            cm[t][p] += 1
    po = sum(cm[c][c] for c in classes) / n
    pe = sum(sum(cm[c].values()) * sum(cm[d][c] for d in classes) for c in classes) / (n * n)
    if pe == 1.0:
        return 1.0 if po == 1.0 else 0.0
    return round((po - pe) / (1 - pe), 4)


def run_category(gw: RealModelGateway, cat_name: str, n: int = 20) -> dict:
    log(f"\n📂 品类 [{cat_name}] — 抽 {n} 条人工标注")
    rows = load_labeled(cat_name, n)
    log(f"   有效样本: {len(rows)}")

    intent_counts = Counter(r["primary_intent"] for r in rows)
    evidence_counts = Counter(r["is_evidence"] for r in rows)
    log(f"   人工 primary_intent 分布: {dict(intent_counts.most_common(5))}")
    log(f"   人工 is_evidence 分布: {dict(evidence_counts)}")

    y_true_intent, y_pred_intent = [], []
    y_true_evi, y_pred_evi = [], []
    judge_fails = 0

    for i, row in enumerate(rows):
        t0 = time.time()
        comment = row["content"][:300]

        j1 = judge_one(gw, JUDGE_INTENT_PROMPT, comment)
        j2 = judge_one(gw, JUDGE_EVIDENCE_PROMPT, comment)

        dt = (time.time() - t0) * 1000
        ji = j1.get("primary_intent") if j1 else "?"
        je = j2.get("is_evidence") if j2 else "?"
        log(f"   [{i+1}/{len(rows)}] {row['msg_id']} intent=({row['primary_intent']}→{ji}) "
            f"evi=({row['is_evidence']}→{je}) {dt:.0f}ms")

        if j1 and j1.get("primary_intent") in PRIMARY_INTENTS_TOP16:
            y_true_intent.append(row["primary_intent"])
            y_pred_intent.append(j1["primary_intent"])
        else:
            judge_fails += 1

        if j2 and isinstance(j2.get("is_evidence"), bool):
            y_true_evi.append(row["is_evidence"])
            y_pred_evi.append(j2["is_evidence"])
        else:
            judge_fails += 1

    intent_classes = list(set(y_true_intent) | set(y_pred_intent)) or PRIMARY_INTENTS_TOP16
    evi_classes = [True, False]

    intent_kappa = compute_kappa(y_true_intent, y_pred_intent, intent_classes)
    evi_kappa = compute_kappa(y_true_evi, y_pred_evi, evi_classes)
    intent_po = sum(1 for t, p in zip(y_true_intent, y_pred_intent) if t == p) / max(len(y_true_intent), 1)
    evi_po = sum(1 for t, p in zip(y_true_evi, y_pred_evi) if t == p) / max(len(y_true_evi), 1)

    log(f"\n   📊 Judge 校准结果")
    log(f"      intent:   Kappa={intent_kappa}, Po={intent_po:.0%}, n={len(y_true_intent)}")
    log(f"      evidence: Kappa={evi_kappa}, Po={evi_po:.0%}, n={len(y_true_evi)}")
    if judge_fails:
        log(f"      ⚠️ Judge 返回异常: {judge_fails} 次")

    return {
        "category": cat_name,
        "samples": len(rows),
        "intent": {"kappa": intent_kappa, "po": intent_po, "n": len(y_true_intent), "fails": judge_fails},
        "evidence": {"kappa": evi_kappa, "po": evi_po, "n": len(y_true_evi)},
    }


def main():
    # 清空 log
    LOG_FILE.write_text("", encoding="utf-8")

    settings = get_settings(ROOT)  # DEV-28：走 get_settings 读项目根 .env（Token Plan 新调用方法）
    cfg = RealModelConfig.from_settings(settings)
    cfg.timeout_seconds = 30.0  # Judge 调用比 Map-Reduce 短
    gw = RealModelGateway(cfg)

    log(f"{'='*60}")
    log(f"LLM-as-a-Judge 校准（DEV-25 v2）")
    log(f"模型: {cfg.model_id}")
    log(f"{'='*60}")

    # 支持 --category 或 --all
    args = sys.argv[1:]
    if "--category" in args:
        cats = [args[args.index("--category") + 1]]
    else:
        cats = list(CATEGORY_FILE_MAP.keys())

    # checkpoint 断点续跑
    done = set()
    if CHECKPOINT_FILE.exists():
        done = set(json.loads(CHECKPOINT_FILE.read_text(encoding="utf-8")).get("done", []))
        log(f"📌 断点续跑，已完成: {list(done)}")

    results = []
    for cat in cats:
        if cat in done:
            log(f"⏭️ 跳过已完成: {cat}")
            continue
        r = run_category(gw, cat, n=20)
        results.append(r)
        done.add(cat)
        CHECKPOINT_FILE.write_text(json.dumps({"done": list(done)}, ensure_ascii=False), encoding="utf-8")
        time.sleep(60)  # DashScope 冷却

    # 加载之前 checkpoint 里的结果（如果有）
    if CHECKPOINT_FILE.exists():
        # 不，我们只存 done 列表，results 全在 log 里
        pass

    # 汇总
    log(f"\n{'='*60}")
    log(f"📋 Judge 校准汇总")
    log(f"{'='*60}")
    if not results:
        log("⚠️ 无新结果")
        return

    avg_intent_k = sum(r["intent"]["kappa"] for r in results) / len(results)
    avg_evi_k = sum(r["evidence"]["kappa"] for r in results) / len(results)
    log(f"   平均 intent Kappa:   {avg_intent_k:.3f}  (阈值 0.7)")
    log(f"   平均 evidence Kappa: {avg_evi_k:.3f}  (阈值 0.7)")

    judge_ready = avg_intent_k >= 0.7 and avg_evi_k >= 0.7
    log(f"\n   {'✅ Judge 校准通过，可用于 EVAL-002/003/005' if judge_ready else '❌ Judge 不可靠'}")

    ts = time.strftime("%Y%m%d_%H%M%S")
    report = {
        "eval": "DEV-25_judge_calibration",
        "model": cfg.model_id,
        "threshold_kappa": 0.7,
        "intent_classes": PRIMARY_INTENTS_TOP16,
        "judge_ready": judge_ready,
        "summary": {
            "avg_intent_kappa": round(avg_intent_k, 3),
            "avg_evidence_kappa": round(avg_evi_k, 3),
        },
        "per_category": results,
    }
    out = ROOT / "data" / f"judge_calibration_{ts}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"\n📄 报告: {out}")


if __name__ == "__main__":
    main()
