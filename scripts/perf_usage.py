"""精确对比：Map prompt 优化前后的真实 usage。"""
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

print(f"{'块':<6} {'prompt chars':>14} {'Map wall':>12} {'usage.prompt':>13} {'usage.comp':>12} {'usage.total':>12} {'attempts':>8}")
print("-" * 75)

total_prompt_tokens = 0
total_comp_tokens = 0
total_wall = 0

for i, (start, end) in enumerate(plan.ranges):
    chunk = comments[start:end]
    keys = [c["selection_key"] for c in chunk]
    prompt = assemble_map_prompt(
        template=template, chunk_comments=chunk,
        selection_keys_in_chunk=keys, snapshot_id="usage",
        chunk_index=i + 1, chunk_count=plan.chunk_count,
    )
    t0 = time.time()
    r = gw.call_structured(
        prompt_text=prompt, output_schema=ThemeMapOutput,
        chunk_no=i + 1, chunk_count=plan.chunk_count, prompt_id="theme_map",
    )
    t1 = time.time()
    wall = int((t1 - t0) * 1000)
    up = (r.usage or {}).get("prompt_tokens", "?")
    uc = (r.usage or {}).get("completion_tokens", "?")
    ut = (r.usage or {}).get("total_tokens", "?")
    print(f"{i+1:<6} {len(prompt):>14} {wall:>10}ms {str(up):>13} {str(uc):>12} {str(ut):>12} {r.attempts:>8}")
    if r.usage and isinstance(up, int):
        total_prompt_tokens += up
        total_comp_tokens += uc
        total_wall += wall

print("-" * 75)
print(f"TOTAL Map wall: {total_wall}ms (并行实际耗时 ≈ {max(r'usage' and (0,0) for r in [(0,0)])})")
print(f"5 块总 prompt_tokens: {total_prompt_tokens}")
print(f"5 块总 completion_tokens: {total_comp_tokens}")
print(f"5 块总 tokens: {total_prompt_tokens + total_comp_tokens}")
print(f"\n对比基线（优化前）:")
print(f"  Map prompt tokens/块: 86,430 / 87,241 (实测: 诊断脚本块1/块2)")
print(f"  Map completion/块: 2,926 / 6,146")
