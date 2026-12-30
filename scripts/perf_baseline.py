"""性能基线 V3：直接拿评论 → 构造 chunk_comments → 跑 Pipeline。"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
os.environ["IM_CHANNELS"] = "none"

from liveinsight.config import get_settings
from liveinsight.app import create_app

print("=" * 60)
print("LiveInsight 性能基线测量")
print("=" * 60)

settings = get_settings(project_root=ROOT)
app = create_app(settings)
pipeline = app.state.analysis_service._pipeline

print(f"模型: {settings.model_name}")
print(f"并发: {settings.analysis_map_concurrency}")
print(f"分块: target={settings.analysis_chunk_target}, cap={settings.analysis_chunk_cap}")

# 选评论最多的 session
from liveinsight.adapters.db.repositories import SqlSessionRepository, SqlCommentRepository
session_repo = SqlSessionRepository(app.state.engine)
comment_repo = SqlCommentRepository(app.state.engine)

sessions = session_repo.list(20)
session = max(sessions, key=lambda s: comment_repo.count_range(s.session_id, None, None))
total = comment_repo.count_range(session.session_id, None, None)
print(f"\nSession: {session.session_id} ({session.name}) — {total} 条评论")

# 取完整评论
comments = comment_repo.fetch_range(session.session_id, None, None, limit=min(total, 5000))
print(f"取 {len(comments)} 条 → 构造 chunk_comments...")

# 确保每条有 selection_key（Pipeline 需要）
for i, c in enumerate(comments):
    if not c.get("selection_key"):
        c["selection_key"] = f"c{i+1:06d}"

from liveinsight.domain.chunking import chunk_plan
plan = chunk_plan(
    len(comments),
    target=settings.analysis_chunk_target,
    cap=settings.analysis_chunk_cap,
    max_chunks=settings.analysis_chunk_max_count,
)
print(f"分块规划: {plan.chunk_count} 块 → {[(e-s) for s, e in plan.ranges]} 条/块")

# 提前算 prompt 大小
from liveinsight.domain.prompt_assembler import assemble_map_prompt
from liveinsight.adapters.prompt_loader import PromptLoader
pl = PromptLoader(ROOT)
template_map = pl.load("theme_map").content

prompt_sizes = []
for i, (start, end) in enumerate(plan.ranges):
    chunk = comments[start:end]
    keys = [c.get("selection_key", f"c{i}") for c in chunk]
    prompt = assemble_map_prompt(
        template=template_map, chunk_comments=chunk,
        selection_keys_in_chunk=keys, snapshot_id="baseline",
        chunk_index=i + 1, chunk_count=plan.chunk_count,
    )
    prompt_sizes.append(len(prompt))
    print(f"  Map 块{i+1}: {len(chunk)} 条, prompt={len(prompt)} chars (~{len(prompt)//4}t est)")

# Reduce prompt 估算
template_reduce = pl.load("theme_merge").content
print(f"  Reduce 模板: {len(template_reduce)} chars")

# ============================================================
# 主题分析
# ============================================================
print("\n" + "-" * 60)
print("📌 主题分析")
print("-" * 60)

t0 = time.time()
result = pipeline.run_theme_analysis(
    snapshot_id="baseline", snapshot_comments=comments,
)
t1 = time.time()

print(f"success={result.success}")
print(f"wall: {int((t1-t0)*1000)}ms")
print(f"stage_ms: {result.stage_ms}")
print(f"chunk_attempts: {result.chunk_attempts}")
if result.success and result.map_outputs:
    map_chars = sum(len(json.dumps(o, ensure_ascii=False)) for o in result.map_outputs)
    reduce_est = len(template_reduce) + map_chars + 300 * plan.chunk_count
    print(f"Map outputs total: {map_chars} chars, Reduce est: ~{reduce_est} chars (~{reduce_est//4}t est)")
    themes = result.reduce_output.get("themes", []) if isinstance(result.reduce_output, dict) else []
    print(f"主题数: {len(themes)}")
    for th in themes:
        print(f"  # {th.get('title','?')}: {th.get('summary','?')[:60]}...")

# ============================================================
# QA 问答
# ============================================================
print("\n" + "-" * 60)
print("💬 QA 问答")
print("-" * 60)

t0 = time.time()
qa_result = pipeline.run_qa_analysis(
    snapshot_id="baseline", snapshot_comments=comments,
    question="直播间观众最关注的产品卖点是什么？",
)
t1 = time.time()

print(f"success={qa_result.success}")
print(f"wall: {int((t1-t0)*1000)}ms")
print(f"stage_ms: {qa_result.stage_ms}")
print(f"chunk_attempts: {qa_result.chunk_attempts}")
if qa_result.success and qa_result.reduce_output:
    ans = qa_result.reduce_output.get("answer", "")[:200]
    print(f"回答: {ans}...")

# ============================================================
# 总结
# ============================================================
map_wall = result.stage_ms.get('map', 0) if result.stage_ms else 0
reduce_wall = result.stage_ms.get('reduce', 0) if result.stage_ms else 0
qa_map_wall = qa_result.stage_ms.get('map', 0) if qa_result.stage_ms else 0
qa_reduce_wall = qa_result.stage_ms.get('reduce', 0) if qa_result.stage_ms else 0

print("\n" + "=" * 60)
print("📊 基线总结")
print("=" * 60)
print(f"""
测试条件:
  模型 = {settings.model_name} (temperature=0.0, max_tokens=4096)
  数据 = {len(comments)} 条评论, {plan.chunk_count} 块
  并发 = {settings.analysis_map_concurrency}
  HTTP = httpx.post() 每块独立调用（无连接池）

主题分析:
  Map prompt: {[f'{s//4}t' for s in prompt_sizes]} tokens/块
  Map wall (所有块并发完成): {map_wall}ms
  Reduce wall: {reduce_wall}ms
  总耗时: {result.duration_ms}ms

QA 问答:
  Map wall: {qa_map_wall}ms
  Reduce wall: {qa_reduce_wall}ms
  总耗时: {qa_result.duration_ms}ms
""")
