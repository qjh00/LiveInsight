"""诊断 theme_map 单块：token 消耗、错误类型、耗时。"""
import os, sys, json, time
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
os.environ["IM_CHANNELS"] = "none"

from liveinsight.config import get_settings
from liveinsight.app import create_app
from liveinsight.adapters.db.repositories import SqlCommentRepository
from liveinsight.domain.chunking import chunk_plan
from liveinsight.domain.prompt_assembler import assemble_map_prompt
from liveinsight.domain.model_contract import ThemeMapOutput
from liveinsight.adapters.prompt_loader import PromptLoader

settings = get_settings(project_root=ROOT)
app = create_app(settings)
gw = app.state.analysis_service._pipeline._gw
pl = PromptLoader(ROOT)

cr = SqlCommentRepository(app.state.engine)
comments = cr.fetch_range("ses_29da987baad4", None, None, limit=5000)
for i, c in enumerate(comments):
    c.setdefault("selection_key", f"c{i+1:06d}")

plan = chunk_plan(len(comments), target=1000, cap=1200, max_chunks=20)
template = pl.load("theme_map").content

# 看评论 JSON 结构
chunk0 = comments[:3]
print("评论结构样本：")
for c in chunk0:
    keys = list(c.keys())
    print(f"  keys={keys}")
    print(f"  sample: {json.dumps(c, ensure_ascii=False)[:200]}")

print(f"\n{'='*60}")
print("theme_map 前 2 块诊断")
print(f"{'='*60}")

for i, (start, end) in enumerate(plan.ranges[:2]):
    chunk = comments[start:end]
    keys = [c["selection_key"] for c in chunk]
    prompt = assemble_map_prompt(
        template=template, chunk_comments=chunk,
        selection_keys_in_chunk=keys, snapshot_id="diag",
        chunk_index=i + 1, chunk_count=plan.chunk_count,
    )
    print(f"\n块{i+1}: {len(chunk)} 条, prompt={len(prompt)} chars (~{len(prompt)//4}t)")
    t0 = time.time()
    result = gw.call_structured(
        prompt_text=prompt, output_schema=ThemeMapOutput,
        chunk_no=i + 1, chunk_count=plan.chunk_count,
        prompt_id="theme_map",
    )
    t1 = time.time()
    print(f"  wall: {t1-t0:.1f}s, success={result.success}, attempts={result.attempts}")
    if result.usage:
        print(f"  usage: prompt={result.usage.get('prompt_tokens','?')}, completion={result.usage.get('completion_tokens','?')}, total={result.usage.get('total_tokens','?')}")
    if not result.success:
        print(f"  ❌ error_kind={result.error_kind}")
        print(f"  ❌ detail={str(result.error_detail)[:500]}")

print("\n\n=== 快速瘦身评估 ===")
# 算一下如果去掉 occurred_at 能省多少 chars
import re
prompt_with = assemble_map_prompt(template=template, chunk_comments=chunk, selection_keys_in_chunk=keys, snapshot_id="diag", chunk_index=1, chunk_count=1)
# 构造去掉 occurred_at 的评论
chunk_trimmed = [{k: v for k, v in c.items() if k != "occurred_at"} for c in chunk]
prompt_without = assemble_map_prompt(template=template, chunk_comments=chunk_trimmed, selection_keys_in_chunk=keys, snapshot_id="diag", chunk_index=1, chunk_count=1)
saved = len(prompt_with) - len(prompt_without)
print(f"去掉 occurred_at: 省 {saved} chars/块 (~{saved//4}t) → 5 块共省 ~{saved*5//4}t")
print(f"每块 prompt 从 {len(prompt_with)//4}t → {len(prompt_without)//4}t")
