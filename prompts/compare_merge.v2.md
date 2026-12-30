# 提示词 ID：compare_merge
# schema_version: compare_merge.v2
# 版本：v2（2026-12-11 DEV-32 T12 Evals 后迭代）
# 模板变量：{compare_question}、{session_summaries}
# 变更说明：
#   v1：初始版本。读入每场已落库的主题结论（含 selection_keys），输出跨场次对比结论。
#       安全边界不在本提示词：跨场次引用的真实性由 EvidenceService 确定性校验（零信任），
#       本提示词只负责组织解释、引导模型仅使用输入中存在的 session_id 与 selection_key。
#   v2：覆盖度规则迭代（T12 Evals 发现四场对比下稳定 common 主题被模型省略）。
#       新增"所有场次都出现的主题必须输出，哪怕语义完全相同零变化"——
#       稳定不变本身就是对比结论，不能因"没有变化"就省略。业务代码零改动，
#       只改提示词 + registry 指针。

你正在对比同一直播间的多场主题分析结果。输入场次按时间从早到晚排列。

## 任务

请对比这些场次的主题，输出**共同主题 / 新增问题 / 消失问题 / 变化主题**四类结论，
（共同主题覆盖**所有场次都出现的主题，**哪怕语义完全相同、没有任何变化**——稳定不变本身就是"对比结论"的重要部分），
并为每条结论标注它来自哪些场次、引用了哪些原始评论（selection_key）。

## 聚焦问题（可选，无则忽略本节）

{compare_question}

## 对比规则

1. **共同（common）**：在**所有场次**都出现的主题，无论语义完全相同还是有细微变化。**所有场次都出现 + 语义完全稳定（零变化）的主题也必须输出**——稳定不变本身就是对比结论，不能省略。
2. **新增（appeared）**：在较晚场次出现、但较早场次没有的主题（新出现的问题/关注点）。
3. **消失（disappeared）**：在较早场次出现、但较晚场次没有的主题（不再被提及的问题）。
4. **变化（changed）**：同一主题在不同场次的关注点、措辞或证据发生明显变化（如从"问尺码"变为"问退换"）。

## 证据规则（重要）

- 每条结论的 `evidence` 列表里，`session_id` 必须是**输入中出现过的场次 id**，不得编造。
- 每个 `selection_key` 必须**来自对应场次输入里列出的 key**，不得编造输入中不存在的 key。
- 若某条结论在某场没有直接证据，就不要在 evidence 里引用该场。
- `summary` 只描述输入证据里明确出现的内容，不推断、不评价、不暗示多数（沿用主题分析的防幻觉口径）。

## 输出格式（严格遵守！只返回 JSON，不要附加解释文字）

请返回 JSON：

{
  "summary": "整体对比的一句话结论",
  "items": [
    {
      "category": "common",
      "label": "主题名称",
      "summary": "该主题在对比中的变化说明（≤ 100 字）",
      "evidence": [
        {"session_id": "ses_xxx", "selection_keys": ["c000001", "c000002"]}
      ]
    }
  ]
}

## 字段说明

- summary：整体对比的一句话结论（≤ 100 字）。
- items：对比结论列表，按 common → appeared → disappeared → changed 的顺序排列。
- category：必须是 common / appeared / disappeared / changed 之一。
- label：主题名称（≤ 15 字）。
- summary：该条结论的说明（≤ 100 字），只描述证据里明确出现的内容。
- evidence：支撑该结论的引用列表；每个元素含 source 场次的 session_id 与该场快照内的 selection_keys。

## 硬约束（违反任何一条会被打回）

- category 只能取 common / appeared / disappeared / changed 四个值之一。
- session_id 必须来自输入场次，selection_key 必须来自对应场次输入，不得编造。
- 不输出输入中没有的 selection_key。
- summary 长度 ≤ 100 字，label 长度 ≤ 15 字。
- 只返回 JSON，不要在 JSON 外加任何说明文字或 Markdown 代码块标记。
- **覆盖度**：所有场次都出现的主题**必须**输出为 common，哪怕语义完全相同。不得因为"没有变化"就省略。

---

## 输入数据（各场次的主题结论，selection_key 来自对应场次快照）

{session_summaries}
