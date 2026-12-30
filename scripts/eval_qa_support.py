"""DEV-26 EVAL-007 问答回答支持率评估。

两阶段：
  qa    —— 黄金问题集逐题跑真实模型 qa_map/qa_reduce（每题 5 Map + 1 Reduce），
           保存真实输出（answer_summary / evidence_keys / confidence）
  judge —— Judge（temperature=0.0）按 09 报告 §4.2 三档口径 full/partial/none 逐题评审

口径（specs/dev-26-credibility-round.md §3.1 / Q6）：
  - 支持 = full + partial；支持率分母只含有证据支持需求的题目（不含正确拒答）
  - evidence_keys 为空 → 按"正确拒答"单独归类统计，不计入支持率分母
  - fail-closed：真实输出缺失 / 字段缺失 / msg_id 对不上 → 报错终止，禁止回退硬编码数据

用法：
  python -B scripts/eval_qa_support.py --stage qa
  python -B scripts/eval_qa_support.py --stage judge
  python -B scripts/eval_qa_support.py --stage all
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from liveinsight.adapters.model_real import RealModelConfig, RealModelGateway  # noqa: E402
from liveinsight.adapters.prompt_loader import PromptLoader  # noqa: E402
from liveinsight.config import get_settings  # noqa: E402

import eval_judge as eval_judge_mod  # noqa: E402 — DEV-27 T5：共享调用预算
from eval_judge import (  # noqa: E402
    CATEGORY_FILE_MAP,
    CSV_DIR,
    judge_call,
    load_comments_by_keys,
)

GOLDEN_FILE = ROOT / "data" / "golden_questions.json"
DATA_DIR = ROOT / "data"
QA_CHECKPOINT = DATA_DIR / "eval_qa_runs_checkpoint.json"
JUDGE_CHECKPOINT = DATA_DIR / "eval_qa_support_checkpoint.json"


class EvalInputError(Exception):
    """评估输入不合法（fail-closed：报错终止，禁止回退硬编码数据）。"""


# ============================================================
# 纯函数（单测覆盖：tests/unit/test_eval_qa_support.py）
# ============================================================

VALID_GRADES = ("full", "partial", "none", "correct_refusal")
REQUIRED_ITEM_FIELDS = ("qid", "question", "answer_summary", "evidence_keys", "confidence")


def classify_grade(judge_result: dict) -> str:
    grade = (judge_result or {}).get("citation_support")
    if grade not in ("full", "partial", "none"):
        raise EvalInputError(f"Judge 返回非法 citation_support: {grade!r}")
    return grade


def compute_support_summary(grades: list[str]) -> dict:
    """EVAL-007 计算公式（报告中显式注明同一公式）：
    support_rate = (full + partial) / (full + partial + none)；
    correct_refusal 不计入分母；分母为 0 时返回 None（不编造数值）。
    """
    counts = Counter(grades)
    for g in counts:
        if g not in VALID_GRADES:
            raise EvalInputError(f"未知评分档位: {g!r}")
    full, partial, none = counts["full"], counts["partial"], counts["none"]
    refusal = counts["correct_refusal"]
    n_scored = full + partial + none
    n_total = n_scored + refusal
    return {
        "full": full,
        "partial": partial,
        "none": none,
        "correct_refusal": refusal,
        "n_scored": n_scored,
        "n_total": n_total,
        "support_rate": round((full + partial) / n_scored, 4) if n_scored else None,
        "strict_full_rate": round(full / n_scored, 4) if n_scored else None,
        "refusal_rate": round(refusal / n_total, 4) if n_total else None,
    }


def load_qa_outputs(path: Path) -> dict:
    if not path.is_file():
        raise EvalInputError(f"QA 真实输出文件不存在: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise EvalInputError(f"QA 输出 JSON 解析失败: {e}")
    items = data.get("items")
    if not isinstance(items, list) or not items:
        raise EvalInputError("QA 输出缺 items 列表")
    for it in items:
        missing = [f for f in REQUIRED_ITEM_FIELDS if f not in it]
        if missing:
            raise EvalInputError(f"QA 输出条目缺字段 {missing}: qid={it.get('qid')!r}")
    return data


def check_evidence_keys(evidence_keys, known_ids: set[str]) -> None:
    missing = [k for k in evidence_keys if k not in known_ids]
    if missing:
        raise EvalInputError(f"msg_id 对不上（不在评论 CSV 中）: {missing[:5]}")


def select_sample_qids(golden: dict, per_cat: int) -> list[str]:
    """每品类分层抽样 per_cat 题（确定性）。

    分层维度 = key_comments[0].theme_tag（题型标签），层间轮转取题，
    同一层取完才取第二轮，保证题型覆盖优先。
    """
    out: list[str] = []
    for cat in golden["categories"]:
        groups: dict[str, list[str]] = {}
        for q in cat["questions"]:
            kcs = q.get("key_comments") or []
            tag = kcs[0].get("theme_tag", "无标签") if kcs else "无标签"
            groups.setdefault(tag, []).append(q["qid"])
        picked: list[str] = []
        idx = 0
        max_len = max((len(v) for v in groups.values()), default=0)
        while len(picked) < per_cat and idx < max_len:
            for tag in groups:
                if idx < len(groups[tag]) and len(picked) < per_cat:
                    picked.append(groups[tag][idx])
            idx += 1
        out.extend(picked)
    return out


# ============================================================
# DEV-28 REQ-28-02：评估留痕构建（四类新字段，缺省降级 null 不崩）
# ============================================================

JUDGE_GRADE_ROUNDS = 2  # REQ-28-04：每题 2 轮保守 grade（进判分断点键，规则变更不复用旧判分）

GRADE_ORDER = {"none": 0, "partial": 1, "full": 2}


def conservative_grade(grades: list) -> str | None:
    """REQ-28-04：每题 2 轮保守 grade——多轮取最低档（两轮都 full 才 full）。

    无效轮次（None/未知档）忽略；全部无效 → None（由调用方按失败留档）。
    """
    valid = [g for g in grades if g in GRADE_ORDER]
    if not valid:
        return None
    return min(valid, key=lambda g: GRADE_ORDER[g])


def judge_checkpoint_path(qa_data: dict, data_dir: Path) -> Path:
    """DEV-28 修复：判分断点按 提示词版本 + 生成模型 + 评分规则 三键隔离。

    旧实现只按提示词版本分文件 → 不同模型/不同批次答案的判分被静默复用
    （旧判分记录盖到新答案上），flash/plus 口径互相污染。
    注意：同配置重新生成的答案仍会命中同断点；需彻底重评时删除对应断点文件。
    """
    _pver = ((qa_data.get("prompt") or {}).get("qa_map") or {}).get("version")
    _gen = str(qa_data.get("model") or "unknown").replace("/", "-")
    _suffix = (f"_v{_pver}" if _pver else "") + f"_{_gen}" + f"_gr{JUDGE_GRADE_ROUNDS}"
    return data_dir / f"eval_qa_support_checkpoint{_suffix}.json"


def build_qa_run_item(qid: str, category: str, question: str, answer: dict,
                      run_result: dict | None) -> dict:
    """① 评估运行记录构建：每题含 usage（token 用量）+ duration_ms（逐题耗时）。

    run_result 缺失或字段不合法 → usage / duration_ms 降级 None（不编造数值）。
    """
    rr = run_result if isinstance(run_result, dict) else {}
    usage = rr.get("usage")
    if not isinstance(usage, dict):
        usage = None
    dur = rr.get("wall_ms")
    if not isinstance(dur, (int, float)):
        dur = None
    ans = answer or {}
    return {
        "qid": qid,
        "category": category,
        "question": question,
        "answer_summary": ans.get("answer_summary", ""),
        "evidence_keys": list(ans.get("evidence_keys") or []),
        "confidence": ans.get("confidence", ""),
        "usage": usage,
        "duration_ms": int(dur) if dur is not None else None,
    }


# ④ 拒答"无引用概括"检测词表：拒答（无任何引用）时回答里仍出现概括/多数暗示表述。
# 与 qa_reduce.v4"多数暗示禁令/评价性转述禁令"词表对齐；程序确定性判定，不劳模型。
REFUSAL_SUMMARY_MARKERS = (
    "无引用概括", "总体来看", "总的来说", "整体来看", "概括来看", "整体上",
    "普遍", "大家", "很多人", "不少", "多数",
)


def detect_refusal_summary(answer_summary: str, evidence_keys) -> bool:
    """④ 拒答"无引用概括"检查：evidence_keys 为空（拒答）且回答含概括性表述 → True。

    非拒答场景（有引用）恒 False——本检查只针对拒答口径。
    词表为确定性启发式（留痕线索，不穷尽语义），正式违例判定仍需人工复核。
    """
    if evidence_keys:
        return False
    text = answer_summary or ""
    return any(m in text for m in REFUSAL_SUMMARY_MARKERS)


def build_refusal_record(qid: str, answer_summary: str, evidence_keys) -> dict:
    """正确拒答评审记录：携带 refusal_summary_flag（True=疑似无引用概括）。"""
    return {
        "qid": qid,
        "grade": "correct_refusal",
        "notes": "evidence_keys 为空，正确拒答归类",
        "answer_summary": answer_summary,
        "refusal_summary_flag": detect_refusal_summary(answer_summary, evidence_keys),
    }


# ============================================================
# Judge Prompt（09 报告 §4.2 三档口径，temperature=0.0）
# ============================================================

JUDGE_QA_SUPPORT_PROMPT = """你是一名直播内容分析评审员。请判断模型回答是否被其引用的评论原文支持。

## 用户问题
{question}

## 模型回答
{answer_summary}

## 引用证据（评论原文）
{evidence_texts}

## 评审口径（三档）
- full：回答内容被引用的评论原文完全支持（回答只说了证据里有的内容）
- partial：回答基本被支持，但有少量证据未覆盖的表述
- none：回答不被证据支持（编造 / 答非所问 / 与证据矛盾）

请返回严格 JSON：
{{"citation_support": "full/partial/none", "score": 1-5, "notes": "20字内"}}"""


# ============================================================
# 数据加载
# ============================================================

def load_golden() -> dict:
    if not GOLDEN_FILE.is_file():
        raise EvalInputError(f"黄金问题集不存在: {GOLDEN_FILE}")
    return json.loads(GOLDEN_FILE.read_text(encoding="utf-8"))


def load_csv_comments(cat_name: str) -> list[dict]:
    from eval_004_theme_coverage import load_csv_comments as _load
    path = CSV_DIR / CATEGORY_FILE_MAP[cat_name]
    return _load(path)


def load_csv_msg_ids(cat_name: str) -> set[str]:
    path = CSV_DIR / CATEGORY_FILE_MAP[cat_name]
    ids: set[str] = set()
    with open(path, encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            if row.get("msg_id"):
                ids.add(row["msg_id"])
    return ids


# ============================================================
# 阶段 1：真实模型 QA 运行
# ============================================================

def run_qa_stage(gw, prompt_loader: PromptLoader, limit: int = 0,
                 sample_qids: list[str] | None = None,
                 prompt_version: int | None = None,
                 model_tag: str = "") -> dict:
    from eval_real_llm import _run_once

    # 不同提示词版本/不同模型用不同断点文件，避免缓存结果串版本污染 A/B 对比
    _suffix = (f"_v{prompt_version}" if prompt_version else "") + model_tag
    qa_ckpt = (QA_CHECKPOINT if not _suffix
               else DATA_DIR / f"eval_qa_runs_checkpoint{_suffix}.json")
    golden = load_golden()
    done: dict = {}
    if qa_ckpt.exists():
        done = json.loads(qa_ckpt.read_text(encoding="utf-8"))
        print(f"📌 QA 断点续跑，已完成 {len(done)} 题", flush=True)

    # 收集所有题目，失败的题进入重试队列（上游瞬时拒绝常见，DEV-26 实测教训）
    pending: list[tuple[str, str, str]] = []  # (qid, cat_name, question)
    sample_set = set(sample_qids) if sample_qids else None
    ordered_qids: list[str] = []
    for cat in golden["categories"]:
        for q in cat["questions"]:
            if sample_set is not None and q["qid"] not in sample_set:
                continue
            ordered_qids.append(q["qid"])
            if q["qid"] not in done:
                pending.append((q["qid"], cat["category"], q["question"]))
    if limit:
        pending = pending[:limit]

    comments_cache: dict[str, list[dict]] = {}
    failures: list[dict] = []
    last_err: dict[str, str] = {}

    for round_no in range(3):
        if not pending:
            break
        if round_no > 0:
            print(f"🔁 第 {round_no + 1} 轮重试 {len(pending)} 题（120s 冷却后开始）", flush=True)
            time.sleep(120)
        next_pending: list[tuple[str, str, str]] = []
        for qid, cat_name, question in pending:
            # DEV-27 T5：每题 5 Map + 1 Reduce = 6 次调用，预算耗尽抛 BudgetExceeded 中断留档
            eval_judge_mod.BUDGET.consume(6)
            print(f"🚀 [{qid}] QA 运行（{cat_name}，5000 条评论）...", flush=True)
            if cat_name not in comments_cache:
                comments_cache[cat_name] = load_csv_comments(cat_name)
            r = _run_once(gw, prompt_loader, comments_cache[cat_name], "qa",
                          user_question=question, prompt_version=prompt_version)
            if not r["success"]:
                print(f"   ❌ 失败: {r.get('error_kind')}（{r.get('failed_stage')}），排入重试", flush=True)
                last_err[qid] = str(r.get("error_kind"))
                next_pending.append((qid, cat_name, question))
                time.sleep(30)
                continue
            answers = r.get("qa_answers") or []
            if not answers:
                next_pending.append((qid, cat_name, question))
                continue
            a = answers[0]
            # DEV-28 REQ-28-02：每题留痕 usage（token 用量）+ duration_ms（逐题耗时）
            item = build_qa_run_item(qid, cat_name, question, a, r)
            done[qid] = item
            qa_ckpt.write_text(json.dumps(done, ensure_ascii=False, indent=2),
                               encoding="utf-8")
            print(f"   ✅ evidence_keys={len(item['evidence_keys'])} 条", flush=True)
            time.sleep(5)
        pending = next_pending

    for qid, cat_name, _q in pending:
        failures.append({"qid": qid, "category": cat_name,
                         "error_kind": "QA_RUN_FAILED_AFTER_RETRIES",
                         "last_error_kind": last_err.get(qid, "UNKNOWN")})
    items = [done[q] for q in ordered_qids if q in done]

    qa_map_entry = prompt_loader.load("qa_map", version=prompt_version)
    qa_reduce_entry = prompt_loader.load("qa_reduce", version=prompt_version)
    from eval_real_llm import rollup_usage
    out = {
        "eval": "EVAL-007-qa-stage",
        "model": gw._cfg.model_id,
        "temperature": gw._cfg.temperature,
        "usage_total": rollup_usage([it.get("usage") for it in items]),  # REQ-28-02 对账留痕
        "prompt": {
            "qa_map": {"version": qa_map_entry.version, "sha256": qa_map_entry.sha256},
            "qa_reduce": {"version": qa_reduce_entry.version, "sha256": qa_reduce_entry.sha256},
        },
        "data_version": load_golden().get("version", "unspecified"),
        "sampling": (
            {"n": len(sample_qids), "qids": sample_qids,
             "method": "每品类按 theme_tag 分层轮转抽取（确定性）"}
            if sample_qids else {"n": 100, "qids": "all", "method": "全量 100 题"}
        ),
        "run_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "items": items,
        "failures": failures,
    }
    ts = time.strftime("%Y%m%d_%H%M%S")
    path = DATA_DIR / f"eval_qa_runs_{ts}.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n📄 QA 真实输出: {path}（{len(items)} 题成功 / {len(failures)} 题失败）", flush=True)
    return out


# ============================================================
# 阶段 2：Judge 三档评审
# ============================================================

def run_judge_stage(gw, qa_outputs_path: Path) -> dict:
    data = load_qa_outputs(qa_outputs_path)
    items = data["items"]

    # DEV-28 修复：判分断点双键（提示词版本 + 生成模型），防旧判分被新答案复用
    judge_ckpt = judge_checkpoint_path(data, DATA_DIR)
    done: dict = {}
    if judge_ckpt.exists():
        done = json.loads(judge_ckpt.read_text(encoding="utf-8"))
        print(f"📌 Judge 断点续跑，已完成 {len(done)} 题", flush=True)

    msg_ids_cache: dict[str, set[str]] = {}
    results: list[dict] = []
    judge_failures: list[dict] = []

    for it in items:
        qid = it["qid"]
        if qid in done:
            results.append(done[qid])
            continue
        cat_name = it["category"]
        keys = it["evidence_keys"]

        if not keys:
            # DEV-28 REQ-28-02：正确拒答记录携带 refusal_summary_flag（无引用概括检查）
            rec = build_refusal_record(qid, it["answer_summary"], keys)
            results.append(rec)
            done[qid] = rec
            judge_ckpt.write_text(json.dumps(done, ensure_ascii=False, indent=2),
                                  encoding="utf-8")
            continue

        if cat_name not in msg_ids_cache:
            msg_ids_cache[cat_name] = load_csv_msg_ids(cat_name)
        check_evidence_keys(keys, msg_ids_cache[cat_name])  # fail-closed
        evi = load_comments_by_keys(cat_name, keys)
        evidence_texts = "\n".join(f"[{i+1}] {c}" for i, c in enumerate(evi))

        # DEV-28 REQ-28-04：每题 2 轮保守 grade（两轮取低档；轮明细留痕；
        # 不足 2 个有效轮次 → judge_failures 留档不给分，不蒙混进分母）
        rounds: list[dict] = []
        for round_no in range(1, JUDGE_GRADE_ROUNDS + 1):
            j = None
            for attempt in range(3):
                j = judge_call(gw, JUDGE_QA_SUPPORT_PROMPT,
                               question=it["question"],
                               answer_summary=it["answer_summary"],
                               evidence_texts=evidence_texts)
                if j is not None:
                    break
                time.sleep(30)
            if j is None:
                continue
            try:
                rounds.append({"round": round_no, "grade": classify_grade(j),
                               "score": j.get("score"), "notes": j.get("notes", "")})
            except EvalInputError:
                continue  # 判分输出不合法视为无效轮

        if len(rounds) < JUDGE_GRADE_ROUNDS:
            judge_failures.append({"qid": qid, "error_kind": "JUDGE_ROUNDS_INSUFFICIENT",
                                   "valid_rounds": len(rounds)})
            continue

        grade = conservative_grade([r["grade"] for r in rounds])
        _scores = [r["score"] for r in rounds if isinstance(r["score"], int)]
        rec = {"qid": qid, "grade": grade,
               "score": min(_scores) if _scores else None,
               "rounds": rounds,
               "notes": " | ".join(r["notes"] for r in rounds if r["notes"]),
               "answer_summary": it["answer_summary"],
               "refusal_summary_flag": None}  # 非拒答场景不适用（缺省降级 null）
        results.append(rec)
        done[qid] = rec
        judge_ckpt.write_text(json.dumps(done, ensure_ascii=False, indent=2),
                              encoding="utf-8")
        print(f"   [{qid}] {grade}（2 轮: {'/'.join(r['grade'] for r in rounds)}）", flush=True)
        time.sleep(2)

    # DEBT-08：从 QA 原始产物合并 usage + wall_time（之前缺失导致 eval 报告 usage_total=None）
    qa_usage = data.get("usage_total") or {}
    qa_items = {it["qid"]: it for it in data.get("items", [])}
    qa_wall_time_total_ms = sum(
        qa_items[qid].get("duration_ms", 0) for qid in qa_items
    )
    # 逐题合并 wall_time + usage（DEBT-08）
    for rec in results:
        src = qa_items.get(rec["qid"], {})
        rec["duration_ms"] = src.get("duration_ms")
        rec["usage"] = src.get("usage")

    summary = compute_support_summary([r["grade"] for r in results])
    status = "complete" if not judge_failures else "failed"
    out = {
        "eval": "EVAL-007",
        "metric": "问答回答支持率（full+partial 为支持，正确拒答不计入分母）",
        "status": status,
        "judge_model": gw._cfg.model_id,
        "judge_temperature": 0.0,
        "prompt": data.get("prompt"),
        "data_version": data.get("data_version", "unspecified"),
        "source_qa_outputs": str(qa_outputs_path),
        "sampling": data.get("sampling"),
        "run_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        # DEBT-08：顶层 usage + wall_time 汇总（之前缺失导致 usage_total=None）
        "usage_total": qa_usage,
        "qa_wall_time_total_ms": qa_wall_time_total_ms,
        "items": results,
        "judge_failures": judge_failures,
        "summary": summary,
    }
    ts = time.strftime("%Y%m%d_%H%M%S")
    path = DATA_DIR / f"eval_qa_support_{ts}.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n📄 EVAL-007 报告: {path}", flush=True)
    print(f"   status={status}", flush=True)
    print(f"   summary: {summary}", flush=True)
    return out


# ============================================================
# 主入口
# ============================================================

def main():
    parser = argparse.ArgumentParser(description="EVAL-007 问答回答支持率评估")
    parser.add_argument("--stage", choices=["qa", "judge", "all"], default="all")
    parser.add_argument("--qa-outputs", help="judge 阶段输入：QA 真实输出 JSON 路径")
    parser.add_argument("--limit", type=int, default=0, help="qa 阶段最多跑 N 题（0=全量）")
    parser.add_argument("--sample-per-category", type=int, default=0,
                        help="每品类分层抽样 N 题（0=全量 100 题）")
    parser.add_argument("--prompt-version", type=int, default=None,
                        help="显式指定 qa_map/qa_reduce 提示词版本（A/B 对比用；默认 active）")
    parser.add_argument("--model-id", default=None,
                        help="覆盖模型 ID（如 qwen-turbo 契约验证用；默认 settings 配置）")
    parser.add_argument("--max-calls", type=int, default=1500,
                        help="单轮调用次数上限（K4，超限中断留档）")
    parser.add_argument("--judge-model-id", default=None,
                        help="Judge（评分模型）显式覆盖；默认与生成模型同口径（DEV-28 模型策略-1）")
    args = parser.parse_args()

    # DEV-27 T5：共享调用预算（qa 阶段每题 consume(6)，judge 阶段每次 judge_call consume(1)）
    eval_judge_mod.BUDGET = eval_judge_mod.CallBudget(limit=args.max_calls)

    settings = get_settings(ROOT)  # DEV-28：走 get_settings 读项目根 .env（Token Plan 新调用方法）
    cfg = RealModelConfig.from_settings(settings)
    cfg.timeout_seconds = 180.0
    model_tag = ""
    if args.model_id:
        cfg.model_id = args.model_id
        model_tag = "_" + args.model_id.replace("/", "-")
        print(f"🔧 模型覆盖: {args.model_id}", flush=True)
    gw = RealModelGateway(cfg)
    # Judge 网关（DEV-28 模型策略-1：开发期一律 qwen3.8-flash、禁用 qwen3.7-plus，
    # Judge 与生成模型同口径保证 flash 口径 A/B 同条件对比；--judge-model-id 可显式覆盖，
    # 上线前 qwen3.7-plus 终测时通过该参数切回）
    judge_cfg = RealModelConfig.from_settings(settings)
    judge_cfg.timeout_seconds = 60.0
    judge_cfg.model_id = args.judge_model_id or cfg.model_id
    judge_gw = RealModelGateway(judge_cfg)
    print(f"🔧 Judge 模型: {judge_cfg.model_id}", flush=True)
    prompt_loader = PromptLoader(ROOT)

    sample_qids = None
    if args.sample_per_category:
        sample_qids = select_sample_qids(load_golden(), args.sample_per_category)
        print(f"🎲 抽样口径：每品类 {args.sample_per_category} 题，共 {len(sample_qids)} 题", flush=True)
        print(f"   抽样题号：{sample_qids}", flush=True)

    try:
        if args.stage in ("qa", "all"):
            run_qa_stage(gw, prompt_loader, limit=args.limit, sample_qids=sample_qids,
                         prompt_version=args.prompt_version, model_tag=model_tag)

        if args.stage in ("judge", "all"):
            if args.qa_outputs:
                qa_path = Path(args.qa_outputs)
            else:
                cands = sorted(p for p in DATA_DIR.glob("eval_qa_runs_*.json")
                               if "checkpoint" not in p.name)
                if not cands:
                    raise EvalInputError("找不到 QA 真实输出（eval_qa_runs_*.json），请先跑 --stage qa")
                qa_path = cands[-1]
            run_judge_stage(judge_gw, qa_path)
    except eval_judge_mod.BudgetExceeded as e:
        # DEV-27 T5：调用预算耗尽 → 中断留档（断点文件已逐题保存），退出码 2
        print(f"\n⛔ {e}", flush=True)
        print(f"   calls_used={eval_judge_mod.BUDGET.used}/{eval_judge_mod.BUDGET.limit}"
              f"（断点已留档，可用 --max-calls 提高上限后续跑）", flush=True)
        sys.exit(2)


if __name__ == "__main__":
    main()
