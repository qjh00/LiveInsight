"""DEV-39：配对 QA 结果的支持率 Judge（2 轮保守 grade，Judge 提示词外置并可版本化）。

说明：
  - 支持率提示词通过 PromptLoader 读取 `judge_support` 指定版本（默认 v1，校验注册表 SHA-256），
    禁止把提示词正文内联在本脚本；白名单变量渲染 + 未知/缺失变量 fail-closed。
  - 每题 2 轮、temperature=0.0、full>partial>none 取最低档；evidence_keys 为空归 correct_refusal。
  - `--mode calibrate`：跑 data/judge_support_gold.json 金标校准集，计算一致率与
    overclaim 非 full 检出率（门槛：一致率≥90% 且 overclaim 100% 检出），未通过返回退出码 1。
  - `--mode judge`：对配对评估输出逐条判 citation_support，按 pair_key 落盘，old/new 可配对比较。
  - 显式 `--real` 才调用真实模型（预算保护）。

用法：
  .venv/Scripts/python.exe scripts/eval_paired_support.py --real --mode calibrate \
      --prompt-version 1 --output backup/dev-39-20261219/results/judge_support_calibration.json
  .venv/Scripts/python.exe scripts/eval_paired_support.py --real --mode judge --prompt-version 1 \
      --input backup/dev-39-20261219/results/new_full20.json \
      --output backup/dev-39-20261219/results/judge_support_new_full20.json --max-calls 120
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from eval_judge_accuracy import JudgeInputError, render_judge_prompt  # noqa: E402

CSV_DIR = ROOT / "评论模拟数据" / "电商直播20种类型_100000条模拟评论"
CATEGORY_FILE_MAP = {
    "女装": "01_女装_5000条评论.csv",
    "食品零食": "05_食品零食_5000条评论.csv",
    "美妆护肤": "08_美妆护肤_5000条评论.csv",
    "数码电子": "16_数码电子_5000条评论.csv",
    "家用电器": "17_家用电器_5000条评论.csv",
}
SUPPORT_GRADES = ("full", "partial", "none")
_SUPPORT_ORDER = {"none": 0, "partial": 1, "full": 2}


class BudgetExceeded(RuntimeError):
    pass


def render_support_prompt(template: str, variables: dict, *, allowed: set[str]) -> str:
    """白名单变量渲染（未知/缺失变量抛 ValueError / JudgeInputError）。"""
    return render_judge_prompt(template, variables, allowed=allowed)


def conservative_grade(grades: list[str]) -> str:
    """2 轮保守取最低档：none < partial < full。"""
    if not grades:
        raise ValueError("grades 不能为空")
    for g in grades:
        if g not in _SUPPORT_ORDER:
            raise ValueError(f"非法支持档位: {g!r}")
    return min(grades, key=lambda g: _SUPPORT_ORDER[g])


def parse_support_output(content: str) -> dict:
    """解析并校验支持率 Judge 输出（citation_support 必须合法；score 若提供须为 1-5 整数）。"""
    text = (content or "").strip()
    if text.startswith("```"):
        lines = text.split("\n")
        text = "\n".join(lines[1:-1] if lines[-1].strip().startswith("```") else lines[1:]).strip()
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"支持率 Judge 输出不是合法 JSON: {exc}") from exc
    if not isinstance(obj, dict):
        raise ValueError("支持率 Judge 输出必须是 JSON 对象")
    grade = obj.get("citation_support")
    if grade not in SUPPORT_GRADES:
        raise ValueError(f"非法 citation_support: {grade!r}")
    score = obj.get("score")
    if score is not None and score != "":
        if isinstance(score, bool) or not isinstance(score, int) or not (1 <= score <= 5):
            raise ValueError(f"非法 score: {score!r}")
    else:
        score = None
    return {
        "citation_support": grade,
        "score": score,
        "notes": str(obj.get("notes") or "")[:80],
    }


def support_calibration_gate(items: list[dict], *, min_agreement: float = 0.9) -> dict:
    """支持率金标校准门禁：一致率 ≥ min_agreement 且 overclaim 样本 100% 非 full。

    items 每项：{"id", "expected": full/partial/none, "judged": ..., "overclaim": bool}
    overclaim=True 表示含正向编造/范围扩张/询问→断言，Judge 判 full 即漏检。
    """
    total = len(items)
    if total == 0:
        return {"n": 0, "agreement_rate": None, "overclaim_recall": None, "passed": False}
    agree = sum(1 for it in items if it.get("judged") == it.get("expected"))
    over = [it for it in items if it.get("overclaim")]
    if over:
        caught = sum(1 for it in over if it.get("judged") in ("partial", "none"))
        recall = round(caught / len(over), 4)
    else:
        caught = 0
        recall = 1.0
    agreement = round(agree / total, 4)
    return {
        "n": total,
        "agree": agree,
        "agreement_rate": agreement,
        "overclaim_total": len(over),
        "overclaim_caught": caught,
        "overclaim_recall": recall,
        "min_agreement": min_agreement,
        "passed": bool(agreement >= min_agreement and recall >= 1.0),
    }


def load_comment_map() -> dict[str, str]:
    mapping: dict[str, str] = {}
    for cat_name, fn in CATEGORY_FILE_MAP.items():
        path = CSV_DIR / fn
        with open(path, encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                mid = row.get("msg_id")
                if mid and mid not in mapping:
                    mapping[mid] = (row.get("content") or "").strip()
    golden = json.loads((ROOT / "data" / "golden_questions.json").read_text(encoding="utf-8"))
    for cat in golden["categories"]:
        for q in cat["questions"]:
            for kc in q.get("key_comments") or []:
                mapping.setdefault(kc["msg_id"], (kc.get("content") or "").strip())
    return mapping


def call_json(client, cfg, prompt: str, system: str, *, max_retries: int = 3):
    payload = {
        "model": cfg.model_id,
        "temperature": 0.0,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        "response_format": {"type": "json_object"},
    }
    headers = {"Authorization": f"Bearer {cfg.api_key}", "Content-Type": "application/json"}
    t0 = time.time()
    last_err = None
    for attempt in range(max_retries):
        try:
            resp = client.post(cfg.base_url, headers=headers, json=payload)
            dur = int((time.time() - t0) * 1000)
            if resp.status_code != 200:
                last_err = f"HTTP {resp.status_code}: {resp.text[:120]}"
                if attempt < max_retries - 1:
                    time.sleep(2.0 * (attempt + 1))
                    continue
                return None, None, dur, last_err
            body = resp.json()
            usage = body.get("usage")
            content = (body["choices"][0]["message"]["content"] or "").strip()
            try:
                parsed = parse_support_output(content)
            except ValueError as exc:
                last_err = f"PARSE_ERROR: {exc}"
                if attempt < max_retries - 1:
                    time.sleep(1.0)
                    continue
                return None, usage, dur, last_err
            return parsed, usage, dur, None
        except Exception as exc:  # noqa: BLE001
            last_err = f"{type(exc).__name__}: {exc}"
            if attempt < max_retries - 1:
                time.sleep(2.0 * (attempt + 1))
                continue
            return None, None, int((time.time() - t0) * 1000), last_err
    return None, None, int((time.time() - t0) * 1000), last_err


def iter_records(raw: dict) -> list[tuple[str, dict]]:
    if isinstance(raw, dict) and isinstance(raw.get("items"), list):
        return [(str(it.get("pair_key") or it.get("qid") or f"item_{i}"), it) for i, it in enumerate(raw["items"])]
    if isinstance(raw, dict):
        return [(k, v) for k, v in raw.items() if not k.startswith("_") and isinstance(v, dict)]
    raise ValueError("不支持的输入结构")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["judge", "calibrate"], default="judge")
    ap.add_argument("--input", default="")
    ap.add_argument("--gold", default=str(ROOT / "data" / "judge_support_gold.json"))
    ap.add_argument("--output", required=True)
    ap.add_argument("--prompt-version", type=int, default=1)
    ap.add_argument("--max-calls", type=int, default=120)
    ap.add_argument("--timeout", type=float, default=120.0)
    ap.add_argument("--real", action="store_true")
    args = ap.parse_args(argv)
    if not args.real:
        print("[blocked] 必须显式传 --real 才会调用真实模型（预算保护）。", flush=True)
        return 2

    import httpx
    from liveinsight.config import get_settings
    from liveinsight.adapters.model_real import RealModelConfig
    from liveinsight.adapters.prompt_loader import PromptLoader
    from eval_qa_support import detect_refusal_summary

    settings = get_settings(ROOT)
    cfg = RealModelConfig.from_settings(settings)
    assert cfg is not None, "模型未配置（MODEL_API_KEY 缺失）"
    cfg.timeout_seconds = float(args.timeout)
    loader = PromptLoader(ROOT)
    entry = loader.load("judge_support", version=args.prompt_version)
    allowed = set(entry.template_variables)
    client = httpx.Client(timeout=cfg.timeout_seconds)
    comments = load_comment_map() if args.mode == "judge" else {}

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    state: dict = {}
    if out_path.exists():
        try:
            state = json.loads(out_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            state = {}
    state.setdefault("_meta", {
        "mode": args.mode,
        "judge_model": cfg.model_id, "temperature": 0.0,
        "prompt_id": entry.prompt_id, "prompt_version": entry.version,
        "prompt_sha256": entry.sha256,
        "support_prompt_sha256": entry.sha256,
        "rule": "2 轮保守取最低档（full>partial>none 取最低）；正确拒答不计入分母",
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    })
    items: dict = state.setdefault("items", {})
    used = 0
    usage_total = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

    def save() -> None:
        tmp = out_path.with_suffix(out_path.suffix + ".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(out_path)

    def run_two_rounds(key: str, rec_out: dict, question: str, answer_summary: str, evidence_texts: str) -> None:
        nonlocal used
        rounds = []
        for round_no in (1, 2):
            if used >= args.max_calls:
                raise BudgetExceeded(f"调用预算耗尽（limit={args.max_calls}）")
            used += 1
            prompt = render_support_prompt(entry.content, {
                "question": question,
                "answer_summary": answer_summary,
                "evidence_texts": evidence_texts,
            }, allowed=allowed)
            parsed, usage, dur, err = call_json(client, cfg, prompt, "你是评审专家。输出严格 JSON。")
            if isinstance(usage, dict):
                for k in usage_total:
                    usage_total[k] += int(usage.get(k) or 0)
            rec_out["usage"].append({"round": round_no, "usage": usage, "duration_ms": dur, "error": err})
            if parsed is None:
                rec_out["errors"].append({"stage": f"round{round_no}", "error": err})
                continue
            rounds.append({
                "round": round_no, "grade": parsed["citation_support"],
                "score": parsed.get("score"), "notes": parsed.get("notes", ""),
            })
            time.sleep(0.2)
        if len(rounds) < 2:
            rec_out.update({"grade": None, "judge_status": "partial_failure", "rounds": rounds})
        else:
            rec_out.update({
                "grade": conservative_grade([r["grade"] for r in rounds]),
                "judge_status": "complete", "rounds": rounds,
            })
        rec_out["support_prompt_version"] = entry.version
        rec_out["support_prompt_sha256"] = entry.sha256
        rec_out["support_prompt_fingerprint"] = hashlib.sha256(
            render_support_prompt(entry.content, {
                "question": question, "answer_summary": answer_summary, "evidence_texts": evidence_texts,
            }, allowed=allowed).encode("utf-8")
        ).hexdigest()

    try:
        if args.mode == "calibrate":
            gold = json.loads(Path(args.gold).read_text(encoding="utf-8"))
            for it in gold["items"]:
                key = it["id"]
                if key in items and items[key].get("judge_status") == "complete":
                    print(f"[support-cal] skip {key}", flush=True)
                    continue
                rec_out = {
                    "key": key, "question": it.get("question", ""),
                    "answer_summary": it.get("answer_summary", ""),
                    "evidence_texts": it.get("evidence_texts", ""),
                    "expected": it.get("expected"), "overclaim": bool(it.get("overclaim")),
                    "rounds": [], "errors": [], "usage": [],
                }
                run_two_rounds(key, rec_out, rec_out["question"], rec_out["answer_summary"], rec_out["evidence_texts"])
                items[key] = rec_out
                save()
                print(f"[support-cal] {key} expected={rec_out['expected']} judged={rec_out.get('grade')} "
                      f"overclaim={rec_out['overclaim']} rounds={[r['grade'] for r in rec_out.get('rounds', [])]}",
                      flush=True)
            gate_items = []
            for it in gold["items"]:
                rec = items.get(it["id"]) or {}
                gate_items.append({
                    "id": it["id"], "expected": it["expected"], "judged": rec.get("grade"),
                    "overclaim": bool(it.get("overclaim")),
                })
            gate = support_calibration_gate(gate_items, min_agreement=0.9)
            state["calibration"] = {
                **gate,
                "gold_version": gold.get("version"),
                "gold_provenance": gold.get("provenance"),
                "prompt_id": entry.prompt_id, "prompt_version": entry.version,
                "prompt_sha256": entry.sha256,
            }
            save()
            print(f"[support-cal done] {json.dumps(state['calibration'], ensure_ascii=False)}", flush=True)
            return 0 if gate["passed"] else 1

        if not args.input:
            raise ValueError("--mode judge 需要 --input")
        raw = json.loads(Path(args.input).read_text(encoding="utf-8"))
        for key, rec in iter_records(raw):
            if key in items and items[key].get("judge_status") == "complete":
                continue
            if rec.get("success") is False:
                continue
            ans = rec.get("qa_answer") if isinstance(rec.get("qa_answer"), dict) else rec
            answer_summary = ans.get("answer_summary", rec.get("answer_summary", ""))
            keys = list(ans.get("evidence_keys") or rec.get("evidence_keys") or [])
            question = rec.get("question", "")
            rec_out = {
                "key": key, "qid": rec.get("qid"), "case_id": rec.get("case_id"),
                "repeat": rec.get("repeat"), "question": question, "answer_summary": answer_summary,
                "evidence_keys": keys, "rounds": [], "errors": [], "usage": [],
            }
            if not keys:
                rec_out.update({
                    "grade": "correct_refusal", "judge_status": "complete",
                    "refusal_summary_flag": detect_refusal_summary(answer_summary, keys),
                })
                items[key] = rec_out
                save()
                print(f"[support] {key} correct_refusal", flush=True)
                continue
            evidence_texts = "\n".join(
                f"[{i+1}] {comments.get(k, '（未找到评论原文）')}" for i, k in enumerate(keys)
            )
            run_two_rounds(key, rec_out, question, answer_summary, evidence_texts)
            items[key] = rec_out
            save()
            print(f"[support] {key} grade={rec_out['grade']} rounds={[r['grade'] for r in rec_out.get('rounds', [])]}",
                  flush=True)
        return 0
    finally:
        state.setdefault("_meta", {})["calls_this_run"] = used
        state["_meta"]["usage_this_run"] = usage_total
        state["_meta"]["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        save()
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
