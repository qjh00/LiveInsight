# 提示词 ID：qa_reduce
# schema_version: qa_reduce.v1
# 版本：v1（DEV-09 初始占位版本）
# 模板变量：{snapshot_id}、{chunk_count}

你正在合并来自 {chunk_count} 个分块的问答候选结果。

## 任务

请将各块的问答候选合并为全场直播的最终问答集合，合并语义相近的问题，保留每块贡献的证据引用。

## 约束

- 不生成新的 evidence_keys（必须来自输入各块的并集）
- 问题保持简洁（≤30 个字符）

---

## 输入数据（各块 Map 阶段的 JSON 输出）

{qa_summaries}
