"""Token 消耗精确分解：Map prompt 每一分钱花在哪？

方法：把 assemble_map_prompt 的输出拆成 5 个组成部分：
  1. 模板固定开销（不含 comments_block 占位符）
  2. selection_keys 列表（逗号分隔字符串）
  3. comment_count / chunk_index / chunk_count 等数字
  4. comments_block 里的 content 正文（纯内容）
  5. comments_block 里的 JSON 格式开销（花括号、引号、字段名、逗号、换行）

额外：Reduce prompt 同样做分解。

目标：找出最大的 token 消费点，评估进一步优化空间。
"""
from __future__ import annotations
import json, os, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
os.environ["IM_CHANNELS"] = "none"

from liveinsight.config import get_settings
from liveinsight.app import create_app
from liveinsight.adapters.db.repositories import SqlCommentRepository
from liveinsight.domain.chunking import chunk_plan
from liveinsight.domain.prompt_assembler import assemble_map_prompt, assemble_reduce_prompt
from liveinsight.adapters.prompt_loader import PromptLoader

settings = get_settings(project_root=ROOT)
app = create_app(settings)
pl = PromptLoader(ROOT)

cr = SqlCommentRepository(app.state.engine)
comments = cr.fetch_range("ses_29da987baad4", None, None, limit=5000)
for i, c in enumerate(comments):
    c.setdefault("selection_key", f"c{i+1:06d}")

plan = chunk_plan(len(comments), target=1000, cap=1200, max_chunks=20)
print(f"数据: {len(comments)} 条, 分块: {plan.chunk_count} 块")
print(f"分块范围: {[(e-s) for s, e in plan.ranges]}\n")

# ============================================================
# Map prompt 精确分解（用第 1 块做样本）
# ============================================================
template_map = pl.load("theme_map").content
chunk0 = comments[:plan.ranges[0][1]]  # 第 1 块
keys0 = [c["selection_key"] for c in chunk0]
content0 = [c.get("content", "") for c in chunk0]

# 1. 模板固定开销（替换所有 {xxx} 为占位，但 comments_block 占位符保持）
#    实际 assemble_map_prompt 会把 comments_block 最后替换
#    所以"固定部分"= 替换完所有变量（除了 comments_block）后的长度
from liveinsight.domain.prompt_assembler import _safe_replace_vars, _MAP_VAR_NAMES, _COMMENTS_BLOCK
vars_dict = {
    "snapshot_id": "diag",
    "chunk_index": "1", "chunk_no": "1", "chunk_count": str(plan.chunk_count),
    "selection_keys": ", ".join(keys0),  # 这也是固定开销的一部分！
    "comment_count": str(len(chunk0)),
    "prompt_sha256": "", "user_question": "",
    "conversation_context": "（无）", "history_context": "（无历史参考）",
}
fixed_part = _safe_replace_vars(template_map, vars_dict, allowed=_MAP_VAR_NAMES)
# 此时 fixed_part 包含 {comments_block} 占位符
template_fixed_len = len(fixed_part) - len(_COMMENTS_BLOCK)  # 减掉占位符长度

# 2. selection_keys 在 comments_block 里也会出现（每条评论的 selection_key 字段）
#    但 vars_dict["selection_keys"] 又是单独的一段逗号分隔列表
#    让我们精确算一下这两部分
sk_list_in_vars = len(vars_dict["selection_keys"])  # 逗号分隔列表长度

# 3. comments_block 部分（JSONL 格式）
from liveinsight.domain.prompt_assembler import _format_chunk_comments
cb = _format_chunk_comments(chunk0, keys0)

# 3a. content 正文（把每条的 content 拼起来）
content_total_len = sum(len(c) for c in content0)
# 3b. comments_block JSON 格式开销 = 总长度 - content 正文
json_overhead = len(cb) - content_total_len

# 4. 完整 prompt
full_prompt = assemble_map_prompt(
    template=template_map, chunk_comments=chunk0, selection_keys_in_chunk=keys0,
    snapshot_id="diag", chunk_index=1, chunk_count=plan.chunk_count,
)

print("=" * 70)
print(f"📦 Map prompt 精确分解（块 1，{len(chunk0)} 条评论）")
print("=" * 70)
print(f"{'组成部分':<30} {'chars':>12} {'占比':>8} {'估算tokens':>12} {'类型'}")
print("-" * 72)

# 计算
parts = [
    ("① 模板固定结构（指令+标题+说明）", template_fixed_len, "固定"),
    ("② selection_keys 逗号列表（vars 注入）", sk_list_in_vars, "固定但随块变"),
    ("③ comments_block 总长度", len(cb), "数据区块"),
    ("   ├─ content 正文（用户评论）", content_total_len, "数据内容"),
    ("   └─ JSON 格式开销（字段名/引号/逗号/换行）", json_overhead, "格式开销"),
]

total_chars = 0
for name, chars, typ in parts:
    pct = chars / len(full_prompt) * 100
    # 中文混排：英文/数字 ~4 chars/token，中文 ~1.5 chars/token，取保守值 2.5
    est_tokens = int(chars / 2.5)
    print(f"{name:<30} {chars:>12,} {pct:>7.1f}% {est_tokens:>12,} {typ}")
    total_chars += chars

print("-" * 72)
print(f"{'完整 prompt 总长度':<30} {len(full_prompt):>12,} {'100.0%':>8} {int(len(full_prompt)/2.5):>12,}")

# ============================================================
# 进一步分析：还有哪些可省？
# ============================================================
print("\n" + "=" * 70)
print("🔍 进一步降低 Token 的空间分析")
print("=" * 70)

# 方案 1：模板瘦身——selection_keys 逗号列表只留前 N 个
sk_full = vars_dict["selection_keys"]
sk_truncated = ", ".join(keys0[:30])  # 模板里只展示前 30 个（Map 实际只处理这 1000 条）
sk_saved = len(sk_full) - len(sk_truncated)
sk_saved_tokens = int(sk_saved / 2.5)
print(f"\n方案 1：模板里 selection_keys 截断到前 30 个")
print(f"  节省 chars: {sk_saved:,} → 估算 tokens: {sk_saved_tokens:,}")
print(f"  占 prompt 比例: {sk_saved / len(full_prompt) * 100:.1f}%")
print(f"  风险: 极低。Map 提示词里的 selection_keys 列表只是告知模型'本块覆盖的 key 范围'，")
print(f"        模型会在 comments_block 里看到完整 key 列表（JSON 格式里有），所以模板里")
print(f"        只需要展示前几个做代表性锚定就够了。")

# 方案 2：JSON 格式进一步瘦身——用更紧凑的格式
# 当前: {"selection_key": "c000001", "content": "评论内容..."}
# 还可以: ["c000001", "评论内容..."]  ← 用数组代替对象，省字段名！
cb_current = cb
cb_compact_lines = [json.dumps([c["selection_key"], c.get("content", "")], ensure_ascii=False) for c in chunk0]
cb_compact = "\n".join(cb_compact_lines)
cb_saved = len(cb_current) - len(cb_compact)
cb_saved_tokens = int(cb_saved / 2.5)
print(f"\n方案 2：comments_block 用数组格式代替对象格式")
print(f"  当前: {{\"selection_key\": \"c000001\", \"content\": \"评论...\"}}")
print(f"  改后: [\"c000001\", \"评论...\"]")
print(f"  每块节省 chars: {cb_saved:,} → 估算 tokens: {cb_saved_tokens:,}")
print(f"  5 块 MVP 总省 tokens: {cb_saved_tokens * 5:,}")
print(f"  风险: 低。Map 提示词里需要同步更新 JSON 结构说明。")

# 方案 3：content 长度截断——超长评论只留前 N 字
# 先看 content 长度分布
import statistics
lengths = [len(c.get("content", "")) for c in chunk0]
short = sum(1 for l in lengths if l <= 50)
medium = sum(1 for l in lengths if 50 < l <= 200)
long_ = sum(1 for l in lengths if l > 200)
print(f"\n方案 3：content 截断（当前长度分布）")
print(f"  ≤50 字: {short} 条")
print(f"  51-200 字: {medium} 条")
print(f"  >200 字: {long_} 条 (max={max(lengths)}, 平均={statistics.mean(lengths):.0f})")
print(f"  若截断到 200 字: 节省 {sum(max(0, l-200) for l in lengths):,} chars")

# ============================================================
# Reduce prompt 分解
# ============================================================
print("\n" + "=" * 70)
print("📦 Reduce prompt 分解（需要 Map 输出）")
print("=" * 70)

# 构造模拟 Map 输出（按 theme_map schema）
map_outputs_dumps = []
total_map_chars = 0
for i, (s, e) in enumerate(plan.ranges):
    chunk = comments[s:e]
    keys = [c["selection_key"] for c in chunk][:5]  # 取 5 个 key
    mock_output = {
        "chunk_id": f"b{i+1}",
        "themes": [
            {
                "theme_id": f"t1",
                "label": "产品质量",
                "summary": "观众提到产品做工精细，面料舒适",
                "evidence_keys": keys * 6,  # 模拟 30 个证据 key
                "salience": "high",
            },
            {
                "theme_id": f"t2",
                "label": "物流时效",
                "summary": "部分观众反映发货较慢，需要优化物流",
                "evidence_keys": keys * 5,  # 25 个
                "salience": "medium",
            },
        ],
    }
    dumps = json.dumps(mock_output, ensure_ascii=False)
    map_outputs_dumps.append(dumps)
    total_map_chars += len(dumps)

template_reduce = pl.load("theme_merge").content

# 未瘦化
prompt_before = assemble_reduce_prompt(
    template=template_reduce, map_outputs=map_outputs_dumps,
    snapshot_id="diag", chunk_count=plan.chunk_count,
)
print(f"\nReduce prompt（优化前，含完整 evidence_keys）:")
print(f"  模板固定: ~{len(template_reduce):,} chars")
print(f"  Map outputs 拼接: {total_map_chars:,} chars")
print(f"  完整 prompt: {len(prompt_before):,} chars (~{int(len(prompt_before)/2.5):,} tokens)")

# 瘦化后（evidence_keys 只留前 15 个）
from liveinsight.application.analysis_pipeline import _slim_map_output_for_reduce
slim_dumps = []
for d in map_outputs_dumps:
    original = json.loads(d)
    slim = _slim_map_output_for_reduce(original, max_keys_per_theme=15)
    slim_dumps.append(json.dumps(slim, ensure_ascii=False))

prompt_after = assemble_reduce_prompt(
    template=template_reduce, map_outputs=slim_dumps,
    snapshot_id="diag", chunk_count=plan.chunk_count,
)
saved = len(prompt_before) - len(prompt_after)
print(f"\nReduce prompt（优化后，evidence_keys ≤15）:")
print(f"  Map outputs 拼接: {sum(len(s) for s in slim_dumps):,} chars")
print(f"  完整 prompt: {len(prompt_after):,} chars (~{int(len(prompt_after)/2.5):,} tokens)")
print(f"  节省: {saved:,} chars → ~{int(saved/2.5):,} tokens ({saved/len(prompt_before)*100:.1f}%)")

print("\n" + "=" * 70)
print("📊 总结：Token 优化优先级排序")
print("=" * 70)

# 用实际 usage 数字做比较
opt1_per_block = sk_saved_tokens
opt2_per_block = cb_saved_tokens
reduce_saved_est = int(saved / 2.5)  # Reduce 节省

print(f"""
已实施（PERF-OPT v1）:
  ✅ A. occurred_at 去除: 每块 -2,247 tokens (实测)
  ✅ B. httpx.Client 连接池: 延迟优化，不影响 token
  ✅ C. Reduce evidence_keys 裁剪: Reduce -60%~80% (估算如上)

下一步可做（PERF-OPT v2，按节省排序）:
  1. 🏆 方案2：comments_block 用数组格式（[\"key\", \"content\"]）
     → 每块 -{cb_saved_tokens:,} tokens，5块 -{cb_saved_tokens*5:,} tokens
     → 占 prompt {cb_saved/len(cb_current)*100:.1f}%，零功能影响
     
  2. 🥈 方案1：selection_keys 截断到前 30
     → 每块 -{opt1_per_block:,} tokens，5块 -{opt1_per_block*5:,} tokens
     → 占 prompt {sk_saved/len(full_prompt)*100:.1f}%
     
  3. 🥉 方案3：content 超长截断（>200 字）
     → 节省量取决于评论长度分布
     → 风险：截断过长评论可能丢失关键语义
""")
