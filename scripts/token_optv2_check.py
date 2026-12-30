"""PERF-OPT v2 效果验证：精确对比 v1 后 vs v2 后 prompt chars。"""
import os, sys, json
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
os.environ["IM_CHANNELS"] = "none"

from liveinsight.config import get_settings
from liveinsight.app import create_app
from liveinsight.adapters.db.repositories import SqlCommentRepository
from liveinsight.domain.chunking import chunk_plan
from liveinsight.domain.prompt_assembler import assemble_map_prompt, _format_selection_keys
from liveinsight.adapters.prompt_loader import PromptLoader

settings = get_settings(project_root=ROOT)
app = create_app(settings)
pl = PromptLoader(ROOT)

cr = SqlCommentRepository(app.state.engine)
comments = cr.fetch_range("ses_29da987baad4", None, None, limit=5000)
for i, c in enumerate(comments):
    c.setdefault("selection_key", f"c{i+1:06d}")

plan = chunk_plan(len(comments), target=1000, cap=1200, max_chunks=20)
template = pl.load("theme_map").content

print("=" * 80)
print("📊 PERF-OPT 累计效果（4992 条评论 / 5 块 Map prompt）")
print("=" * 80)
print(f"{'版本':<15} {'每块 chars':>12} {'5 块总 chars':>14} {'5 块总 tokens(est)':>18} {'vs baseline'}")
print("-" * 80)

# 基线（PERF-OPT 前：3 字段对象 + 完整 selection_keys + occurred_at）
baseline_per_block = 130538  # v1 测量值（诊断脚本 00:22）
baseline_total = baseline_per_block * 5

# PERF-OPT v1（去掉 occurred_at）
v1_per_block = 101567  # v1 后测量值
v1_total = v1_per_block * 5

# PERF-OPT v2（当前版本）
per_block_list = []
for i, (s, e) in enumerate(plan.ranges):
    chunk = comments[s:e]
    keys = [c["selection_key"] for c in chunk]
    prompt = assemble_map_prompt(
        template=template, chunk_comments=chunk, selection_keys_in_chunk=keys,
        snapshot_id="optv2", chunk_index=i + 1, chunk_count=plan.chunk_count,
    )
    per_block_list.append(len(prompt))
v2_per_block = sum(per_block_list) / len(per_block_list)
v2_total = sum(per_block_list)

def fmt(num): return f"{num:,.0f}"
def pct(before, after): return f"-{(1-after/before)*100:.1f}%"

print(f"{'Baseline':<15} {fmt(baseline_per_block):>12} {fmt(baseline_total):>14} {fmt(baseline_total/2.5):>18} {'—':>12}")
print(f"{'PERF-OPT v1':<15} {fmt(v1_per_block):>12} {fmt(v1_total):>14} {fmt(v1_total/2.5):>18} {pct(baseline_total, v1_total):>12}")
print(f"{'PERF-OPT v2 (now)':<15} {fmt(v2_per_block):>12} {fmt(v2_total):>14} {fmt(v2_total/2.5):>18} {pct(baseline_total, v2_total):>12}")

# 省了多少
saved_chars = baseline_total - v2_total
saved_tokens = saved_chars / 2.5
print(f"\n✅ 累计节省（v2 vs baseline）:")
print(f"   5 块总 prompt chars: {fmt(saved_chars)} ({pct(baseline_total, v2_total)})")
print(f"   估算 tokens: {fmt(saved_tokens)}")
print(f"   单次完整主题分析 + QA 分析累计省 ~{fmt(saved_tokens * 2)} tokens")
print(f"\n📈 基线真实 usage（诊断脚本实测）:")
print(f"   块1 prompt_tokens=86,430  completion=2,926")
print(f"   块2 prompt_tokens=87,241  completion=6,146")
print(f"   => 每块 prompt ≈ 86K tokens")
print(f"   => 5 块 Map ≈ 432K tokens")
print(f"\n📈 v2 估算真实 tokens（按 chars 比例）:")
ratio = v2_total / baseline_total  # ~0.54
print(f"   prompt 缩减比: {ratio:.2f}")
print(f"   每块 prompt ≈ {86800 * ratio / 1000:.0f}K tokens")
print(f"   5 块 Map ≈ {432000 * ratio / 1000:.0f}K tokens (-{(1-ratio)*100:.0f}%)")
print(f"\n💡 注：真实 token 计数依赖模型侧统计，chars 对比是确定性的。")
print(f"   reduction ratio ≈ chars 比（中文混排 ~2.5 chars/token）")

# 额外：selection_keys 截断效果
print(f"\n--- 额外数据 ---")
keys_999 = [f"c{i+1:06d}" for i in range(999)]
full = ", ".join(keys_999)
truncated = _format_selection_keys(keys_999)
print(f"selection_keys 完整长度: {len(full):,} chars → 截断后: {len(truncated):,} chars")
print(f"  节省: {len(full) - len(truncated):,} chars ({(1-len(truncated)/len(full))*100:.0f}%)")
print(f"  截断后: {truncated[:80]}...")
