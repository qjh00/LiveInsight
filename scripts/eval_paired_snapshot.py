"""DEV-38：拼装后 Prompt 指纹 + 快照配对评估机制（可复用于 old/new 隔离进程）。

设计：
  - 纯函数（单测覆盖）：build_golden_snapshot / snapshot_fingerprint / pair_key /
    BudgetGuard / calibration_gate。
  - 真实运行必须显式传 --real；默认拒绝调用真实模型，避免误触发预算。
  - 旧/新版本通过 --src-root 分进程隔离（避免同名 liveinsight 包串用）；
    提示词版本通过 --prompt-versions 显式指定（如 qa_map=9,qa_reduce=9），
    因此候选版本可保持 registry status=experimental 先评估、后切 active。
  - 输出按 pair key（case#repeat，跨版本一致）落盘，记录：
    snapshot_keys_sha256、模板 sha256 + 拼装后 prompt sha256、usage、耗时、
    原始回答、引用非法 key、Map evidence_keys 数量、是否触发 Reduce 裁剪。

用法（真实模型，单独进程运行）：
  .venv/Scripts/python.exe scripts/eval_paired_snapshot.py --real --label new --phase qa_small \
      --repeats 3 --prompt-versions qa_map=9,qa_reduce=9 --output backup/dev-38-20261219/results/new_qa_small.json
  .venv/Scripts/python.exe scripts/eval_paired_snapshot.py --real --label old \
      --src-root backup/ai-evals-20261219/old_src --phase qa_small --repeats 3 \
      --prompt-versions qa_map=8,qa_reduce=8 --output backup/dev-38-20261219/results/old_qa_small.json
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

ROOT = Path(__file__).resolve().parents[1]
GOLDEN_FILE = ROOT / "data" / "golden_questions.json"
CSV_DIR = ROOT / "评论模拟数据" / "电商直播20种类型_100000条模拟评论"
CATEGORY_FILE_MAP = {
    "女装": "01_女装_5000条评论.csv",
    "食品零食": "05_食品零食_5000条评论.csv",
    "美妆护肤": "08_美妆护肤_5000条评论.csv",
    "数码电子": "16_数码电子_5000条评论.csv",
    "家用电器": "17_家用电器_5000条评论.csv",
}
QA_CASE_IDS = ["女装-01", "食品零食-02", "美妆护肤-02", "数码电子-01", "家用电器-01"]
DEFAULT_SMALL_CASES = QA_CASE_IDS + ["boundary_女装-01_tail_keys"]
BASE_TS = 1767225600.0


# ============================================================
# 纯函数（单测覆盖）
# ============================================================

class BudgetExceeded(RuntimeError):
    pass


class BudgetGuard:
    """真实模型调用次数守卫（超过上限立即抛错，不静默继续烧预算）。"""

    def __init__(self, limit: int) -> None:
        self.limit = int(limit)
        self.used = 0

    def consume(self) -> None:
        if self.used >= self.limit:
            raise BudgetExceeded(f"调用预算耗尽（limit={self.limit}）")
        self.used += 1


def snapshot_fingerprint(keys: list[str]) -> str:
    """快照 key 列表指纹（保持顺序，规范 JSON；old/new 必须一致）。"""
    return hashlib.sha256(json.dumps(list(keys), ensure_ascii=False).encode("utf-8")).hexdigest()


def pair_key(case_id: str, repeat: int) -> str:
    """跨版本配对键：同一 case 同一 repeat 在 old/new 必须生成相同 key。"""
    return f"{case_id}#r{int(repeat)}"


def build_golden_snapshot(question: dict, *, base_ts: float = BASE_TS) -> list[dict]:
    """由黄金问题 key_comments 构建确定性 40 条快照（时间戳确定性递增）。"""
    out: list[dict] = []
    for i, kc in enumerate(question.get("key_comments") or []):
        out.append({
            "comment_id": kc["msg_id"],
            "selection_key": kc["msg_id"],
            "occurred_at": base_ts + i * 2.0,
            "content": kc["content"],
            "user_id": "",
        })
    return out


def calibration_gate(items: list[dict], *, min_agreement: float = 0.9) -> dict:
    """Judge 金标校准门禁：一致率 ≥ min_agreement 且过度推断 100% 检出。

    items 每项：{"id", "expected": correct/partial/wrong, "judged": ..., "overclaim": bool}
    overclaim=True 表示该样本含询问→断言过度推断，Judge 判 correct 即漏检。
    """
    total = len(items)
    if total == 0:
        return {"n": 0, "agreement_rate": None, "overclaim_recall": None, "passed": False}
    agree = sum(1 for it in items if it.get("judged") == it.get("expected"))
    over = [it for it in items if it.get("overclaim")]
    if over:
        caught = sum(1 for it in over if it.get("judged") in ("partial", "wrong"))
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


def combine_fingerprints(chunk_hashes: dict[int, str]) -> str:
    ordered = sorted(((int(k), str(v)) for k, v in chunk_hashes.items()), key=lambda kv: kv[0])
    canonical = "\n".join(f"{k}:{v}" for k, v in ordered)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def prompt_sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def strip_golden_answer(ans: str) -> str:
    return re.sub(r"本文件该主题.*$", "", ans or "").strip()


def load_golden() -> dict:
    return json.loads(GOLDEN_FILE.read_text(encoding="utf-8"))


def index_golden(golden: dict) -> dict[str, tuple[str, dict]]:
    idx: dict[str, tuple[str, dict]] = {}
    for cat in golden["categories"]:
        for q in cat["questions"]:
            idx[q["qid"]] = (cat["category"], q)
    return idx


def build_boundary_snapshot(by_qid: dict[str, tuple[str, dict]]) -> list[dict]:
    """前 30 条为食品零食-02 干扰评论，第 31-40 位为女装-01 关键评论。"""
    _, distractor = by_qid["食品零食-02"]
    _, target = by_qid["女装-01"]
    comments: list[dict] = []
    for i, kc in enumerate((distractor.get("key_comments") or [])[:30]):
        comments.append({
            "comment_id": kc["msg_id"], "selection_key": kc["msg_id"],
            "occurred_at": BASE_TS + i * 2.0, "content": kc["content"], "user_id": "",
        })
    for j, kc in enumerate((target.get("key_comments") or [])[:10]):
        comments.append({
            "comment_id": kc["msg_id"], "selection_key": kc["msg_id"],
            "occurred_at": BASE_TS + (30 + j) * 2.0, "content": kc["content"], "user_id": "",
        })
    return comments


def build_theme_snapshot(golden: dict) -> list[dict]:
    """女装品类全部 20 题 key_comments 去重（历史口径 800 条 / 1 块）。"""
    cat = golden["categories"][0]
    seen: set[str] = set()
    out: list[dict] = []
    for q in cat["questions"]:
        for kc in q.get("key_comments") or []:
            if kc["msg_id"] in seen:
                continue
            seen.add(kc["msg_id"])
            out.append({
                "comment_id": kc["msg_id"], "selection_key": kc["msg_id"],
                "occurred_at": BASE_TS + len(out) * 2.0, "content": kc["content"], "user_id": "",
            })
    return out


def load_csv_comments(cat_name: str) -> list[dict]:
    path = CSV_DIR / CATEGORY_FILE_MAP[cat_name]
    out: list[dict] = []
    with open(path, encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            ts_raw = row.get("server_ts") or row.get("recv_at") or "1767225600"
            try:
                occurred_at = float(ts_raw)
            except ValueError:
                occurred_at = BASE_TS
            out.append({
                "comment_id": row["msg_id"], "selection_key": row["msg_id"],
                "occurred_at": occurred_at, "content": row["content"],
                "user_id": row.get("user_id", ""),
            })
    return out


def full20_questions(golden: dict) -> list[tuple[str, dict]]:
    """旧版全量 20 题口径：每品类前 4 题（数据文件历史 20 题一致）。"""
    out: list[tuple[str, dict]] = []
    for cat in golden["categories"]:
        for q in cat["questions"][:4]:
            out.append((cat["category"], q))
    return out


def merge_usage(usages: list) -> dict | None:
    total = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    seen = False
    for u in usages:
        if isinstance(u, dict):
            seen = True
            for k in total:
                total[k] += int(u.get(k) or 0)
    return total if seen else None


def result_record(res, *, prompt_text: str = "", template_sha: str = "", prompt_version=None) -> dict:
    parsed = None
    if getattr(res, "parsed", None) is not None:
        try:
            parsed = res.parsed.model_dump()
        except Exception:  # noqa: BLE001
            parsed = None
    return {
        "success": bool(res.success),
        "error_kind": (getattr(res.error_kind, "value", str(res.error_kind)) if getattr(res, "error_kind", None) else None),
        "error_detail": getattr(res, "error_detail", None),
        "attempts": int(getattr(res, "attempts", 1) or 1),
        "duration_ms": int(getattr(res, "duration_ms", 0) or 0),
        "model_id": getattr(res, "model_id", None),
        "usage": getattr(res, "usage", None),
        "prompt_chars": len(prompt_text),
        "prompt_version": prompt_version,
        "template_sha256": template_sha,
        "assembled_prompt_sha256": prompt_sha(prompt_text) if prompt_text else None,
        "parsed": parsed,
    }


# ============================================================
# CLI / 真实运行
# ============================================================

def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser()
    p.add_argument("--label", default="new", help="输出标识（old/new 或诊断变体名）")
    p.add_argument("--src-root", default="", help="隔离源码根目录（默认仓库 src）")
    p.add_argument("--phase", choices=["qa_small", "theme", "reduce20", "full20", "small_diag"], required=True)
    p.add_argument("--repeats", type=int, default=3)
    p.add_argument("--prompt-versions", default="", help="如 qa_map=9,qa_reduce=9,theme_map=6,theme_merge=5")
    p.add_argument("--output", required=True)
    p.add_argument("--max-calls", type=int, default=80)
    p.add_argument("--timeout", type=float, default=180.0)
    p.add_argument("--real", action="store_true", help="显式确认调用真实模型（必须，防误触发预算）")
    p.add_argument("--map-concurrency", type=int, default=5)
    p.add_argument("--question-concurrency", type=int, default=2)
    p.add_argument("--diag-case", default="家用电器-01")
    p.add_argument("--cases", default="", help="可选：仅运行指定 qid 列表（逗号分隔，qa_small 定向诊断用）")
    return p.parse_args(argv)


def parse_overrides(raw: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        k, v = part.split("=", 1)
        out[k.strip()] = int(v)
    return out


class VersionedLoader:
    def __init__(self, base, overrides: dict[str, int]) -> None:
        self._base = base
        self._overrides = overrides

    def load(self, prompt_id: str, version=None):
        if version is None and prompt_id in self._overrides:
            version = self._overrides[prompt_id]
        return self._base.load(prompt_id, version=version)


def main(argv=None) -> int:
    args = parse_args(argv)
    if not args.real:
        print("[blocked] 必须显式传 --real 才会调用真实模型（预算保护）。", flush=True)
        return 2

    src_root = Path(args.src_root).resolve() if args.src_root else (ROOT / "src")
    assert src_root.exists(), f"src-root 不存在: {src_root}"
    sys.path.insert(0, str(src_root))
    # 隔离导入：确保从指定 src-root 导入 liveinsight
    for name in list(sys.modules):
        if name == "liveinsight" or name.startswith("liveinsight."):
            del sys.modules[name]

    from liveinsight.config import get_settings
    from liveinsight.adapters.model_real import RealModelConfig, RealModelGateway
    from liveinsight.adapters.prompt_loader import PromptLoader
    from liveinsight.domain.prompt_assembler import assemble_map_prompt, assemble_reduce_prompt
    from liveinsight.domain.model_contract import (
        QAMapOutput, QAMergeOutput, ThemeMapOutput, ThemeMergeOutput,
    )
    from liveinsight.domain.chunking import chunk_plan
    import liveinsight

    assert str(src_root) in str(Path(liveinsight.__file__).resolve()), (
        f"导入路径不符: {liveinsight.__file__} 应在 {src_root} 下"
    )
    try:
        from liveinsight.application.analysis_pipeline import _slim_map_output_for_reduce
    except ImportError:
        _slim_map_output_for_reduce = None

    settings = get_settings(ROOT)
    cfg = RealModelConfig.from_settings(settings)
    assert cfg is not None, "真实模型未配置（MODEL_API_KEY 缺失）"
    cfg.timeout_seconds = float(args.timeout)
    gateway = RealModelGateway(cfg)
    loader = VersionedLoader(PromptLoader(ROOT), parse_overrides(args.prompt_versions))
    golden = load_golden()
    by_qid = index_golden(golden)
    guard = BudgetGuard(args.max_calls)
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    state: dict = {}
    if output_path.exists():
        try:
            state = json.loads(output_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            state = {}
    state.setdefault("_meta", {
        "label": args.label, "phase": args.phase, "src_root": str(src_root),
        "prompt_overrides": parse_overrides(args.prompt_versions),
        "model_id": cfg.model_id, "temperature": cfg.temperature,
        "timeout": cfg.timeout_seconds, "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    })
    usage_total = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

    def save() -> None:
        tmp = output_path.with_suffix(output_path.suffix + ".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(output_path)

    def call_structured(prompt: str, schema, **kwargs):
        guard.consume()
        res = gateway.call_structured(prompt_text=prompt, output_schema=schema, **kwargs)
        if res.usage:
            for k in usage_total:
                usage_total[k] += int(res.usage.get(k) or 0)
        return res

    def prompt_entry(prompt_id: str):
        return loader.load(prompt_id)

    def map_outputs_for_reduce(map_parsed_list) -> tuple[list[str], bool]:
        slim_used = False
        out = []
        for m in map_parsed_list:
            dump = m.model_dump()
            if _slim_map_output_for_reduce is not None:
                dump2 = _slim_map_output_for_reduce(dump)
                if dump2 != dump:
                    slim_used = True
                dump = dump2
            out.append(json.dumps(dump, ensure_ascii=False))
        return out, slim_used

    # ---------------- QA 单次运行 ----------------
    def run_qa(case_id: str, qid: str, comments_provider, question: str, golden_answer: str,
               repeat: int, snapshot_id: str) -> dict:
        comments = comments_provider()
        keys = [c["selection_key"] for c in comments]
        key_set = set(keys)
        preview_set = set(keys[:30])
        plan = chunk_plan(len(comments), target=1000, cap=1200, max_chunks=20)
        t0 = time.time()
        map_entry = prompt_entry("qa_map")
        map_prompts = []
        for i, (s, e) in enumerate(plan.ranges):
            chunk = comments[s:e]
            chunk_keys = [c["selection_key"] for c in chunk]
            p = assemble_map_prompt(
                template=map_entry.content,
                chunk_comments=chunk,
                selection_keys_in_chunk=chunk_keys,
                snapshot_id=snapshot_id,
                chunk_index=i + 1,
                chunk_count=plan.chunk_count,
                user_question=question,
            )
            map_prompts.append(p)

        def call_map(i: int):
            s, e = plan.ranges[i]
            chunk = comments[s:e]
            p = map_prompts[i]
            res = call_structured(
                p, QAMapOutput,
                chunk_no=str(i + 1), chunk_count=plan.chunk_count,
                prompt_id="qa_map", prompt_version=map_entry.version,
            )
            return i + 1, p, result_record(
                res, prompt_text=p, template_sha=map_entry.sha256, prompt_version=map_entry.version,
            )

        map_records: list[dict] = [{} for _ in plan.ranges]
        map_parsed = []
        failed_stage = None
        error_kind = None
        with ThreadPoolExecutor(max_workers=max(1, min(args.map_concurrency, plan.chunk_count))) as ex:
            futs = [ex.submit(call_map, i) for i in range(plan.chunk_count)]
            for fut in as_completed(futs):
                cn, p, rec = fut.result()
                map_records[cn - 1] = rec
                if rec["success"]:
                    # 重新解析 record 内 parsed dict 为 schema 对象供 Reduce 使用
                    map_parsed.append((cn, QAMapOutput.model_validate(rec["parsed"])))
                elif failed_stage is None:
                    failed_stage = "map"
                    error_kind = rec.get("error_kind")
        map_fps = {i + 1: rec.get("assembled_prompt_sha256") for i, rec in enumerate(map_records) if rec.get("assembled_prompt_sha256")}

        base = {
            "label": args.label, "case_id": case_id, "qid": qid, "question": question,
            "golden_answer": golden_answer, "repeat": repeat, "pair_key": pair_key(case_id, repeat),
            "snapshot_id": snapshot_id, "snapshot_comment_count": len(comments),
            "chunk_count": plan.chunk_count, "snapshot_keys_sha256": snapshot_fingerprint(keys),
            "map_prompt_versions": map_entry.version,
            "map_template_sha256": map_entry.sha256,
            "map_prompt_fingerprints": [rec.get("assembled_prompt_sha256") for rec in map_records],
            "map_assembled_sha256": combine_fingerprints(map_fps) if map_fps else None,
            "map_prompt_chars": [len(p) for p in map_prompts],
            "map_calls": map_records,
            "success": failed_stage is None, "failed_stage": failed_stage, "error_kind": error_kind,
            "reduce_prompt_version": None, "reduce_template_sha256": None,
            "reduce_prompt_fingerprint": None, "reduce_prompt_chars": None,
            "reduce_call": None, "qa_answer": None, "citation_invalid_keys": [],
            "cited_outside_preview": [], "map_evidence_counts": [],
            "slim_triggered": False, "wall_ms": 0,
            "usage_total": merge_usage([rec.get("usage") for rec in map_records]),
        }
        if failed_stage is not None:
            base["wall_ms"] = int((time.time() - t0) * 1000)
            return base

        map_parsed.sort(key=lambda x: x[0])
        map_dumps = [m.model_dump() for _, m in map_parsed]
        base["map_evidence_counts"] = [
            [len(a.get("evidence_keys") or []) for a in (d.get("answers") or [])]
            for d in map_dumps
        ]
        reduce_entry = prompt_entry("qa_reduce")
        map_outputs_str, slim_used = map_outputs_for_reduce([m for _, m in map_parsed])
        base["slim_triggered"] = slim_used
        reduce_prompt = assemble_reduce_prompt(
            template=reduce_entry.content,
            map_outputs=map_outputs_str,
            snapshot_id=snapshot_id,
            chunk_count=plan.chunk_count,
            user_question=question,
        )
        res = call_structured(
            reduce_prompt, QAMergeOutput, chunk_no="reduce", chunk_count=plan.chunk_count,
            prompt_id="qa_reduce", prompt_version=reduce_entry.version,
        )
        reduce_rec = result_record(
            res, prompt_text=reduce_prompt, template_sha=reduce_entry.sha256,
            prompt_version=reduce_entry.version,
        )
        base.update({
            "reduce_prompt_version": reduce_entry.version,
            "reduce_template_sha256": reduce_entry.sha256,
            "reduce_prompt_fingerprint": prompt_sha(reduce_prompt),
            "reduce_prompt_chars": len(reduce_prompt),
            "reduce_call": reduce_rec,
            "usage_total": merge_usage(
                [rec.get("usage") for rec in map_records] + [reduce_rec.get("usage")]
            ),
        })
        if not res.success:
            base["success"] = False
            base["failed_stage"] = "reduce"
            base["error_kind"] = reduce_rec.get("error_kind")
        else:
            answers = (reduce_rec.get("parsed") or {}).get("answers") or []
            ans = answers[0] if answers else {}
            cited = list(ans.get("evidence_keys") or [])
            base["qa_answer"] = {
                "question": ans.get("question"),
                "answer_summary": ans.get("answer_summary", ""),
                "evidence_keys": cited,
                "confidence": ans.get("confidence", ""),
            }
            base["citation_invalid_keys"] = [k for k in cited if k not in key_set]
            base["cited_outside_preview"] = [k for k in cited if k not in preview_set]
        base["wall_ms"] = int((time.time() - t0) * 1000)
        return base

    # ---------------- QA 小快照配对 ----------------
    def phase_qa_small() -> None:
        if args.cases:
            cases = [(cid.strip(), cid.strip()) for cid in args.cases.split(",") if cid.strip()]
        else:
            cases = [(cid, cid) for cid in QA_CASE_IDS] + [("boundary_女装-01_tail_keys", "女装-01")]
        for case_id, qid in cases:
            cat_name, q = by_qid[qid]

            def provider(case_id=case_id, q=q):
                if case_id.startswith("boundary_"):
                    return build_boundary_snapshot(by_qid)
                return build_golden_snapshot(q)

            for repeat in range(1, args.repeats + 1):
                pk = pair_key(case_id, repeat)
                if pk in state and state[pk].get("label") == args.label:
                    print(f"[qa_small] skip {pk}", flush=True)
                    continue
                rec = run_qa(
                    case_id, qid, provider, q["question"],
                    strip_golden_answer(q.get("answer", "")), repeat, "snp_eval_dev38",
                )
                state[pk] = rec
                save()
                print(
                    f"[qa_small:{args.label}] {pk} ok={rec['success']} wall_ms={rec['wall_ms']} "
                    f"usage={rec.get('usage_total')} inv={len(rec.get('citation_invalid_keys') or [])}",
                    flush=True,
                )

    # ---------------- 主题 800 条配对 ----------------
    def phase_theme() -> None:
        comments = build_theme_snapshot(golden)
        keys = [c["selection_key"] for c in comments]
        key_set, preview_set = set(keys), set(keys[:30])
        plan = chunk_plan(len(comments), target=1000, cap=1200, max_chunks=20)
        map_entry = prompt_entry("theme_map")
        merge_entry = prompt_entry("theme_merge")
        for repeat in range(1, args.repeats + 1):
            pk = pair_key("theme_女装", repeat)
            if pk in state and state[pk].get("label") == args.label:
                print(f"[theme] skip {pk}", flush=True)
                continue
            t0 = time.time()
            map_recs, map_parsed, map_prompts = [], [], []
            failed_stage, error_kind = None, None
            for i, (s, e) in enumerate(plan.ranges):
                chunk = comments[s:e]
                p = assemble_map_prompt(
                    template=map_entry.content, chunk_comments=chunk,
                    selection_keys_in_chunk=[c["selection_key"] for c in chunk],
                    snapshot_id="snp_eval_theme", chunk_index=i + 1, chunk_count=plan.chunk_count,
                )
                map_prompts.append(p)
                res = call_structured(
                    p, ThemeMapOutput, chunk_no=str(i + 1), chunk_count=plan.chunk_count,
                    prompt_id="theme_map", prompt_version=map_entry.version,
                )
                rec = result_record(res, prompt_text=p, template_sha=map_entry.sha256, prompt_version=map_entry.version)
                map_recs.append(rec)
                if not res.success:
                    failed_stage, error_kind = "map", rec.get("error_kind")
                    break
                map_parsed.append(res.parsed)
            reduce_rec, reduce_fp, reduce_chars, themes = None, None, None, []
            if failed_stage is None:
                strs, slim_used = map_outputs_for_reduce(map_parsed)
                rp = assemble_reduce_prompt(
                    template=merge_entry.content, map_outputs=strs,
                    snapshot_id="snp_eval_theme", chunk_count=plan.chunk_count,
                )
                reduce_chars, reduce_fp = len(rp), prompt_sha(rp)
                res = call_structured(
                    rp, ThemeMergeOutput, chunk_no="reduce", chunk_count=plan.chunk_count,
                    prompt_id="theme_merge", prompt_version=merge_entry.version,
                )
                reduce_rec = result_record(res, prompt_text=rp, template_sha=merge_entry.sha256, prompt_version=merge_entry.version)
                if not res.success:
                    failed_stage, error_kind = "reduce", reduce_rec.get("error_kind")
                else:
                    themes = (reduce_rec.get("parsed") or {}).get("themes") or []
            all_eks = [k for t in themes for k in (t.get("evidence_keys") or [])]
            map_fps = {i + 1: r.get("assembled_prompt_sha256") for i, r in enumerate(map_recs) if r.get("assembled_prompt_sha256")}
            rec = {
                "label": args.label, "case_id": "theme_女装", "repeat": repeat, "pair_key": pk,
                "snapshot_comment_count": len(comments), "chunk_count": plan.chunk_count,
                "snapshot_keys_sha256": snapshot_fingerprint(keys),
                "map_prompt_version": map_entry.version, "map_template_sha256": map_entry.sha256,
                "map_prompt_fingerprints": [r.get("assembled_prompt_sha256") for r in map_recs],
                "map_assembled_sha256": combine_fingerprints(map_fps) if map_fps else None,
                "reduce_prompt_version": merge_entry.version, "reduce_template_sha256": merge_entry.sha256,
                "reduce_prompt_fingerprint": reduce_fp, "reduce_prompt_chars": reduce_chars,
                "success": failed_stage is None, "failed_stage": failed_stage, "error_kind": error_kind,
                "map_prompt_chars": [len(p) for p in map_prompts],
                "map_calls": map_recs, "reduce_call": reduce_rec,
                "theme_count": len(themes), "themes": themes,
                "evidence_keys_total": len(all_eks), "evidence_keys_unique": len(set(all_eks)),
                "citation_invalid_keys": sorted({k for k in all_eks if k not in key_set}),
                "evidence_keys_outside_preview": sorted({k for k in all_eks if k not in preview_set}),
                "wall_ms": int((time.time() - t0) * 1000),
                "usage_total": merge_usage(
                    [r.get("usage") for r in map_recs] + ([reduce_rec.get("usage")] if reduce_rec else [])
                ),
            }
            state[pk] = rec
            save()
            print(
                f"[theme:{args.label}] {pk} ok={rec['success']} themes={len(themes)} "
                f"wall_ms={rec['wall_ms']} usage={rec['usage_total']}",
                flush=True,
            )

    # ---------------- Reduce 20-key 边界 ----------------
    def phase_reduce20() -> None:
        _, q = by_qid["食品零食-02"]
        kcs = q["key_comments"][:20]
        keys20 = [kc["msg_id"] for kc in kcs]
        snap_set = {kc["msg_id"] for kc in q["key_comments"]}
        map_output = {
            "chunk_id": "b1",
            "answers": [{
                "question": q["question"],
                "answer_summary": "有评论询问开袋后怎么保存，未给出具体保存条件。",
                "evidence_keys": keys20,
                "confidence": "high",
            }],
        }
        reduce_entry = prompt_entry("qa_reduce")
        for repeat in range(1, args.repeats + 1):
            pk = pair_key("reduce_boundary_20keys", repeat)
            if pk in state and state[pk].get("label") == args.label:
                print(f"[reduce20] skip {pk}", flush=True)
                continue
            t0 = time.time()
            dump = map_output
            if _slim_map_output_for_reduce is not None:
                dump = _slim_map_output_for_reduce(map_output)
            map_str = json.dumps(dump, ensure_ascii=False)
            rp = assemble_reduce_prompt(
                template=reduce_entry.content, map_outputs=[map_str],
                snapshot_id="snp_eval_reduce_boundary", chunk_count=1, user_question=q["question"],
            )
            res = call_structured(
                rp, QAMergeOutput, chunk_no="reduce", chunk_count=1,
                prompt_id="qa_reduce", prompt_version=reduce_entry.version,
            )
            rrec = result_record(res, prompt_text=rp, template_sha=reduce_entry.sha256, prompt_version=reduce_entry.version)
            answers = (rrec.get("parsed") or {}).get("answers") or []
            ans = answers[0] if answers else {}
            cited = list(ans.get("evidence_keys") or [])
            rec = {
                "label": args.label, "case_id": "reduce_boundary_20keys", "repeat": repeat,
                "pair_key": pk, "input_evidence_key_count": len(keys20),
                "input_evidence_keys_sent": [k for k in keys20 if k in map_str],
                "input_map_output_sent_chars": len(map_str),
                "reduce_prompt_version": reduce_entry.version,
                "reduce_template_sha256": reduce_entry.sha256,
                "reduce_prompt_fingerprint": prompt_sha(rp),
                "prompt_chars": len(rp), "success": bool(res.success),
                "error_kind": rrec.get("error_kind"), "reduce_call": rrec,
                "qa_answer": {
                    "answer_summary": ans.get("answer_summary", ""),
                    "evidence_keys": cited, "confidence": ans.get("confidence", ""),
                },
                "output_evidence_key_count": len(cited),
                "tail_keys_16_20_cited": [k for k in cited if k in set(keys20[15:])],
                "tail_keys_16_20_cited_count": sum(1 for k in cited if k in set(keys20[15:])),
                "citation_invalid_keys": [k for k in cited if k not in snap_set],
                "wall_ms": int((time.time() - t0) * 1000),
                "usage_total": rrec.get("usage"),
            }
            state[pk] = rec
            save()
            print(
                f"[reduce20:{args.label}] {pk} ok={rec['success']} keys_in_sent={len(rec['input_evidence_keys_sent'])} "
                f"tail_cited={rec['tail_keys_16_20_cited_count']}",
                flush=True,
            )

    # ---------------- 全量 20 题 ----------------
    def phase_full20() -> None:
        qlist = full20_questions(golden)
        csv_cache: dict[str, list[dict]] = {}

        def get_full_comments(cat_name: str) -> list[dict]:
            if cat_name not in csv_cache:
                csv_cache[cat_name] = load_csv_comments(cat_name)
            return csv_cache[cat_name]

        def run_one(cat_name: str, q: dict, repeat: int):
            case_id = f"full20_{q['qid']}"
            pk = pair_key(case_id, repeat)
            if pk in state and state[pk].get("label") == args.label:
                return None
            return pk, run_qa(
                case_id, q["qid"], lambda cat=cat_name: get_full_comments(cat),
                q["question"], strip_golden_answer(q.get("answer", "")), repeat, "snp_eval_full",
            )

        tasks = [(cat, q, 1) for cat, q in qlist] if args.repeats == 1 else [
            (cat, q, r) for r in range(1, args.repeats + 1) for cat, q in qlist
        ]
        # 断点跳过提示
        pending = [t for t in tasks if pair_key(f"full20_{t[1]['qid']}", t[2]) not in state]
        print(f"[full20:{args.label}] total={len(tasks)} pending={len(pending)} "
              f"q_concurrency={args.question_concurrency}", flush=True)
        if not pending:
            return
        with ThreadPoolExecutor(max_workers=max(1, args.question_concurrency)) as ex:
            futs = {ex.submit(run_one, *t): t for t in pending}
            for fut in as_completed(futs):
                cat_name, q, repeat = futs[fut]
                result = fut.result()
                if result is None:
                    continue
                pk, rec = result
                state[pk] = rec
                save()
                print(
                    f"[full20:{args.label}] {pk} ok={rec['success']} wall_ms={rec['wall_ms']} "
                    f"usage={rec.get('usage_total')} inv={len(rec.get('citation_invalid_keys') or [])}",
                    flush=True,
                )

    # ---------------- 小样本诊断 ----------------
    def phase_small_diag() -> None:
        qid = args.diag_case
        cat_name, q = by_qid[qid]
        for repeat in range(1, args.repeats + 1):
            pk = pair_key(f"diag_{qid}", repeat)
            if pk in state and state[pk].get("label") == args.label:
                print(f"[diag] skip {pk}", flush=True)
                continue
            rec = run_qa(
                f"diag_{args.label}_{qid}", qid, lambda: build_golden_snapshot(q),
                q["question"], strip_golden_answer(q.get("answer", "")), repeat,
                f"snp_diag_{args.label}",
            )
            state[pk] = rec
            save()
            print(
                f"[diag:{args.label}] {pk} ok={rec['success']} wall_ms={rec['wall_ms']} "
                f"usage={rec.get('usage_total')} answer_chars={len((rec.get('qa_answer') or {}).get('answer_summary') or '')}",
                flush=True,
            )

    try:
        if args.phase == "qa_small":
            phase_qa_small()
        elif args.phase == "theme":
            phase_theme()
        elif args.phase == "reduce20":
            phase_reduce20()
        elif args.phase == "full20":
            phase_full20()
        elif args.phase == "small_diag":
            phase_small_diag()
    finally:
        state.setdefault("_meta", {})["calls_this_run"] = guard.used
        state["_meta"]["usage_this_run"] = usage_total
        state["_meta"]["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        save()
        if hasattr(gateway, "close"):
            gateway.close()
    print(f"[done:{args.label}:{args.phase}] calls={guard.used} usage={usage_total}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
