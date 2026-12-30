"""对比：优化前 vs 优化后，单块真实 usage。"""
import os, sys, time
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

print("=" * 70)
print("Map 单块精确对比（前 2 块）")
print("=" * 70)

# 基线参考（2026-12-16 00:22 诊断结果）
baseline_block1_prompt = 86430   # tokens（真实模型返回）
baseline_block1_comp = 2926
baseline_block1_wall = 28700
baseline_block2_prompt = 87241
baseline_block2_comp = 6146
baseline_block2_wall = 55200

# 测优化后
block_walls = []
block_prompts = []
block_comps = []

for i, (start, end) in enumerate(plan.ranges[:2]):
    chunk = comments[start:end]
    keys = [c["selection_key"] for c in chunk]
    prompt = assemble_map_prompt(
        template=template, chunk_comments=chunk,
        selection_keys_in_chunk=keys, snapshot_id="compare",
        chunk_index=i + 1, chunk_count=plan.chunk_count,
    )
    t0 = time.time()
    r = gw.call_structured(
        prompt_text=prompt, output_schema=ThemeMapOutput,
        chunk_no=i + 1, chunk_count=plan.chunk_count, prompt_id="theme_map",
    )
    t1 = time.time()
    wall = int((t1 - t0) * 1000)
    up = (r.usage or {}).get("prompt_tokens", 0) if r.usage else 0
    uc = (r.usage or {}).get("completion_tokens", 0) if r.usage else 0
    block_walls.append(wall)
    block_prompts.append(up)
    block_comps.append(uc)

print(f"\n{'指标':<22} {'优化前(块1)':>12} {'优化后(块1)':>12} {'节省/增速':>10}")
print("-" * 60)
def delta(before, after, label=""):
    if before > 0:
        pct = (after - before) / before * 100
        sign = "↓" if pct < 0 else "↑"
        print(f"{label:<22} {before:>12} {after:>12} {sign}{abs(pct):.1f}%")
    else:
        print(f"{label:<22} {before:>12} {after:>12}")

delta(baseline_block1_prompt, block_prompts[0], "Map prompt tokens")
delta(baseline_block1_comp, block_comps[0], "Map completion tokens")
delta(baseline_block1_wall, block_walls[0], "Map wall (ms)")

print(f"\n{'指标':<22} {'优化前(块2)':>12} {'优化后(块2)':>12} {'节省/增速':>10}")
print("-" * 60)
delta(baseline_block2_prompt, block_prompts[1], "Map prompt tokens")
delta(baseline_block2_comp, block_comps[1], "Map completion tokens")
delta(baseline_block2_wall, block_walls[1], "Map wall (ms)")

# 5 块总消耗推算
print(f"\n{'='*70}")
print("5 块总消耗推算（4992 条评论完整主题分析）")
print("=" * 70)
before_total_prompt = (baseline_block1_prompt + baseline_block2_prompt) * 2.5  # 5块平均
after_total_prompt = (block_prompts[0] + block_prompts[1]) * 2.5
print(f"  优化前 Map prompt 总量 ≈ {before_total_prompt / 1000:.1f}K tokens")
print(f"  优化后 Map prompt 总量 ≈ {after_total_prompt / 1000:.1f}K tokens")
print(f"  Token 节省: {(before_total_prompt - after_total_prompt) / 1000:.1f}K tokens/次 ({(1 - after_total_prompt/before_total_prompt)*100:.1f}%)")
print(f"\n注：wall time 可能受外部 API 波动影响，仅作参考；prompt tokens 是确定性的。")
