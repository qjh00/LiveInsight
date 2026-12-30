"""DEV-32 T12：compare_merge 真实模型 smoke test（最小场景，调真模型 1 次）。

目的：在跑完整黄金集前，先看 qwen3.8-flash 的 compare_merge 输出——
category 分类准不准？契约合规？证据引用对不对？
只造 1 个场景，1 次模型调用，token 消耗最小化。

配置：DASHSCOPE_API_KEY 必须已注入（当前环境已有 sk-sp- Token Plan key）。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

# 项目根目录
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from liveinsight.adapters.model_real import RealModelGateway, RealModelConfig
from liveinsight.adapters.prompt_loader import PromptLoader
from liveinsight.config import get_settings
from liveinsight.domain.prompt_assembler import assemble_compare_prompt
from liveinsight.domain.model_contract import CompareMergeOutput


# ============================================================
# 造 1 个最小对比场景（同房 2 场，各 7 条模拟主题结论）
# ============================================================

def make_smoke_session_summaries() -> list[dict]:
    """构造两场真实感的"直播主题分析结果"。

    第一场（ses_a，晚间场）：主打性价比、尺码、物流时效
    第二场（ses_b，次日早场）：主打版型、面料、尺码延续、物流时效变化
    人工预设裁决答案：
      common     = 尺码（两场都有）、物流时效（两场都有但第二场提到"变快了"）
      appeared   = 版型、面料（第二场新出现）
      disappeared= 性价比、款式老旧、库存不足（第一场有、第二场没有）
      changed    = 物流时效（从"3-5天"变成"1-3天，变快了"）
    """
    return [
        {
            "session_id": "ses_a",
            "session_name": "晚间场（3/10）",
            "themes": [
                {"label": "性价比高", "summary": "多数评论讨论价格、划算程度，普遍认可性价比优势。", "selection_keys": ["c001","c002","c003"]},
                {"label": "尺码偏大", "summary": "评论集中反馈版型偏大一码，建议按实际尺码选购。", "selection_keys": ["c004","c005"]},
                {"label": "物流时效慢", "summary": "多条评论提到发货 3-5 天，时效是主要抱怨点。", "selection_keys": ["c006","c007"]},
                {"label": "款式老旧", "summary": "少量评论觉得款式不够新，希望有更多新款。", "selection_keys": ["c008"]},
                {"label": "面料一般", "summary": "评论对面料评价两极，有人觉得舒服有人觉得薄。", "selection_keys": ["c009"]},
                {"label": "主播讲解清晰", "summary": "正面反馈主播讲解专业、清晰。", "selection_keys": ["c010"]},
                {"label": "库存不足", "summary": "少量评论反映热销款经常断货。", "selection_keys": ["c011"]},
            ],
        },
        {
            "session_id": "ses_b",
            "session_name": "次日早场（3/11）",
            "themes": [
                {"label": "版型问题突出", "summary": "评论集中讨论版型，有合身需求也有宽松需求，分歧明显。", "selection_keys": ["c101","c102","c103"]},
                {"label": "面料受关注", "summary": "本场评论对面料讨论显著增多，出现多种面料类型的讨论。", "selection_keys": ["c104","c105"]},
                {"label": "尺码延续偏大", "summary": "尺码偏大问题仍被提及，延续上一场的核心反馈。", "selection_keys": ["c106","c107"]},
                {"label": "物流时效改善", "summary": "本场多条评论提到时效从 3-5 天变 1-3 天，明显改善。", "selection_keys": ["c108","c109"]},
                {"label": "主播语速快", "summary": "少量评论反馈主播语速过快，听不清。", "selection_keys": ["c110"]},
                {"label": "新款受欢迎", "summary": "新款款式好评较多，弥补上一场款式老旧的印象。", "selection_keys": ["c111","c112"]},
                {"label": "价格接受度提升", "summary": "虽然本场未强调性价比，但多数评论未抱怨价格，态度更积极。", "selection_keys": ["c113"]},
            ],
        },
    ]


# ============================================================
# 真实调用
# ============================================================

def run_smoke() -> dict:
    settings = get_settings()
    cfg = RealModelConfig.from_settings(settings)
    if not cfg:
        print("ERROR: NO REAL MODEL CONFIGURED → 先注入 DASHSCOPE_API_KEY 环境变量")
        sys.exit(1)

    print(f"[config] model={cfg.model_id}  provider={cfg.provider}")
    gateway = RealModelGateway(cfg)

    # 加载 compare_merge 提示词
    prompt_loader = PromptLoader(PROJECT_ROOT)
    entry = prompt_loader.load("compare_merge")
    print(f"[prompt] compare_merge v{entry.version}  sha256={entry.sha256[:12]}")

    # 构造 prompt
    summaries = make_smoke_session_summaries()
    prompt_text = assemble_compare_prompt(
        entry.content, summaries, compare_question="对比两场直播主题变化，标注 common/appeared/disappeared/changed"
    )
    print(f"[prompt length] {len(prompt_text)} chars")
    print(f"[prompt preview first 200] {prompt_text[:200]}...")

    # 真模型调用
    t0 = time.time()
    result = gateway.call_structured(
        prompt_text=prompt_text,
        output_schema=CompareMergeOutput,
        prompt_id="compare_merge",
    )
    elapsed = round(time.time() - t0, 2)

    # 打印结果
    print(f"\n[call] success={result.success}  elapsed={elapsed}s")
    if hasattr(result, "usage") and result.usage:
        print(f"[usage] prompt_tokens={result.usage.get('prompt_tokens')}  completion_tokens={result.usage.get('completion_tokens')}  total={result.usage.get('total_tokens')}")

    if not result.success:
        print(f"[ERROR] kind={result.error_kind}  detail={result.error_detail[:200] if result.error_detail else None}")
        return {"success": False, "error": result.error_kind}

    output = result.parsed
    items = output.items
    print(f"\n[output] {len(items)} items returned")
    print(f"[summary] {output.summary[:150]}")
    print("\n[RAW DUMP BEFORE LOOP]")
    raw = output.model_dump()
    print(json.dumps(raw, ensure_ascii=False, indent=2))
    print(f"\n--- end raw dump, items={len(raw['items'])} ---")

    for i, it in enumerate(items):
        ev = it.evidence
        if isinstance(ev, list):
            ev_strs = []
            for c in ev:
                if isinstance(c, dict):
                    ev_strs.append(f"{c.get('source_session_id','?')}/{c.get('selection_key','?')}({c.get('status','?')})")
                else:
                    sid = getattr(c, "source_session_id", "?")
                    sk = getattr(c, "selection_key", "?")
                    st = getattr(c, "status", "?")
                    ev_strs.append(f"{sid}/{sk}({st})")
            ev_str = ", ".join(ev_strs)
        else:
            ev_str = str(ev)[:120]
        print(f"  [{i}] category={it.category:12s} label={it.label}")
        print(f"      summary={it.summary[:100]}")
        print(f"      evidence=[{ev_str}]")

    # 简单校验
    categories_seen = {it.category for it in items}
    valid_cats = {"common", "appeared", "disappeared", "changed"}
    invalid = categories_seen - valid_cats
    print(f"\n[check] categories={categories_seen}  invalid={invalid}")

    return {
        "success": True,
        "model": cfg.model_id,
        "elapsed_s": elapsed,
        "items_count": len(items),
        "categories": sorted(categories_seen),
        "invalid_categories": sorted(invalid),
        "summary_len": len(output.summary),
    }


if __name__ == "__main__":
    result = run_smoke()
    out_path = PROJECT_ROOT / "data" / "eval_t12_smoke.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n→ smoke result saved to {out_path}")
