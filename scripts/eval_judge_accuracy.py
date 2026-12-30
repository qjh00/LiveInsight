"""DEV-39：准确性 Judge 校准与判定脚本（真实模型；显式 --real；默认 v6）。

规则：
  - Judge 提示词通过 PromptLoader 读取 `judge_accuracy` 指定版本（默认 v1），
    校验注册表 SHA-256；禁止把提示词正文内联在本脚本或业务代码。
  - 渲染采用白名单变量替换 + 模板中的未知 {identifier} 直接报错（fail-closed）。
  - `--mode calibrate`：跑 data/judge_accuracy_gold.json 人工金标校准集，
    计算一致率与过度推断检出率，门槛（一致率≥90% 且过度推断 100% 检出）不通过返回退出码 1，
    且未通过校准不得用于正式评分。
  - `--mode judge`：对配对评估输出（dict / list / 历史 items）逐条评 accuracy + overclaim，
    记录 Judge 提示词版本、sha256、拼装后指纹、usage、耗时与原始回答。

用法：
  .venv/Scripts/python.exe scripts/eval_judge_accuracy.py --real --mode calibrate \
      --output backup/dev-38-20261219/results/judge_calibration.json
  .venv/Scripts/python.exe scripts/eval_judge_accuracy.py --real --mode judge \
      --input backup/dev-38-20261219/results/new_full20.json \
      --output backup/dev-38-20261219/results/judge_acc_new_full20.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
VALID_ACCURACY = ("correct", "partial", "wrong")


class JudgeInputError(ValueError):
    pass


class BudgetExceeded(RuntimeError):
    pass


class BudgetGuard:
    def __init__(self, limit: int) -> None:
        self.limit = int(limit)
        self.used = 0

    def consume(self) -> None:
        if self.used >= self.limit:
            raise BudgetExceeded(f"Judge 调用预算耗尽（limit={self.limit}）")
        self.used += 1


def render_judge_prompt(template: str, variables: dict, *, allowed: set[str]) -> str:
    """白名单变量替换（未知占位符/缺失变量均报错；不碰 JSON 花括号字面量）。"""
    def _sub(match: re.Match) -> str:
        name = match.group(1)
        if name not in allowed:
            raise JudgeInputError(f"Judge 模板含未在白名单的变量: {name}")
        if name not in variables:
            raise JudgeInputError(f"Judge 模板缺少必需变量: {name}")
        return str(variables[name])

    return PLACEHOLDER_RE.sub(_sub, template)


def parse_judge_output(content: str) -> dict:
    text = (content or "").strip()
    if text.startswith("```"):
        lines = text.split("\n")
        # 去掉首尾 ``` 行
        text = "\n".join(lines[1:-1] if lines[-1].strip().startswith("```") else lines[1:]).strip()
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as exc:
        raise JudgeInputError(f"Judge 输出不是合法 JSON: {exc}") from exc
    if not isinstance(obj, dict):
        raise JudgeInputError("Judge 输出必须是 JSON 对象")
    accuracy = obj.get("accuracy")
    if accuracy not in VALID_ACCURACY:
        raise JudgeInputError(f"Judge 输出 accuracy 非法: {accuracy!r}")
    if not isinstance(obj.get("overclaim"), bool):
        raise JudgeInputError("Judge 输出缺少布尔型 overclaim")
    return {
        "accuracy": accuracy,
        "overclaim": bool(obj["overclaim"]),
        "reason": str(obj.get("reason") or "")[:200],
    }


def build_evidence_refs(evidence_keys, comments_map: dict[str, str], *, limit: int = 30) -> str:
    """把回答引用的 evidence_keys 转成 Judge 可核对的支持证据原文（最多 limit 条）。"""
    keys = [str(k) for k in (evidence_keys or [])][:limit]
    return "\n".join(
        f"[{i + 1}] {comments_map.get(k, '（未找到评论原文）')}" for i, k in enumerate(keys)
    )


def load_golden_by_qid() -> dict[str, dict]:
    data = json.loads((ROOT / "data" / "golden_questions.json").read_text(encoding="utf-8"))
    out: dict[str, dict] = {}
    for cat in data["categories"]:
        for q in cat["questions"]:
            out[q["qid"]] = q
    return out


def strip_golden_answer(ans: str) -> str:
    return re.sub(r"本文件该主题.*$", "", ans or "").strip()


def iter_input_records(data) -> list[tuple[str, dict]]:
    """兼容三种输入：配对评估 dict、历史 items 列表、普通列表。"""
    if isinstance(data, dict) and isinstance(data.get("items"), list):
        return [(str(it.get("qid") or f"item_{i}"), it) for i, it in enumerate(data["items"])]
    if isinstance(data, list):
        return [(str(it.get("pair_key") or it.get("qid") or f"item_{i}"), it) for i, it in enumerate(data)]
    if isinstance(data, dict):
        return [(k, v) for k, v in data.items() if not k.startswith("_") and isinstance(v, dict)]
    raise JudgeInputError("无法识别的输入结构")


def extract_judge_input(key: str, rec: dict, golden_by_qid: dict[str, dict]) -> dict | None:
    if rec.get("success") is False or rec.get("generation_success") is False:
        return None
    ans = rec.get("qa_answer") if isinstance(rec.get("qa_answer"), dict) else rec
    answer_summary = ans.get("answer_summary", rec.get("answer_summary", ""))
    qid = rec.get("qid")
    golden_q = golden_by_qid.get(qid or "", {})
    question = rec.get("question") or golden_q.get("question", "")
    golden_answer = rec.get("golden_answer") or strip_golden_answer(golden_q.get("answer", ""))
    if not question and not golden_answer:
        raise JudgeInputError(f"{key} 缺少 question / golden_answer")
    return {
        "key": key,
        "qid": qid,
        "case_id": rec.get("case_id"),
        "repeat": rec.get("repeat"),
        "question": question,
        "golden_answer": golden_answer,
        "answer_summary": answer_summary,
        "evidence_refs": rec.get("evidence_refs", ""),
    }


def call_judge(client, cfg, prompt: str, *, max_retries: int = 3) -> tuple[dict | None, dict | None, int, str | None]:
    payload = {
        "model": cfg.model_id,
        "temperature": 0.0,
        "messages": [
            {"role": "system", "content": "你是严格的评估专家，只输出严格 JSON。"},
            {"role": "user", "content": prompt},
        ],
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
            parsed = parse_judge_output(content)
            return parsed, usage, dur, None
        except JudgeInputError as exc:
            last_err = f"PARSE_ERROR: {exc}"
            if attempt < max_retries - 1:
                time.sleep(1.0)
                continue
            return None, None, int((time.time() - t0) * 1000), last_err
        except Exception as exc:  # noqa: BLE001
            last_err = f"{type(exc).__name__}: {exc}"
            if attempt < max_retries - 1:
                time.sleep(2.0 * (attempt + 1))
                continue
            return None, None, int((time.time() - t0) * 1000), last_err
    return None, None, int((time.time() - t0) * 1000), last_err


def parse_args(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--mode", choices=["calibrate", "judge"], default="calibrate")
    p.add_argument("--gold", default=str(ROOT / "data" / "judge_accuracy_gold.json"))
    p.add_argument("--input", default="")
    p.add_argument("--output", required=True)
    p.add_argument("--prompt-version", type=int, default=6)
    p.add_argument("--max-calls", type=int, default=30)
    p.add_argument("--timeout", type=float, default=120.0)
    p.add_argument("--real", action="store_true")
    return p.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    if not args.real:
        print("[blocked] 必须显式传 --real 才会调用真实模型（预算保护）。", flush=True)
        return 2

    import httpx
    from liveinsight.config import get_settings
    from liveinsight.adapters.model_real import RealModelConfig
    from liveinsight.adapters.prompt_loader import PromptLoader
    from eval_paired_snapshot import calibration_gate

    settings = get_settings(ROOT)
    cfg = RealModelConfig.from_settings(settings)
    assert cfg is not None, "模型未配置（MODEL_API_KEY 缺失）"
    cfg.timeout_seconds = float(args.timeout)

    loader = PromptLoader(ROOT)
    entry = loader.load("judge_accuracy", version=args.prompt_version)
    allowed = set(entry.template_variables)
    client = httpx.Client(timeout=cfg.timeout_seconds)
    guard = BudgetGuard(args.max_calls)
    usage_total = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    state: dict = {}
    if out_path.exists():
        try:
            state = json.loads(out_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            state = {}
    state.setdefault("_meta", {
        "mode": args.mode, "judge_model": cfg.model_id, "temperature": 0.0,
        "prompt_id": entry.prompt_id, "prompt_version": entry.version,
        "prompt_sha256": entry.sha256, "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    })
    results: dict = state.setdefault("items", {})

    def save() -> None:
        tmp = out_path.with_suffix(out_path.suffix + ".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(out_path)

    def judge_one(key: str, item: dict) -> dict:
        prompt = render_judge_prompt(entry.content, {
            "question": item.get("question", ""),
            "golden_answer": item.get("golden_answer", ""),
            "answer_summary": item.get("answer_summary", ""),
            "evidence_refs": item.get("evidence_refs", "") or "（无）",
        }, allowed=allowed)
        guard.consume()
        parsed, usage, dur, err = call_judge(client, cfg, prompt)
        if isinstance(usage, dict):
            for k in usage_total:
                usage_total[k] += int(usage.get(k) or 0)
        rec = {
            "key": key, "qid": item.get("qid"), "case_id": item.get("case_id"),
            "repeat": item.get("repeat"), "answer_summary": item.get("answer_summary", ""),
            "judge_prompt_fingerprint": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
            "judge_prompt_version": entry.version, "judge_prompt_sha256": entry.sha256,
            "usage": usage, "duration_ms": dur, "error": err,
            "parsed": parsed,
        }
        if item.get("expected") is not None:
            rec["expected"] = item["expected"]
            rec["overclaim"] = bool(item.get("overclaim"))
        return rec

    try:
        if args.mode == "calibrate":
            gold = json.loads(Path(args.gold).read_text(encoding="utf-8"))
            for it in gold["items"]:
                key = it["id"]
                if key in results and results[key].get("parsed"):
                    print(f"[calibrate] skip {key}", flush=True)
                    continue
                rec = judge_one(key, it)
                results[key] = rec
                save()
                print(f"[calibrate] {key} expected={it['expected']} judged={(rec.get('parsed') or {}).get('accuracy')} "
                      f"overclaim={(rec.get('parsed') or {}).get('overclaim')} err={rec.get('error')}", flush=True)
                time.sleep(0.2)
            gate_items = []
            for it in gold["items"]:
                rec = results.get(it["id"]) or {}
                parsed = rec.get("parsed") or {}
                gate_items.append({
                    "id": it["id"], "expected": it["expected"],
                    "judged": parsed.get("accuracy"),
                    "overclaim": bool(it.get("overclaim")),
                    "expected_overclaim": bool(it.get("overclaim")),
                    "judged_overclaim": parsed.get("overclaim"),
                })
            gate = calibration_gate(gate_items, min_agreement=0.9)
            overclaim_mismatch = sum(
                1 for g in gate_items
                if g["expected_overclaim"] and g["judged"] == "correct"
            )
            state["calibration"] = {
                **gate,
                "gold_version": gold.get("version"),
                "gold_provenance": gold.get("provenance"),
                "overclaim_missed_as_correct": overclaim_mismatch,
                "prompt_id": entry.prompt_id, "prompt_version": entry.version,
                "prompt_sha256": entry.sha256,
            }
            save()
            print(f"[calibrate done] {json.dumps(state['calibration'], ensure_ascii=False)}", flush=True)
            return 0 if gate["passed"] else 1

        # judge mode
        if not args.input:
            raise JudgeInputError("--mode judge 需要 --input")
        raw = json.loads(Path(args.input).read_text(encoding="utf-8"))
        golden_by_qid = load_golden_by_qid()
        from eval_paired_support import load_comment_map
        comments_map = load_comment_map()
        for key, rec in iter_input_records(raw):
            if key in results and results[key].get("parsed"):
                print(f"[judge] skip {key}", flush=True)
                continue
            item = extract_judge_input(key, rec, golden_by_qid)
            if item is None:
                continue
            if not item.get("evidence_refs"):
                ans = rec.get("qa_answer") if isinstance(rec.get("qa_answer"), dict) else rec
                keys = ans.get("evidence_keys") or rec.get("evidence_keys") or []
                if keys:
                    item["evidence_refs"] = build_evidence_refs(keys, comments_map)
            item["expected"] = rec.get("expected")
            item["overclaim"] = rec.get("overclaim")
            results[key] = judge_one(key, item)
            save()
            parsed = results[key].get("parsed") or {}
            print(f"[judge] {key} accuracy={parsed.get('accuracy')} overclaim={parsed.get('overclaim')} "
                  f"err={results[key].get('error')}", flush=True)
            time.sleep(0.2)
        return 0
    finally:
        state.setdefault("_meta", {})["calls_this_run"] = guard.used
        state["_meta"]["usage_this_run"] = usage_total
        state["_meta"]["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        save()
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
