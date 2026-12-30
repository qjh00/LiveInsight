# SpecDD：DEV-34 RAG 历史分析沉淀（本轮增量 PRD / Spec + 技术方案）

> **规格驱动开发（Specification-Driven Development，先定可评审规格再写业务代码）文档。**
> 适用任务：DEV-34「RAG 历史分析结论沉淀（方向 B）」。
> 对应需求：FR-RAG-001（历史结论检索接口）、FR-RAG-002（新分析自动加载历史上下文）、FR-RAG-003（问答跨场检索）。
> **状态**：已通过（产品负责人 2026-12-13 确认）。增量规格，未涉及的既有需求（docs/03-PRD.md 全部 P0/P1/P2）保持有效，不重写产品 PRD。
> **本轮流程**：完整四任务 TDD 流程，无模型调用决策前不切 prompt active 指针。

---

## 0. 本轮问题与用户场景

### 0.1 当前问题

LiveInsight 当前的分析能力严格限定在"单场 Session 的单次快照"范围内。运营在下一场准备复盘时，需要手动翻阅上一场报告寻找相关结论，无法直接复用"同类产品上次出了什么问题"的历史洞察。

具体痛点：

| # | 问题 | 影响严重度 |
|---|------|-----------|
| **P0-1** | 无法跨场检索历史结论 | 运营复盘时想"上次那个产品也有人问尺码吗"，需要手动翻历史报告 |
| **P0-2** | 新分析不参考历史高频主题 | 即使同房间上一场已有"尺码问题高频"结论，新一场的主题归纳也从零开始 |
| **P0-3** | 问答只看当前 Session，无法关联历史 | QA 链路不能"参照上一场的同主题结论"来给出更有价值的回答 |

### 0.2 方案选择

产品负责人已锁定：

| 决策项 | 选择 | 理由 |
|--------|------|------|
| RAG 方向 | **B. 历史分析结论沉淀** | 数据已结构化、与现有能力天然衔接、不破坏证据体系 |
| 检索算法 | **SQLite FTS5 + Jaccard 轻量混合检索** | 零额外依赖、零额外模型调用成本、MVP 量级足够 |
| Prompt 版本策略 | **出新版本（theme_map→v5、theme_merge→v5、qa_map→v8、qa_reduce→v8），保持 active 指针不变，A/B 评估达标再切** | 遵循项目提示词管理规范 |
| 范围边界 | **MVP 限定同房间历史结论** | 避免跨房间语义混乱（参考 Experience #100035174） |

### 0.3 本轮目标

1. 建立历史结论检索能力：纯本地、零模型调用、同房间限定
2. 将检索结果作为"参考上下文"注入新分析和 QA 的 prompt
3. 证据校验程序硬拦截历史 Session 的 selection_key 进入 evidence_keys
4. 全量回归测试零退化

---

## 1. 需求编号与适用范围

### 1.1 功能变更总表

| 事项 | 类型 | 涉及变更物 | 需求映射 | 任务 |
|------|------|-----------|---------|------|
| 检索规则纯函数 | **NEW** | `domain/retrieval_rules.py` | FR-RAG-001 | T1 |
| 检索编排服务 | **NEW** | `application/rag_retriever.py` | FR-RAG-001 | T2 |
| 检索 API 端点 | **NEW** | `api/routes_rag.py` | FR-RAG-001 | T2 |
| prompt 组装扩展 | **MODIFY** | `domain/prompt_assembler.py`（新增 history_context 变量） | FR-RAG-002 | T3 |
| 管线注入历史上下文 | **MODIFY** | `application/analysis.py`、`application/analysis_pipeline.py` | FR-RAG-002 | T3 |
| 证据校验硬拦截历史 key | **MODIFY** | `domain/evidence.py`、`application/evidence_service.py` | BR-RAG-002 | T3 |
| Prompt 新版本 | **NEW VERSION** | `prompts/theme_map.v5.md`、`theme_merge.v5.md`、`qa_map.v8.md`、`qa_reduce.v8.md` | FR-RAG-002/003 | T3 |
| Prompt 注册表 | **MODIFY** | `prompts/registry.yaml`（新增版本条目，active 指针不变） | AGENTS.md §九 | T3 |
| 可选：检索流水表 | **NEW**（可选） | `adapters/db/alembic/versions/0012_retrieval_logs.py` | NFR-OBS-001 | T2 |
| app.py 装配 | **MODIFY** | 注入 RAGRetriever + 注册 routes_rag | — | T2 |

### 1.2 移除项

无。本轮零 API 签名破坏、零既有 prompt 修改、零既有功能删除。

### 1.3 非目标（本轮明确不做）

| 非目标 | 原因 | 重启条件 | 优先级 |
|--------|------|---------|--------|
| 向量数据库 / embedding 模型 | SQLite FTS5 足够支撑 MVP 量级（单房间 ≤50 场） | 单房间历史场次 >100 时性能不满足 | P2 |
| 原始评论跨场检索 | 量大、噪声多、向量化成本高 | 有真实场景需求 + POC 结果可接受 | P2 |
| 外部知识导入（FAQ/SOP） | 改变"只基于用户数据"的产品定位边界 | 产品定位重新评估 | P2 |
| 跨房间检索 | 会引入不可控噪声、违反检索范围契约 | 用户显式需求 + 界面支持范围选择 | P2 |
| 全局知识库 | MVP 限定同房间单用户 | 多租户/团队协作需求 | P3 |
| 检索结果自动写入报告 | 本轮先做能力层，展示层后续迭代 | T4 E2E 验证后 | P2 |

---

## 2. 业务规则

### 2.1 检索范围与契约

| 编号 | 规则 | 说明 |
|------|------|------|
| **BR-RAG-001** | 检索范围严格限定同房间（room_id 相同） | 不擅自扩展到跨房间；参考 Experience #100035174 |
| **BR-RAG-002** | 历史结论只作为"参考上下文"，不作为当前结论的直接证据 | 最终分析的 evidence_keys 必须来自当前 Session 的快照；历史 Session 的 selection_key 由程序硬拦截 |
| **BR-RAG-003** | 检索结果上限：最多返回 5 条 | 控制 prompt 膨胀，避免上下文过长 |
| **BR-RAG-004** | 每条检索结果截断到 200 字 | 同上 |
| **BR-RAG-005** | 只检索 succeeded 状态的主题分析结论 | failed/empty/interrupted/cancelled 的 run 不参与 |
| **BR-RAG-006** | 检索触发条件：新主题分析/QA 启动时自动触发；也提供独立 API 端点手动触发 | — |

### 2.2 检索算法

| 编号 | 规则 | 说明 |
|------|------|------|
| **BR-RAG-007** | 混合检索：SQLite FTS5 BM25 关键词召回 + Jaccard 语义重排 | — |
| **BR-RAG-008** | BM25 关键词提取：从用户问题 / 当前 Session 主题标签中提取 2-gram 关键词 | 纯本地，零模型调用 |
| **BR-RAG-009** | Jaccard 重排：BM25 召回结果用 Jaccard 相似度做语义重排，提升语义匹配度 | — |
| **BR-RAG-010** | 同一场景内的多个主题结论，取 BM25 最高分的前 2 条 | 避免同一场景的多个相似主题挤占结果名额 |

### 2.3 Prompt 与证据边界

| 编号 | 规则 | 说明 |
|------|------|------|
| **BR-RAG-011** | history_context 在 prompt 中的角色：明确标注"参考上下文，不可直接引用" | — |
| **BR-RAG-012** | 证据校验硬拦截：任何不属于当前快照 selection_key 集合的 key（包括历史 Session 的），一律标记为 invalid，不得进入 valid_keys | 由 EvidenceService 在 Reduce 阶段统一校验 |
| **BR-RAG-013** | 模型输出中提到的历史 Session selection_key，EvidenceService 必须保留原始 violation 记录，但不进入 valid_keys | 透明可追溯 |

---

## 3. 数据结构与接口

### 3.1 新增数据结构（domain 层）

```python
# domain/models.py 新增

@dataclass(frozen=True)
class RAGRetrievalResult:
    """单条检索结果。纯函数产物，无框架依赖。"""
    session_id: str                # 来源场次 ID
    room_id: str                   # 来源房间 ID（冗余，便于快速过滤）
    theme_label: str               # 主题标签
    summary: str                   # 结论摘要（已截断 ≤200 字）
    evidence_count: int            # 原始证据数量（支撑力度参考）
    run_id: str                    # 来源分析 run ID

@dataclass(frozen=True)
class RAGContext:
    """注入 prompt 的历史上下文容器。"""
    items: list[RAGRetrievalResult]  # 最多 5 条
    total_history_sessions: int      # 同房间历史成功场次总数（覆盖声明用）
    retrieval_latency_ms: float      # 检索耗时（观测用）
```

### 3.2 新增端口协议（ports 层）

```python
# ports/repositories.py 新增（可选，如果走独立仓储）

@runtime_checkable
class HistoryConclusionPort(Protocol):
    """历史结论检索端口。"""
    def list_succeeded_conclusions_by_room(
        self, room_id: str, limit: int = 50
    ) -> list[Conclusion]: ...
```

### 3.3 新增 API 端点

| 端点 | 方法 | 鉴权 | 说明 |
|------|------|------|------|
| `/api/rag/retrieve` | GET | 读端点自动放行 | 手动触发检索：`?session_id=<当前场次>&query=<关键词或问题>` |
| `/api/rag/status/{session_id}` | GET | 读端点自动放行 | 查看某场次的历史上下文检索状态（可选，用于观测） |

### 3.4 Prompt 模板变量新增

| Prompt ID | 现有变量 | 新增变量 | 约束 |
|-----------|---------|---------|------|
| `theme_map` v5 | snapshot_id, chunk_index, chunk_count, selection_keys, comment_count | **history_context** | 为空时渲染"（无历史参考）"占位符 |
| `theme_merge` v5 | snapshot_id, chunk_count, theme_summaries | **history_context** | 同上 |
| `qa_map` v8 | user_question, conversation_context, snapshot_id, chunk_index, chunk_count, selection_keys, comment_count | **history_context** | 同上 |
| `qa_reduce` v8 | user_question, conversation_context, snapshot_id, chunk_count, qa_summaries | **history_context** | 同上 |

---

## 4. 异常处理

| 编号 | 异常场景 | 处理方式 | 阶段 |
|------|---------|---------|------|
| **EXC-RAG-001** | 同房间无历史 Session | 正常返回空 RAGContext，不报错；prompt 中 history_context 渲染为占位符 | 检索编排 |
| **EXC-RAG-002** | 所有历史 Session 都没有 succeeded 主题分析 | 同 EXC-RAG-001 | 检索编排 |
| **EXC-RAG-003** | SQLite FTS5 表不存在或查询失败 | 降级为纯关键词 `LIKE '%xxx%'` 模糊匹配；仍失败则返回空列表并记录 warning | 检索规则 |
| **EXC-RAG-004** | 历史结论文本超长（>5000 字） | 按字数硬截断到 200 字，记录 warning 日志 | 检索规则 |
| **EXC-RAG-005** | 检索超时（>2 秒） | 返回空列表，不阻断主流程 | 检索编排 |
| **EXC-RAG-006** | Prompt 组装时 history_context 为空 | 渲染占位符 `（无历史参考）`，prompt 体积不变 | prompt_assembler |

---

## 5. 验收标准（Given-When-Then）

### 5.1 检索能力验收

| 编号 | Given | When | Then | 层级 |
|------|-------|------|------|------|
| **AC-RAG-001** | 同房间有 3 场已完成分析的历史 Session，其中一场有"尺码问题"主题结论 | 调用 `/api/rag/retrieve?session_id=ses_current&query=尺码` | 返回最多 5 条结果，至少 1 条包含"尺码"相关 theme_label | 集成 |
| **AC-RAG-002** | 跨房间有历史 Session，但当前房间无历史 | 调用检索接口 | 返回空列表，HTTP 200，不报错 | 集成 |
| **AC-RAG-003** | 历史 Session 有 failed 状态的 run | 检索 | failed run 的 conclusions 不参与检索 | 单元 |
| **AC-RAG-004** | 历史 Session 有 10 条相关结论 | 检索 | 返回不超过 5 条，且同一场景内的相似主题被去重 | 单元 |

### 5.2 管线注入验收

| 编号 | Given | When | Then | 层级 |
|------|-------|------|------|------|
| **AC-RAG-005** | 同房间有历史 Session 结论 | 启动新的主题分析 | theme_map / theme_merge 的 prompt 中 history_context 区块包含历史结论摘要 | 集成 |
| **AC-RAG-006** | 同房间无历史 Session | 启动新的主题分析 | prompt 中 history_context 区块渲染为占位符，不报错 | 集成 |
| **AC-RAG-007** | 同房间有历史 Session 结论 | 启动新的 QA 问答 | qa_map / qa_reduce 的 prompt 中同样包含 history_context | 集成 |

### 5.3 证据边界验收

| 编号 | Given | When | Then | 层级 |
|------|-------|------|------|------|
| **AC-RAG-008** | 模型输出的 evidence_keys 中包含历史 Session 的 selection_key | EvidenceService 校验 | 该 key 被标记为 invalid，进入 violations，不进入 valid_keys | 单元 |
| **AC-RAG-009** | 模型输出的 evidence_keys 中部分是当前快照 key、部分是历史 key | EvidenceService 校验 | 当前快照 key 进入 valid_keys，历史 key 进入 violations，两条流水同时记录 | 单元 |

### 5.4 回归验收

| 编号 | Given | When | Then | 层级 |
|------|-------|------|------|------|
| **AC-RAG-010** | 全量代码 | 运行全量回归测试 | 零功能退化，所有既有测试通过 | 全量回归 |

---

## 6. 技术方案

### 6.1 架构影响图

```
                     ┌───────────────────────────────────────┐
                     │           现有架构（不变）              │
                     ├───────────────────────────────────────┤
                     │  ports/          domain/              │
                     │  ├─ model_gateway    ├─ models         │
                     │  └─ repositories     ├─ evidence      │
                     │                     ├─ chunking       │
                     │                     └─ qa_rules       │
                     └────────────┬──────────────────────────┘
                                  │
      ┌───────────────────────────┼───────────────────────────┐
      │                           │                           │
      ▼                           ▼                           ▼
┌───────────────┐        ┌──────────────────────┐    ┌───────────────────────┐
│  NEW           │        │  MODIFY               │    │  NEW                    │
│  retrieval_rules│       │  evidence.py (+硬拦截) │    │  routes_rag.py          │
│  (纯函数)       │        │  prompt_assembler.py  │    │  (API 端点)             │
│                 │        │  (+history_context)   │    │                         │
└───────────────┘        └──────────┬───────────┘    └───────────────────────┘
      │                              │                              │
      ▼                              ▼                              ▼
┌───────────────┐        ┌──────────────────────┐    ┌───────────────────────┐
│  NEW           │        │  MODIFY               │    │  NEW                    │
│  rag_retriever │        │  analysis_pipeline.py │    │  retrieval_logs (可选)  │
│  (编排服务)     │        │  (+接收/注入history) │    │  (alembic迁移)          │
└───────────────┘        └──────────────────────┘    └───────────────────────┘
```

### 6.2 检索算法详细设计

**两阶段混合检索**：

```
阶段 1：BM25 召回（SQLite FTS5）
  输入：用户问题 / 当前 Session 主题标签 → 2-gram 关键词列表
  查询：SELECT * FROM conclusions WHERE summary MATCH 'keyword1 OR keyword2 ...'
  输出：按 BM25 rank 排序的候选集合（上限 20 条）

阶段 2：Jaccard 重排（纯 Python）
  对阶段 1 候选集合，计算每个结论 summary 与查询词的 Jaccard 相似度
  Jaccard(A, B) = |set(A) ∩ set(B)| / |set(A) ∪ set(B)|
  重排后取 Top-5

阶段 3：同场景去重
  按 run_id 分组，每组只保留最高分的 1-2 条
```

**零依赖保证**：
- FTS5：SQLite 内置，SQLite ≥3.7.4 原生支持 BM25，无需额外安装
- Jaccard：Python 标准库 `set` 操作，无外部依赖

### 6.3 Prompt 新版本设计原则

| Prompt | 版本变更 | 变更策略 | 说明 |
|--------|---------|---------|------|
| theme_map | v4 → v5 | v4 全文只增不减，新增 history_context 区块 | history_context 为空时渲染占位符，不影响首轮行为 |
| theme_merge | v4 → v5 | 同上 | 同上 |
| qa_map | v7 → v8 | v7 全文只增不减，新增 history_context 区块（在 conversation_context 之后） | history_context 不影响现有多轮约束 |
| qa_reduce | v7 → v8 | 同上 | 同上 |

**Prompt history_context 区块示例**：
```
--- 历史参考上下文（仅供参考，不可直接引用）---
（无历史参考）
--- 或 ---
[历史场次 ses_abc123] 主题"尺码/尺寸"：用户多次询问尺码是否标准、不同身材推荐
[历史场次 ses_def456] 主题"价格/优惠"：有人反馈活动期间价格波动、询问是否还有额外优惠
--- 历史参考结束 ---
```

### 6.4 证据硬拦截设计

在 `evidence.py` 的 Map 和 Reduce 校验中新增：

```python
def _is_external_session_key(key: str, current_selection_keys: set[str]) -> bool:
    """判断 key 是否来自外部 Session（非当前快照）。"""
    if key in current_selection_keys:
        return False  # 属于当前快照，合法
    # 检查是否是合法格式但不在当前集合 → 判定为外部 Session key
    if _is_valid_selection_key_format(key):
        return True
    # 非法格式 → FORMAT_INVALID
    return False  # 让现有 FORMAT_INVALID 处理
```

关键：**外部 Session key 进入 violations 但保留原文**（透明可追溯），不进入 valid_keys。与现有非法 key 处理逻辑一致，无需新增异常类型。

### 6.5 数据库变更（可选）

| 变更 | 类型 | 说明 |
|------|------|------|
| `retrieval_logs` 表 | 可选新增 | 记录检索流水：session_id, room_id, query, hit_count, latency_ms, created_at |
| SQLite FTS5 虚表 | 可选新增 | `CREATE VIRTUAL TABLE IF NOT EXISTS conclusions_fts USING fts5(conclusion_id, summary, theme_label, room_id, run_id, content='conclusions', content_rowid='rowid')` |

**注意**：FTS5 虚表与 conclusions 表同步需要触发器，增加复杂度。MVP 可选先不用 FTS5 虚表，直接对 conclusions 表的 summary 列做 LIKE 查询，等需要时再加。

### 6.6 成本估算

| 项目 | 说明 |
|------|------|
| 开发工作量 | ~4 个 Task，每个 Task 独立验收 |
| 模型调用增量 | 零（检索是纯本地操作）；仅 prompt history_context 区块每块多 ~500 token，估算 5-10% 增量 |
| 存储增量 | retrieval_logs 表（可选），无其他 |
| 运行延迟 | 检索预估 <100ms（同房间 ≤50 场历史），完全不阻断主流程 |

---

## 7. 测试策略

### 7.1 测试分层

| 层级 | 新增用例数 | 核心覆盖点 | 对应 Task |
|------|-----------|-----------|----------|
| 单元 | ~15 | 检索规则纯函数（BM25 打分模拟、Jaccard 重排、边界截断、空输入处理、同场景去重、外部 key 拦截） | T1 + T3 |
| 契约 | ~5 | prompt 新版本 schema 校验、模板变量白名单包含 history_context、registry.yaml 格式正确 | T3 |
| 集成 | ~10 | 检索 API 端到端、主题分析自动加载历史上下文、QA 自动加载历史上下文、证据校验硬拦截历史 key、FTS5 降级 LIKE | T2 + T3 |
| E2E | ~2 | 两场同房间 Session：第一场造"尺码问题"，第二场看主题分析是否正确参考历史；历史 key 是否被正确拦截 | T4 |
| 全量回归 | 0 | 运行全部既有测试，零退化 | T4 |

### 7.2 现有测试影响面

| 现有模块 | 是否需要修改 | 说明 |
|---------|-------------|------|
| `tests/unit/test_evidence.py` | 可能需要新增用例 | 外部 Session key 拦截场景 |
| `tests/integration/test_map_reduce.py` | 可能需要新增用例 | history_context 注入后管线仍正常执行 |
| 其他既有测试 | 不应需要修改 | history_context 为空时不影响现有行为 |

---

## 8. 任务拆分（可独立验收）

| 任务 ID | 名称 | 依赖 | 验收标准 | 核心产出 |
|---------|------|------|---------|---------|
| **DEV-RAG-01-T1** | 检索规则纯函数层 | 无 | `retrieval_rules.py` 通过 15+ 单元测试；BM25/Jaccard 逻辑纯函数无框架依赖；空输入、超长截断、同房间过滤等边界覆盖 | `domain/retrieval_rules.py` + `tests/unit/test_retrieval_rules.py` |
| **DEV-RAG-01-T2** | 检索编排服务 + 仓储扩展 + API | T1 | `rag_retriever.py` 正确聚合同房间历史 conclusions；检索 API `/api/rag/retrieve` 正确返回；FTS5 降级 LIKE 正常工作；可选 retrieval_logs 迁移脚本 | `application/rag_retriever.py` + `api/routes_rag.py` + 可选 alembic 迁移 |
| **DEV-RAG-01-T3** | Prompt 新版本 + 管线注入 + 证据硬拦截 | T2 | theme_map/merge→v5、qa_map/qa_reduce→v8 新版本登记；prompt_assembler 正确组装 history_context；EvidenceService 硬拦截外部 key；全量回归测试零退化 | 4 个新 prompt 文件 + registry.yaml 更新 + pipeline 改造 + evidence 改造 |
| **DEV-RAG-01-T4** | E2E 验证 + 全量回归 + 旧功能零退化 | T3 | E2E 测试验证跨场参考效果；全量回归通过；可选：history_context 在报告 UI 上展示 | 测试报告 + 回归报告 |

---

## 9. 风险与缓解

| 风险 | 可能性 | 影响 | 缓解措施 |
|------|--------|------|---------|
| SQLite FTS5 在某些 Windows 安装上不支持 | 低 | 检索失败 | 代码内置降级路径：FTS5 不可用时自动降级 LIKE 查询，再失败返回空列表 |
| 历史结论过多导致检索变慢 | 低 | 用户体验 | 设置硬上限 2 秒超时，超时返回空列表不阻断主流程；BR-RAG-005 已限定只查 succeeded run |
| history_context 导致模型输出 evidence_keys 混淆 | 中 | 证据质量 | BR-RAG-012/013 证据硬拦截是确定性程序实现，不依赖提示词 |
| Prompt 新版本引入首轮退化 | 中 | 分析质量 | active 指针不切，通过 A/B 评估验证达标后再切；history_context 为空时渲染占位符不影响首轮行为 |
| 检索范围被意外扩展到跨房间 | 低 | 结果语义混乱 | 检索编排层强制过滤 room_id，纯函数层也做二次校验；参考 Experience #100035174 |

---

## 10. 决策记录

| 日期 | 决策 | 决策者 | 说明 |
|------|------|--------|------|
| 2026-12-13 | 选择 RAG 方向 B（历史分析结论沉淀） | 产品负责人 | 方向 B 与现有能力天然衔接、数据已结构化、不破坏证据体系 |
| 2026-12-13 | 使用 SQLite FTS5 + Jaccard 混合检索 | 产品负责人 | 零额外依赖、零额外模型调用成本 |
| 2026-12-13 | Prompt 出新版本，active 指针不变 | 产品负责人 | 遵循项目提示词管理规范，A/B 评估达标再切 |
| 2026-12-13 | 范围限定同房间历史结论 | 产品负责人 | 避免跨房间语义混乱 |
