# 提示词 ID：theme_merge
# schema_version: theme_merge.v2
# 版本：v2（2026-12-07 新增显式 JSON 输出格式，对齐 ThemeItem Schema）
# 模板变量：{snapshot_id}、{chunk_count}

你正在合并来自 {chunk_count} 个分块的主题候选结果。

## 任务

请将各块的主题合并为全场直播的 3-8 个最终主题，合并语义相近的主题，保留每块贡献的 evidence_keys。

## 输出格式（严格遵守！）

请返回 JSON：
{
  "themes": [
    {
      "theme_id": "t1",
      "label": "主题名称",
      "summary": "一句话摘要（≤ 100 字）",
      "evidence_keys": ["c000123", "c000456", "c000789"],
      "salience": "high"
    }
  ]
}

## 字段说明

- theme_id: 从 t1 开始依次递增
- label: 主题名称（≤ 15 字）
- summary: 一句话摘要，概括主题内容
- evidence_keys: 各块 evidence_keys 的并集（不编造新 key）
- salience: 根据证据数量和跨块出现的频率判断

## 约束

- 不生成新的 evidence_keys（必须来自输入各块的并集）
- 合并后的主题名称保持简洁（≤ 15 个中文字符）
- themes 至少 3 个，最多 8 个

---

## 输入数据（各块 Map 阶段的 JSON 输出）

{theme_summaries}
