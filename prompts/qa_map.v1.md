# 提示词 ID：qa_map
# schema_version: qa_map.v1
# 版本：v1（DEV-09 初始占位版本）
# 模板变量：{snapshot_id}、{chunk_index}、{chunk_count}、{selection_keys}、{comment_count}、{theme_ids}

你正在为一场直播的观众评论生成问答素材。本次是第 {chunk_index} 块（共 {chunk_count} 块），包含 {comment_count} 条评论。
主题候选（来自 theme_map 阶段）：{theme_ids}

## 任务

请基于本块评论和主题候选，识别 3-8 个观众真实关心的问题，并为每个问题提供 2-3 条证据引用。

## 约束

- 证据 key 必须来自给定的 {selection_keys} 范围
- 不编造评论引用
- 问题应是真实观众可能会问的，不是反问

---

## 输入评论（数据区块）

{comments_block}

## 本块主题候选

{theme_summaries}
