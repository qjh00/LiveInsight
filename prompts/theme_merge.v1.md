# 提示词 ID：theme_merge
# schema_version: theme_merge.v1
# 版本：v1（DEV-09 初始占位版本）
# 模板变量：{snapshot_id}、{chunk_count}

你正在合并来自 {chunk_count} 个分块的主题候选结果。

## 任务

请将各块的主题合并为全场直播的 3-8 个最终主题，合并语义相近的主题，保留每块贡献的 evidence_keys。

## 约束

- 不生成新的 evidence_keys（必须来自输入各块的并集）
- 合并后的主题名称保持简洁（≤15 个中文字符）

---

## 输入数据（各块 Map 阶段的 JSON 输出）

{theme_summaries}
