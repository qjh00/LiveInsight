# SpecDD（规格驱动开发）：DEV-43 性能收口、低风险加固、评估基建与历史孤儿数据治理轮

> **规格驱动开发（Specification-Driven Development，SPEC DD：先形成可评审规格，确认后再写测试与业务代码）文档。**
> 适用任务：需求池 #19 + #20 + #21 + #23（产品负责人 2026-12-20 确认本轮目标）。
> 关联既有需求与文档：`docs/03-PRD.md`（FR-SES-001、FR-IMP-001、FR-DATA-001、SEC-004、SEC-007）、`docs/04-UX-design.md` §14/§15、`docs/05-architecture.md` §24/§25、`specs/dev-41-session-data-ux-and-evidence-round.md`、`specs/dev-42-p2-session-clarity-collection-room-and-cleanup-round.md`、`docs/08-test-plan.md` §12、`docs/09-evaluation-report.md` §14.6、`docs/10-project-retrospective.md` §9。
> **状态：已确认（2026-12-20）。产品负责人已确认 Q-43-1～Q-43-8 全部按推荐方案执行（D-43-1～D-43-8，见 §5）；下一步产出增量技术方案并等待确认后进入 TDD 实现。** 当前阶段**不修改业务代码、Prompt、模型或数据库**。
> **默认约束（除产品负责人另行确认外）**：零付费模型调用；零 Prompt/模型/分析算法变更；优先零数据库 schema（表结构）迁移；不改动真实开发库数据，真实数据修复须先 dry-run 并经产品负责人确认；不提交、不推送、不部署。
> 本文是增量 Spec，不重写整份产品 PRD；未涉及的既有需求保持有效。

---

## 0. 当前问题、用户场景与本轮目标

### 0.1 已确认问题（证据 = 代码现状 + QA/评估记录 + 只读数据观察）

| # | 需求池 | 问题 | 证据（文件/位置/实测） | 影响 | 优先级 |
|---|---|---|---|---|---|
| B-43-01 | #19 | **场次列表批次计数 N+1 查询**：`/` 渲染场次行时逐个场次调用 `list_by_session(s.id, limit=200)` 求 `batch_count` | `api/routes_pages.py` `_session_list_rows`；`backup/dev-42-perf/baseline.txt`（29 场）`/` 31 SQL；`final_t7.txt`（5 场）`/` 7 SQL；每增加一个展示场次 +1 条批次查询 | 数据量增大时首页查询数线性增长；块级性能随场次数恶化 | P2（本轮 #19） |
| B-43-02 | #19 | **`/analysis` 主来源统计性能未达既定目标**：`/analysis` 用 `comment_repo.source_type_counts(all_session_ids)` 对全量评论做一次聚合（约 1.5 万条），DEV-41 相对原基线 +38.1%，超过已确认的 ≤30% 目标 | `api/routes_analyses.py` 约 L294；`api/session_view_helpers.py` `_source_counts`；DEV-41 性能记录：原基线 24.4 ms / 30 SQL → DEV-41 终值 33.7 ms / 33 SQL（+38.1%）；DEV-42 T0 35.7 ms / 33 SQL；T7 后 5 场 28.3 ms / 33 SQL | `/analysis` 首屏比历史基线慢约 9 ms；原定性能目标未闭环 | P2（本轮 #19） |
| B-43-03 | #19 | **`/` 筛选路径先全量取数、全量统计再在 Python 内筛选**：`/` 先 `session_repo.list(limit=500)`，再对全部场次做来源统计，再 `filter_sessions`，最后取前 50；带筛选时仍对未命中场次做统计与批次读取 | `api/routes_pages.py` `data_home_page` 约 L350–L470；`api/session_view_helpers.py` `parse_filter_params` / `filter_sessions` | 筛选条件无法提前缩小扫描范围；与 N+1 叠加放大开销 | P2（本轮 #19） |
| B-43-04 | #20 | **清理脚本路径未限制在项目根内**：`_resolve_under_project` 对绝对路径直接沿用，`--manifest/--output/--write-manifest` 可指向项目根外，存在误读/误写外部文件风险（独立 QA Q-42-02） | `scripts/cleanup_test_sessions.py` 约 L140–L165；`backup/qa-dev42/` QA 记录 | 本地运维脚本越界写文件；误操作时可能覆盖项目外文件 | P3（本轮 #20） |
| B-43-05 | #20 | **合规关闭态仍展示全局采集地址**：`_collector_panel_context` 始终返回全局 `LIVEINSIGHT_COLLECTOR_ROOM_URL`，`_collector_panel.html` 在合规开关关闭时仍显示该地址及“全局配置”来源（独立 QA Q-42-03；DEV-42 A-42-07 只要求展示当前场次平台/模式/已保存地址） | `api/routes_pages.py` `_collector_panel_context` 约 L125–L190；`web/templates/sessions/_collector_panel.html` 合规关闭分支；`backup/qa-dev42/` | 合规关闭时仍暴露全局配置值（虽非密钥）；与规格展示范围不一致 | P3（本轮 #20，展示策略待确认） |
| B-43-06 | #20 | **`PATCH /api/v1/sessions/{sid} {"room_id": ""}` 写入空字符串**：创建场次时 `room_id` 空值会转为 `None`，但 PATCH 空串不被路由校验拦截并按 `""` 落库（独立 QA Q-42-04） | `api/routes_sessions.py` PATCH 分支；`application/sessions.py` create 约 L105（`room_id.strip() if room_id else None`）；`adapters/db/repositories.py` `SqlSessionRepository.update` | 同义“未设置”在库内存在 `NULL` 与 `""` 两种状态；API 响应返回 `""` | P3（本轮 #20，空值语义待确认） |
| B-43-07 | #21 | **`scripts/eval_golden.py` 与异步接口/现有 demo 夹具脱节**：① 提交主题分析后只读取 HTTP 202/初始响应，不轮询终态，直接运行 4 场景 `ok_complete` 为 0/4；② fixture 按 5 块设计，但当前 `demo/load` 只有 69 条评论且默认分块参数只产生 1 块：`fake_chunk3_fail` 实际在第一块就失败（缺 `"1"`），无法覆盖“前 2 块成功、第 3 块失败”的部分失败场景；`fake_ok` 第 5 块引用的 `c000080/c000086` 超出 69 个 selection_key，导致 2 条引用被校验标记 invalid；③ 脚本构造 `AnalysisPipeline(model_gateway=fake, settings=settings)` **未传 `prompt_loader`**（真实 `app.py` L269–L270 传入 `PromptLoader(_root)`），隔离运行 `runs.prompt_version/prompt_sha256` 为 `null` 且使用 fallback 模板 | `scripts/eval_golden.py` 约 L87–L170、L175–L250；`tests/fixtures/golden/*.json`；`app.py` L228–L270；`backup/qa-ai-evals-dev42/candidate_eval_golden.json`、`candidate_offline_eval.json` | 评估脚本不可作为可重复门禁；夹具不能真正验证部分失败/恢复；评估运行缺少提示词指纹 | P2（本轮 #21） |
| B-43-08 | #21 | **基线预算字段与说明不一致**：`backup/dev-39-20261219/results/summary.json` 的 `budget.actual_usage_total_tokens=8,925,886`，同文件 `budget.note` 却写“实际 9,031,915 tokens”，`docs/09-evaluation-report.md` §14 引用 8,925,886 | `backup/dev-39-20261219/results/summary.json`；`docs/09-evaluation-report.md` §14 | 成本口径不一致，后续预算/评估报告无法复核对账 | P3（本轮 #21，只对账与标注，不改历史原始数据） |
| B-43-09 | #23 | **历史孤儿数据仍存在**：开发库 `PRAGMA foreign_key_check` 报 6 条外键违规（均为 DEV-42 T7 清理前已存在，T7 前后不变）：`run_chunks` 缺失所属 `runs` 2 行（`run_082e28e50624`、`run_64c4ebc01dde`，均为 chunk_no=1、started_at/finished_at 均为 2026-12-20 02:51:51）；`snapshot_comments` 缺失所属 `snapshots` 4 行（`snap_104ae83f23c2` 的 `对比评论C_早/对比评论C_晚`、`snap_4bffa253a3db` 的 `对比评论D_早/对比评论D_晚`）；其余父子关系只读盘点均为 0 | `data/liveinsight.db` 只读查询；`backup/cleanup-test-data/20261220-041635/cleanup_report.json`；QA Q-42-06 | 数据库完整性告警持续存在；`DataManagementService` 级联删除未覆盖这类历史残留 | P3（本轮 #23） |

> 说明：DEV-42 遗留的性能项与低风险项均非阻断交付，当前候选全量 pytest **1785 passed**、AI Evals 同源核验通过；本轮目标是**收口加固**，不新增业务功能。

### 0.2 相关用户场景

1. **运营打开 `/` 并筛选场次**：场次数量与评论数增长后，首页与筛选仍保持稳定响应；不能因为渲染 30 个场次就发出 30 条批次查询。
2. **运营进入 `/analysis` 分析页**：主来源下拉标签/筛选与之前完全一致，但首屏不再因 1.5 万条评论的全量聚合明显变慢，恢复到已确认的 ≤30% 性能目标内。
3. **运维执行清理脚本**：若把 manifest 或输出路径误传到项目目录外（绝对路径、`..`、符号链接逃逸），脚本明确拒绝且不改任何文件；合法路径（`backup/cleanup-test-data/...`）行为不变。
4. **用户/合规审阅查看采集卡**：合规开关关闭时只看到当前场次的平台/模式与已保存地址（如产品确认收敛），不展示未启用能力的全局配置值。
5. **API 调用方维护场次房间标识**：传入 `room_id=""` 时有明确、一致、可预期的结果（清空为 `NULL`/拒绝/无操作，按产品确认策略），不再产生两种“未设置”表示。
6. **开发者/评估者运行黄金场景评估**：`scripts/eval_golden.py` 一条命令得到 4 个场景的真实终态（含第 3 块失败的部分成功场景），运行记录带完整 Prompt 版本/指纹，输出与当前 `demo` 和夹具完全对齐；预算记录可对账。
7. **数据治理者处理历史孤儿**：先只读列出孤儿（当前 2 + 4 = 6 行），确认后备份、事务删除、复核外键检查归零与其他表行数不变，可幂等重跑，可回滚。

### 0.3 本轮目标

- **目标 G1（#19）**：消除 `/` 场次批次计数 N+1；在固定性能数据集上让 `/analysis` 达到 DEV-41 已确认性能目标（≤原基线 30%），并收口 `/` 筛选查询路径；筛选与展示语义（除 Q-43-1 确认的批次计数口径外）不改变。
- **目标 G2（#20）**：完成 3 项低风险加固——清理脚本路径限制在项目根内；合规关闭态采集卡展示策略（按 Q-43-3 确认）；`PATCH room_id=""` 空值语义统一（按 Q-43-4 确认）。
- **目标 G3（#21）**：修复 `scripts/eval_golden.py` 异步终态轮询与 5 块夹具/场景期望，使其真正覆盖正常、部分失败、格式错误、空响应；隔离装配与真实 `app.py` 对齐（`prompt_loader`），运行记录 `prompt_version/prompt_sha256/prompt_assembled_sha256` 非空且与 active 注册表一致；对账 DEV-39 预算 8,925,886 vs 9,031,915 tokens 差异并建立单一口径。
- **目标 G4（#23）**：完成历史孤儿数据治理方案：工具先只读盘点、确认后备份并用事务只删除确认的孤儿行（先限 `run_chunks→runs`、`snapshot_comments→snapshots` 两类），复核 `PRAGMA foreign_key_check` 归零/仅余未纳入项、其他表行数不变、审计报告齐全；真实开发库执行须经产品负责人确认（参照 DEV-42 T7）。

### 0.4 非目标（明确不做）

1. 不新增任何业务功能、页面、路由或分析能力；不改变 `/`、`/data`、`/analysis`、`/compare` 的信息架构与核心交互。
2. 不改 Prompt、模型、评估集题目、分析/问答/对比算法；不发起真实 LLM/付费调用；不重做 AI 质量评估（仅修复评估基建与可追溯性）。
3. 不做 `/analysis` 结果缓存/复杂分布式架构；不引入新外部依赖。
4. 不调整 DEV-42 已完成的采集地址规则、场次说明/回执/零数据引导、清理脚本白名单业务逻辑（除路径边界与 Q-43 确认项）。
5. 不做生产数据库操作、不清理任何非孤儿数据、不删除/修改有效会话、评论、快照、结论、报告、审计或备份；不重新执行测试场次清理。
6. 不做部署、提交、推送；无真实用户上线数据，实际用户价值仍为待验证。
7. 除非 Q-43-2 明确批准，不新增 Alembic 迁移/数据库表结构变更（包括索引）；如为 `/analysis` 达标必须新增索引，须先提供实测证据并经确认后单独实施。

---

## 1. 需求范围与功能变更清单

### 1.1 本轮变更清单（编号用于验收追踪）

| 编号 | 需求池 | 类型 | 变更摘要 | 主要涉及文件（实现阶段预计） |
|---|---|---|---|---|
| R-43-01 | #19 | 优化 | `/` 场次列表批次计数改为一次批量聚合查询，消除 N+1 | `adapters/db/repositories.py`、`api/routes_pages.py` |
| R-43-02 | #19 | 优化 | `/analysis` 主来源统计性能达标（优先零 schema；若需覆盖索引按 Q-43-2 决策） | `api/routes_analyses.py`、`api/session_view_helpers.py`、`adapters/db/repositories.py`（可选迁移） |
| R-43-03 | #19 | 优化 | `/` 筛选路径收口：在不改变筛选语义前提下减少无效统计/查询，并纳入性能复测 | `api/routes_pages.py`、`api/session_view_helpers.py`、`adapters/db/repositories.py` |
| R-43-04 | #20 | 加固 | 清理脚本 `--manifest/--output/--write-manifest` 限制在项目根内，越界退出 1 且无副作用 | `scripts/cleanup_test_sessions.py`、`tests/unit/test_cleanup_test_sessions_script.py` |
| R-43-05 | #20 | 策略修改 | 合规关闭态采集卡不再展示全局采集地址（按 Q-43-3）；当前场次平台/模式/已保存地址只读保留 | `api/routes_pages.py`、`web/templates/sessions/_collector_panel.html` |
| R-43-06 | #20 | 规则统一 | `PATCH room_id=""` 空值语义统一（按 Q-43-4）；空白串仍 400，其他输入不变 | `api/routes_sessions.py`、`application/sessions.py`、`adapters/db/repositories.py` |
| R-43-07 | #21 | 评估基建修复 | `scripts/eval_golden.py` 异步终态轮询、夹具/场景对齐、补齐 `prompt_loader` 装配与指纹断言、预算口径对账 | `scripts/eval_golden.py`、`tests/fixtures/golden/*.json`、新增 `tests/unit/test_eval_golden_script.py`、评估文档 |
| R-43-08 | #23 | 运维工具+数据治理 | 新增孤儿数据只读审计/备份/事务清理工具；经确认后治理当前 6 条历史孤儿 | 新增 `scripts/cleanup_orphan_rows.py`、新增 `tests/unit/test_cleanup_orphan_rows.py` |

### 1.2 信息架构与路由

- 不新增/删除页面与导航项，不改变 URL 路由及旧链接 302 兼容（`/sessions/{sid}`、`/?uploaded=`、`/?run_id=` 保持）。
- `/` 场次列表行展示结构不变；`batch_count` 数值除 Q-43-1 确认的口径外与现状一致。
- `/analysis` 页面结构、筛选项、主来源标签文案与顺序不变；仅优化查询性能。
- 合规关闭态 `/data` 与 `/sessions/{sid}/collector` 片段只读展示规则按 Q-43-3；未知场次 200 降级保留。
- 新增脚本为本地命令行工具，**不新增 Web 页面、API 路由或后台任务**。

### 1.3 API / CLI 变更

- 生产 API：无新增端点、无新增字段、无响应结构破坏。`PATCH /api/v1/sessions/{sid}` 对 `room_id=""` 按 D-43-4 执行：视为清空，校验后写入 `NULL`，响应 `room_id=null`；空白串仍 400 `COLLECTOR_ROOM_URL_INVALID`。
- `scripts/cleanup_test_sessions.py`：CLI 参数不变；新增路径越界校验，越界属参数错误（退出码 1）。
- `scripts/eval_golden.py`：保持现有 CLI `--scenario`/`--output`（如有）与 JSON 文件输出能力；新增终态轮询超时参数（建议 `--wait-timeout`，默认 10 秒）；`ok_complete` 改为基于终态判定；退出码建议：全部场景满足预期 → 0，任一场景超时/不符合预期 → 1（实现时需在测试中固定）。
- 新增 `scripts/cleanup_orphan_rows.py`：默认只读盘点；`--execute` 才执行删除；`--project-root` 可指定项目根（测试用临时目录隔离）；CLI 细节在实现阶段按既有 cleanup 脚本风格统一并写入 `docs/指引手册.md`。

---

## 2. 业务流程、功能规则、输入输出与异常

### 2.1 R-43-01 `/` 批次计数批量聚合

**现状流程**：`/` → 读取场次列表（`session_repo.list(limit=500)`）→ 统计所有场次来源计数 → 过滤 → 取前 50 → 对每个展示场次调用 `batch_repo.list_by_session(s.id, limit=200)` 计算 `batch_count` → 渲染。  
**目标流程**：`/` → 读取场次列表 → 来源统计（与 R-43-03 一起优化）→ 过滤 → 前 50 → **一次** `GROUP BY session_id` 批量查询这些场次的批次数 → 映射到行 → 渲染。

**规则**：
1. 新增仓储批量方法（命名实现阶段定，例如 `SqlImportBatchRepository.count_by_sessions(session_ids, cap=200)`）：输入场次 ID 集合，返回 `dict[session_id, int]`；空集合直接返回 `{}` 且不执行 SQL；无批次的场次按 0 处理。
2. 聚合 SQL 语义：按 `session_id` 分组计数；为避免 `IN (...)` 参数上限，需按现有列表上限（≤500）保证安全，并在实现说明中写明约束。
3. **批次计数口径（D-43-1 已确认）**：保持现状口径 `min(总数, 200)`（即“最近 200 个批次的数量上限”），零行为变化；测试写死 `min(total, 200)` 断言（含 >200 边界）。
4. `/` 输出的场次排序、筛选、前 50 截断、`had_any_sessions`、场次字段完全不变；`batch_count` 仅数据来源改变。
5. 不改变 `/data`、`/analysis` 等页面已有查询（非本轮 N+1 目标）；不得引入缓存导致数据不一致。

**输出**：与现状一致的页面 HTML；`batch_count` 数值符合选定口径。  
**性能可观测性**：`/` 的 SQL 次数不随展示场次数增长（见 §6 目标）。

### 2.2 R-43-02 `/analysis` 主来源统计性能

**现状**：`/analysis` 调用 `_source_counts(all_sessions)` → `comment_repo.source_type_counts([all sids])`，对全部评论做 `GROUP BY session_id, source_type` 聚合；当前 SQL 次数 33，实测耗时高于目标（见 §0.1 B-43-02）。

**规则（结果约束）**：
1. 主来源映射规则、优先级与文案完全沿用 DEV-41（`PRIMARY_SOURCE_ORDER` / `primary_source_from_counts` / `SOURCE_TYPE_LABELS`）；无评论/无来源场次标签与现状一致；`data_type` 筛选结果集与顺序不变。
2. 允许的实现路径（按优先级）：
   - **方案 A（零 schema，优先）**：减少无效范围（先按平台/时间条件缩小候选场次再统计，或复用同一批聚合结果，避免重复查询/重复取数）；实现后必须在固定数据集上实测，若达标则不改 schema。
   - **方案 B（D-43-2：仅在方案 A 未达目标时提交，须再次确认后实施）**：新增只读覆盖索引（例如 `comments(session_id, source_type)`）以减少聚合扫描；需 Alembic 迁移（可 downgrade 删除索引）与迁移/升级/降级测试；不得改变表字段与数据。
   - **方案 C（不推荐）**：新增冗余列/物化表/进程缓存；若考虑须另行规格评审，避免一致性风险。
3. 不得以改变页面内容、删减选项、延后加载牺牲可见功能来“达标”；不得引入未声明的外部缓存。
4. 决策门禁（D-43-2）：先按方案 A 实测；若固定数据集 A 上 `/analysis` 中位未达 ≤31.7ms，先向产品负责人提交索引方案与实测证据，获批后才新增仅索引迁移并同口径复测；未获批准不得写迁移。

### 2.3 R-43-03 `/` 筛选查询收口

**现状**：`/` 先取最多 500 个场次，对全部做 `source_type_counts`，再在 Python 里按 `platform`、`created_from`/`created_to`、`data_type` 过滤，最后取前 50。筛选参数解析/校验在 `parse_filter_params`。

**规则**：
1. **语义保持**：以下行为必须与 DEV-41 一致：
   - 筛选顺序与输出排序（按 `updated_at DESC` 的现有顺序）；先筛选后取前 50（不可先截断导致漏项）；最多 500 场次的既有边界保持（若实现阶段要调整须在方案评审说明，不得默改）。
   - `platform` 仅接受已知平台；未知平台忽略并提示（沿用 `parse_filter_params` 规则）。
   - 日期按本地时区日边界解析；非法日期忽略并提示；起止关系沿用现状。
   - `data_type` 用主来源分类判断（含 companies 类合并、无来源不命中）；非法值忽略。
   - 空筛选提示、无匹配提示、`had_any_sessions` 判定不变。
2. **优化方向（不限定实现）**：将平台/日期可下推的条件尽量在 SQL 层缩小候选场次集合；仅对候选集合统计主来源；`data_type` 仍需要在候选集合上完成分类后再取前 50；批次计数只对最终展示的 ≤50 行做一次批量聚合（R-43-01）。
3. 若同时存在日期/平台与 `data_type` 筛选，不得改变“先筛选再取前 50”的结果；提供原逻辑对照测试（同一输入的新旧实现结果一致）。
4. 所有筛选组合都要纳入性能复测（先测旧版基线，再测新版；无基线先安排测量，不编造数值，见 §6）。

### 2.4 R-43-04 清理脚本路径边界

**规则**：
1. `scripts/cleanup_test_sessions.py` 中所有对外文件路径参数（`--manifest`、`--output`、`--write-manifest`）解析后必须位于 `project_root.resolve()` 之内：
   - 相对路径：以项目根拼接后解析；必须仍在项目根内。
   - 绝对路径：仅当位于项目根内允许；项目根外拒绝。
   - 先 `Path.resolve()`（解析 `..` 与符号链接）再做包含判断，防止链接逃逸；路径不存在也使用 `strict=False` 解析后判断。
2. 越界统一视为参数错误：向 stderr 输出明确信息（例如“路径必须位于项目根目录内：<值>”），**退出码 1**，不读取 manifest、不读/写输出、不备份、不删除。
3. 允许项目根内任意子目录（含 `backup/`、临时测试目录在传入的 `--project-root` 内）；默认路径 `backup/cleanup-test-data/...` 不变。
4. 不改变其他行为：白名单校验、禁止 `all`/通配符/未知/重复、dry-run、`--execute` 强制备份、退出码 0/1/2/3、报告内容与脱敏规则。

### 2.5 R-43-05 合规关闭态采集卡展示（D-43-3 已确认：方案 A）

**现状**：合规关闭时 `_collector_panel.html` 仍展示 `target_room_url`（当前场次已保存地址，否则全局 `LIVEINSIGHT_COLLECTOR_ROOM_URL`）与来源“全局配置”，并带“合规开关未开启”说明。

**已确认方案 A（收敛展示）**：
1. 合规关闭且无活跃采集实例时：仅展示当前场次平台徽标、采集器模式徽标（沿用 A-42-07）、当前场次已保存地址（如有，按现有有效/不合规状态展示）与“合规开关未开启，不启动采集”说明；**不展示全局配置值及“全局配置”来源**。
2. 合规关闭且当前场次无已保存地址：显示“当前场次未设置直播间地址”，不出现全局 URL 输入/值。
3. 合规开启时行为与 DEV-42 完全一致（已保存 > 全局兜底展示、保存/开始按钮、`custom` 平台引导上传、未知场次 200 降级）。
4. 若已有活跃采集实例（例如运行中切换配置）：保持原活跃态展示与停止入口，不因展示收敛隐藏运行信息（不改变既有行为；是否在关闭态允许停止属既有接口范围，不在本轮扩大）。
5. `/data` 首屏与 `/sessions/{sid}/collector` 片段保持共用 `_collector_panel_context`，两端同时生效；模板全部自动转义，无 `|safe`。

（备选方案 B 保持现状未采纳；D-43-3 已确认采用方案 A。）

### 2.6 R-43-06 `PATCH room_id=""` 空值语义（D-43-4 已确认：方案 A）

**现状**：
- 创建场次：`room_id.strip() if room_id else None`，空串/空白转 `None`（空白经 `validate_create_input` 校验）。
- PATCH：空串 `""` 跳过地址形态校验并写库（`""`）；纯空白 `"   "` 返回 400 `COLLECTOR_ROOM_URL_INVALID`；`null`/缺省不变更；普通标签原样；地址形态按平台规则规范化；`platform` 不落库。

**候选策略（选一）**：

| 选项 | 规则 | 优点 | 风险/影响 |
|---|---|---|---|
| A（推荐） | `PATCH {"room_id": ""}` 视为清空：校验后写入 `NULL`，响应 `room_id=null`；空串仍 200 成功 | 与创建空值语义一致；库内单一“未设置”表示；不破坏“清空”直觉 | 响应由 `""` 变 `null`（需确认无依赖 `""` 的调用方/前端；现有页面按 truthy 判断不受影响） |
| B | `PATCH {"room_id": ""}` 返回 400 `COLLECTOR_ROOM_URL_INVALID`，不修改库 | 最严格，与空白串拒绝一致 | 旧调用方用空串清空会由 200 变 400；无清空接口（需另开） |
| C | 保持现状写入 `""` | 零改动 | 继续存在 `NULL`/`""` 两种状态，未真正“统一” |
| D | 空串视为缺省/无操作（保持原值不变） | 最保守 | 调用方以为清空实际未变，语义不透明 |

**公共规则（所有选项不变）**：`platform` 不落库（本轮不新增平台切换）；`custom` 平台非空标识原样保存；非空纯空白 400；地址形态非法 400；`room_id=null` 与缺省字段不修改；其他 PATCH 字段不受影响；响应结构不变。  
**后端落库规则（D-43-4 选 A）**：路由/应用层将 `""` 规范化为 `None` 后传给仓储（或仓储约定空串→NULL），仓储允许 `None` 写回。**实现注意**：现有 `SessionAppService.update` 的过滤条件 `v is not None` 会丢弃 `None`，需为 `room_id` 显式放行“显式清空为 NULL”，同时保留 `null`/缺省字段“不修改”的既有语义；需补测试验证数据库 `sessions.room_id IS NULL`、响应 `room_id=null`、对比分组/采集卡/后续 start 均按未设置处理。

### 2.7 R-43-07 评估基建修复（`eval_golden.py`）

**目标**：让脚本与当前异步 API、69 条 demo、真实 `app.py` 装配一致，成为可重复、可断言、可供 CI/人工执行的离线评估门禁；**仅评估脚本与夹具，不改产品 API/Prompt/模型/算法**。

**功能规则**：
1. **异步终态轮询**：`POST /api/v1/analyses/theme` 返回 202 `run_id` 后，轮询 `GET /api/v1/analyses/{run_id}` 直到状态进入终态（`succeeded`/`failed`）或超时（默认 10s，可配置）；超时记录为 `timeout` 失败（不崩溃、不误报成功）。
2. **终态输出**：每个场景记录 `submit_http_status`、`terminal_status`、`error_kind`、`error_stage`、`duration_ms`、`chunk_count`、`analyzed_count`、`total_in_range`、结论/证据/引用状态计数（从临时库读取，脱敏不输出评论原文）；场景期望与实际逐项比较并写入报告。
3. **夹具与分块对齐（D-43-5 已确认：方案 A）**：不修改 69 条 demo 数据与产品默认分块配置；在 `eval_golden.py` 的隔离 `Settings()` 中使用评估专用小分块参数（`chunk_target=14`，69 条稳定分为 5 块：`chunk_count=ceil(69/14)=5`，`chunk_size=ceil(69/5)=14`，范围 1–14 / 15–28 / 29–42 / 43–56 / 57–69）；同时校正 4 个 fixture 的 `evidence_keys`，使其全部落在当前 69 个 selection_key 与对应块范围内；评估报告导出的数据目录必须指向临时目录，禁止写入真实工作区 `data/`：
   - `ok`：5 块全部成功 + merge 成功 → `succeeded`，结论 evidence 全部 `valid`，引用全部 `valid`（0 invalid），报告导出成功；
   - `chunk3_fail`：块 1、2 成功，块 3 返回失败/缺响应 → 终态 `failed`，期望 `error_kind=MAP_CHUNK_FAILED`（若当前实现会因前两块已落库需明确最终结论/批次计数一致性，按实际实现记录且不得残留脏结论对应“成功运行”），且能验证部分失败后的错误处理/可重试性（按现有重试/失败语义断言，不新增恢复机制）；
   - `schema_error`：块 1 返回结构错误（`theme_id` 为 int）→ `failed`、`MAP_CHUNK_FAILED`、0 条结论；
   - `empty`：模型无响应 → `failed`、`MAP_CHUNK_FAILED`、0 条结论。
   - 若实现发现当前管线在 `chunk3_fail` 下有未预期的部分落库行为，先记录为问题并按现有规格判断，不为了让脚本通过而修改产品语义（若需产品修复，另行确认）。
4. **提示词装配与指纹**：`_build_client` 构造 `AnalysisPipeline` / `QAAppService` 时按 `app.py` 同样传入 `PromptLoader(project_root)`（以及真实使用的 prompt registry），不得使用 fallback 模板；每个场景终态后断言 `runs`（或 QA 等价记录）中 `prompt_id`、`prompt_version`、`prompt_sha256`、`prompt_assembled_sha256`、`merge_prompt_id/version/sha256/merge_prompt_assembled_sha256` 非空，并与当前 active 注册表文件哈希一致。若真实 `app.py` 路径存在字段为空，需单独报告并确认是否属于本轮修复范围。
5. **CLI/退出码**：保留 JSON 输出到 `--output`（默认路径保持兼容或明确文档说明）；新增可选 `--wait-timeout`；全部场景满足期望退出 0，任一超时/不符期望退出 1；stderr 摘要不输出密钥或评论原文。
6. **预算口径对账（B-43-08）**：
   - 先审计 `backup/dev-39-20261219/results/` 原始 usage 字段与调用记录，列出“生成 / 支持度判分 / 准确性判分 / 其余调用”的 tokens 明细及合计，解释 `summary.json` 的 `actual_usage_total_tokens=8,925,886` 与 `budget.note` 文本 `9,031,915` 的差异来源（是计算范围、重复计入还是文案笔误等，以可核对证据为准，不编造）。
   - 定义后续唯一口径并在汇总模板/文档写死（例如：`actual_usage_total_tokens` = 本轮所有真实计费调用的 `usage.total_tokens` 之和，含所有重试/校准/判分；`note` 只能引用该字段，不手写不同数字）。
   - **不修改历史原始产物** `backup/dev-39-20261219/results/*.json`；在 `docs/09-evaluation-report.md` 对应段落补“口径差异说明/对账结论”，若无法从留存产物还原则明确标注“不可核对”，不装作已对齐。
   - 若可定位汇总脚本/文档模板中的硬编码数字，修正脚本/模板使未来汇总自动一致，并新增防回归断言（如汇总 JSON 中 note/报告数字与字段一致）。

### 2.8 R-43-08 历史孤儿数据治理

**本轮范围（默认只治理当前已盘点的两类外键孤儿）**：
- `run_chunks.run_id` 不存在于 `runs`：当前 2 行；
- `snapshot_comments.snapshot_id` 不存在于 `snapshots`：当前 4 行；
- 其他外键/逻辑孤儿类型：只读报告；若发现则拒绝自动删除并提示人工评估（可扩展白名单需另开需求/规格确认）。

**工具规则（建议新增 `scripts/cleanup_orphan_rows.py`，本地命令行，不新增页面/API）**：
1. **默认只读审计**：连接数据库（默认 `data/liveinsight.db`，支持 `--project-root` 指定根目录；不接受项目根外 DB 路径或按 Q 确认）输出：`PRAGMA foreign_key_check` 全量结果、上述两类孤儿明细（表名、主键/rowid、关联缺失父 ID、摘要字段，不打印长评论文本）、其他表行数快照、DB SHA-256；不写库、不写备份（除可选 `--output` 报告且路径限制在项目根内）。
2. **`--execute` 执行规则**：
   - 仅在已完成审计且孤儿集合非空时执行；若孤儿数为 0，直接报告“无需处理”并退出 0（不备份不删除，幂等）。
   - 强制先备份：把数据库完整备份到 `backup/cleanup-orphans/<YYYYMMDD-HHMMSS>/liveinsight.db`（并校验可打开、记录 SHA-256），同时把将被删除的孤儿行原始数据导出到同目录 `orphans_dump.json`（含全部字段，便于人工追溯/必要时恢复）；备份失败/校验失败则中止、退出 3、零删除。
   - 在同一数据库事务内按白名单条件删除：`DELETE FROM run_chunks WHERE NOT EXISTS (SELECT 1 FROM runs r WHERE r.run_id = run_chunks.run_id)` 与 `DELETE FROM snapshot_comments WHERE NOT EXISTS (SELECT 1 FROM snapshots s WHERE s.snapshot_id = snapshot_comments.snapshot_id)`；删除行数必须等于审计确认的行数，否则回滚并报错（防并发/误删）。
   - 删除后同事务复核：两类外键检查为 0；`PRAGMA integrity_check` 为 `ok`；非目标表及目标表非孤儿行行数前后一致（按审计快照对比）；失败则回滚并退出 2。
   - 输出报告 `cleanup_report.json` / `.md`：时间、DB 路径与前后 SHA-256、删除表/行数/主键列表、备份路径与 SHA-256、前后外键检查、其他表计数对比、退出码；**不包含密钥/不必要评论原文**（原文只在本地 `orphans_dump.json` 保留）。
3. **退出码**：0 成功/无需处理；1 参数/路径/环境错误（含越界路径）；2 删除或复核失败（事务已回滚）；3 备份失败（零删除）。
4. **真实开发库执行**：实现+测试完成后先运行只读审计生成清单，**经产品负责人确认后再对 `data/liveinsight.db` 执行 `--execute`**（参照 DEV-42 T7 的确认流程）；执行后报告与备份留档，并更新 `docs/progress.md`。
5. **撤销/恢复**：如需回滚，先停服再用备份 DB 文件替换（或使用 `orphans_dump.json` 人工恢复）；脚本不提供自动回滚命令。

### 2.9 输入/输出汇总

| 功能 | 输入 | 输出 | 失败/边界 |
|---|---|---|---|
| `/` 列表（R-43-01/03） | 可选 `platform`、`created_from`、`created_to`、`data_type`、`session_id` | HTML（场次行、`batch_count`、计数、提示） | 500 场次上限不变；空集合不查批次；未知/非法筛选按旧规则忽略并提示 |
| `/analysis`（R-43-02） | 可选 `session_id`、`platform` 等现有参数 | 分析页 HTML（主来源标签/筛选、内容） | 无场次/无评论/当前场次不在前 500 时行为不变 |
| 清理脚本（R-43-04） | CLI 参数、白名单 manifest | 报告/退出码 | 越界路径退出 1 且零副作用 |
| 合规关闭采集卡（R-43-05） | 合规开关、当前场次、全局配置 | 只读 HTML 片段/首屏 | 未知场次 200 降级；无已保存地址显示未设置；关闭态不展示全局地址与“全局配置”来源（D-43-3） |
| PATCH `room_id`（R-43-06） | JSON body（`room_id`） | JSON 场次响应/错误 | 空串清空为 `NULL`、响应 `null`（D-43-4）；空白/非法地址仍 400；`platform` 仍不落库 |
| `eval_golden.py`（R-43-07） | 4 个 fixture、隔离临时 DB、超时参数 | JSON 报告、退出码、stderr 摘要 | 超时/失败/断言不符退出 1；不访问真实模型 |
| 孤儿工具（R-43-08） | DB 路径/项目根、`--execute` | 只读审计或报告+备份+dump、退出码 | 0 孤儿幂等退出 0；备份失败退出 3 零删除；删除/复核失败回滚退出 2 |

---

## 3. 异常与边界场景

| 编号 | 场景 | 期望行为 |
|---|---|---|
| EX-43-01 | `/` 展示 0/1/5/29 个场次，部分有/无批次 | 页面正常；`batch_count` 正确（无批次=0）；SQL 次数不随场次数线性增加 |
| EX-43-02 | 单个场次批次数超过 200 | 按 D-43-1 保持 `min(总数,200)` 输出，与旧展示一致 |
| EX-43-03 | `/` 空 DB / 筛选无匹配 / 非法日期 / 未知平台 / 未知 `data_type` | 与 DEV-41 现有行为完全一致；不抛 500；提示文案不变 |
| EX-43-04 | `/` 带 `session_id` 参数且当前场次不在前 50/前 500 | 与现状一致：选中场次仍被解析并按现有规则补偿/提示；不因优化漏掉当前场次 |
| EX-43-05 | 场次/评论很多（性能数据集 A：29 场/15,302 评论） | 各页面行为正确且达到 §6 性能目标；不超时 |
| EX-43-06 | `/analysis` 无场次、场次无评论、主来源并列/无来源 | 标签/筛选与现状一致；无新增空指针/500 |
| EX-43-07 | 清理脚本传项目根外绝对路径、`..` 逃逸、符号链接指向根外 | 退出 1，stderr 说明，manifest/输出均未读写，DB 无变化 |
| EX-43-08 | 清理脚本传根内合法路径（相对/绝对/嵌套） | 与既有行为一致（测试用临时 `--project-root`） |
| EX-43-09 | 合规关闭且有/无全局地址、当前场次已保存有效/非法/custom 地址 | 按 D-43-3 不展示全局值及“全局配置”来源，只展示当前场次信息；无保存地址显示未设置；模板转义正确 |
| EX-43-10 | `PATCH room_id=""`、`"   "`、`null`、缺省、普通标签、合法/非法地址、`custom` | 空白 400、非法 400、标签原样、合法规范化、`custom` 不校验；空串按 D-43-4 清空为 NULL 并响应 `null` |
| EX-43-11 | `eval_golden.py` 场景运行超过超时时间 | 该场景记为 timeout/不符合预期，脚本退出 1；不崩溃、不谎报成功 |
| EX-43-12 | `eval_golden.py` `chunk3_fail` 部分失败 | 块 1、2 正常、块 3 失败；终态符合预期，报告记录块状态与错误码；不出现与“成功运行”混淆的脏结论（如有偏差先记录报告，不静默改标准） |
| EX-43-13 | `eval_golden.py` `ok` 场景 | 5 块全部成功、merge 成功、证据/引用全部 valid、报告导出；`prompt_version/prompt_sha256/prompt_assembled_sha256` 非空且等于 active 注册表哈希 |
| EX-43-14 | `eval_golden.py` `schema_error` / `empty` | 终态 `failed`、`MAP_CHUNK_FAILED`（或实际定义错误码）、0 条结论、无成功状态 |
| EX-43-15 | 预算对账 | 输出各类 usage 明细合计与两个数字的来源对照；无法还原的差异明确标注不可核对，不编造；历史原始产物不改 |
| EX-43-16 | 孤儿工具默认只读运行 | DB 文件哈希不变，不创建备份/不删除；输出当前 2+4=6 条明细（若已被人工处理则为 0） |
| EX-43-17 | 孤儿工具 `--execute` 但备份失败/校验失败 | 退出 3，零删除，不报告成功 |
| EX-43-18 | 孤儿工具删除过程中失败或复核不一致（如并发新增孤儿） | 事务回滚，退出 2；原数据不变 |
| EX-43-19 | 孤儿工具重复执行（幂等） | 第二次只读/执行均识别 0 孤儿，退出 0，无额外删除/备份 |
| EX-43-20 | 孤儿工具发现白名单之外的外键/逻辑孤儿 | 报告并拒绝自动删除，退出非 0 或明确提示人工评估（不越权清理） |
| EX-43-21 | 任何本轮改动后全量回归 | 既有 1785 用例 + 新增用例全部通过；未删除/弱化既有测试；AI 247 项评估/契约测试通过；无 schema/Prompt/模型变更（Q-43-2 批准的索引除外） |
| EX-43-22 | 任意脚本/页面输出含用户评论文本或配置值 | 报告/日志脱敏规则沿用 DEV-42；不输出密钥；抓取异常不泄露堆栈敏感路径（按现有全局异常规则） |

---

## 4. 兼容性与历史数据要求

1. **页面与 API**：既有 URL、页面结构、筛选参数、提示文案、JSON 响应字段保持兼容；R-43-06 的 `PATCH room_id=""` 响应按 D-43-4 由 `""`→`null`，属明确口径统一，需在变更记录/手册中标注并确认无外部依赖。
2. **历史数据**：不修改历史场次、评论、批次、快照、结论、引用、报告；`/analysis` 主来源标签对历史同一数据的结果完全一致；`/` 排序/筛选/批次计数展示（按选定口径）一致。
3. **清理脚本**：历史 manifest/路径均在项目根内时行为不变；新增越界拒绝属安全收紧，需在 `docs/指引手册.md` 说明。
4. **评估基础设施**：`scripts/eval_golden.py` 旧 CLI 参数与输出文件基本兼容；若 `ok_complete` 字段语义/默认输出结构变化，在文档与测试中明确说明；不修改黄金题集 `data/golden_questions.json` 与历史评估原始产物（`backup/dev-39-20261219/results/*` 只读）。
5. **数据库 schema**：默认**零迁移**；按 D-43-2 先测零 schema 方案，仅当未达目标并经产品负责人再次批准后才新增仅索引的 Alembic 迁移（例如 `0014_...`），必须支持既有库 `upgrade` 与 `downgrade`（降级只删索引，不改数据），并在测试中覆盖迁移升级/降级与查询计划/结果一致性。
6. **孤儿数据**：仅删除经确认的两类无父行；不触碰有效父行关联数据；备份保留在工作区 `backup/cleanup-orphans/<时间戳>/`（按用户规则不写 C 盘）；其他表与历史孤儿清单纳入报告；若产品选择不执行真实库清理，则只交付只读审计结果与工具。
7. **AI/提示词/模型**：零改动、零真实模型调用；若实现中发现必须修改产品 Prompt/模型/管线才能完成 #21，必须暂停返回规格确认，不在本轮擅改。
8. **回滚**：代码/模板改动可按本轮备份恢复；索引迁移可 `alembic downgrade`；孤儿清理可用备份数据库文件或 `orphans_dump.json` 人工恢复；不得自动回滚覆盖更高版本数据。

---

## 5. 已确认决策（D-43-1～D-43-8）与原始待确认问题记录

> **确认记录（2026-12-20）**：产品负责人回复“待确认的问题均按建议执行”，Q-43-1～Q-43-8 全部采纳推荐方案，形成以下决策；后续技术方案与 TDD 实现按此执行。下方原始选项表保留作历史记录。

| 决策 | 对应问题 | 已确认内容（按推荐方案执行） |
|---|---|---|
| D-43-1 | Q-43-1 | `/` 场次 `batch_count` 保持现状口径 `min(总批次数, 200)`，零行为变化；批量聚合实现必须写死该断言（含 >200 边界）。 |
| D-43-2 | Q-43-2 | `/analysis` 优先零 schema 优化；先实测，若不达 ≤31.7ms 目标，再提交只读覆盖索引迁移方案（仅索引、可 downgrade）由产品负责人确认后实施；不默改 schema。 |
| D-43-3 | Q-43-3 | 合规关闭态隐藏全局 `LIVEINSIGHT_COLLECTOR_ROOM_URL` 及“全局配置”来源，只展示当前场次平台/模式/已保存地址（无则未设置）；合规开启行为不变；`/data` 与 `/sessions/{sid}/collector` 片段同步生效；活跃采集实例展示不变。 |
| D-43-4 | Q-43-4 | `PATCH {"room_id": ""}` 视为清空，校验后写入 `NULL`，响应 `room_id=null`；空白 `"   "` 仍 400 `COLLECTOR_ROOM_URL_INVALID`；`null`/缺省不变；`platform` 仍不落库。 |
| D-43-5 | Q-43-5 | 不改 demo 数据与产品默认分块；`eval_golden.py` 使用隔离小分块 Settings（69 条稳定 5 块：`chunk_target=14` → 5 块、每块 14 条、范围 0–14/14–28/28–42/42–56/56–69），校正 `tests/fixtures/golden/*.json` 的 `evidence_keys` 落在 69 个 selection_key 与对应块内，恢复 `chunk3_fail` 前两块成功、第三块失败语义；评估导出数据目录隔离到临时目录。 |
| D-43-6 | Q-43-6 | 先审计 DEV-39 usage 明细，统一后续口径并文档说明；不改历史原始产物（`backup/dev-39-20261219/results/*.json` 只读）；无法还原部分明确标注“不可核对”。 |
| D-43-7 | Q-43-7 | 孤儿数据仅限白名单两类（`run_chunks` 缺 `runs` 2 行 + `snapshot_comments` 缺 `snapshots` 4 行）；先只读审计；`--execute` 强制备份/校验/导出 `orphans_dump.json` 后事务精确删除；白名单外外键违规只报告拒绝自动删；对真实开发库执行前再次 dry-run 并等待产品负责人确认。 |
| D-43-8 | Q-43-8 | 性能以固定数据集 A（`backup/cleanup-test-data/20261220-041635/liveinsight.db` 临时副本：29 场/15,302 评论/233 批次）对比 DEV-41 基线作为硬门禁，当前 5 场库副本冒烟；实现前按协议补测旧基线（筛选路径无历史基线先测后验）；目标 `/` SQL 中位 ≤5 且与展示场次数无关、延迟不劣化（±10% 噪声内）；`/analysis` 中位 ≤31.7ms 且不高于实现前基线、SQL ≤33；`/compare`、`/data`、采集片段不劣化。 |

**原始待确认问题记录（Q-43-1～Q-43-8，已于 2026-12-20 确认按推荐执行）**

| 编号 | 问题 | 选项 | 推荐/理由 |
|---|---|---|---|
| Q-43-1 | `/` 场次批次计数超过 200 时的展示口径 | A. 保持现状 `min(总数, 200)`（只显示最多 200 个批次计数）；B. 改为真实总批次数（可能 >200） | **推荐 A**：性能优化轮保持展示语义零变化；真实总数为行为变更，建议另开需求 |
| Q-43-2 | `/analysis` 性能达标是否允许新增只读覆盖索引（需 Alembic 迁移）？ | A. 零 schema 优先；先测无 schema 方案，若不达标再提交索引方案由你确认；B. 直接批准新增索引迁移（仅索引，不改字段）；C. 不接受任何 schema 变更，必要时放宽性能目标 | **推荐 A**（结果导向，先量测再决定；达到 ≤30% 目标优先，若需索引须你批准） |
| Q-43-3 | 合规关闭态是否隐藏全局采集地址？ | A. 隐藏全局 `LIVEINSIGHT_COLLECTOR_ROOM_URL`，只展示当前场次已保存地址/平台/模式；B. 保持现状展示全局配置 | **推荐 A**：符合 A-42-07 展示范围，收敛配置暴露；若你视全局 URL 为可公开配置可选 B |
| Q-43-4 | `PATCH {"room_id": ""}` 空串语义选哪种？ | A. 清空为 `NULL`（响应 `room_id=null`）；B. 拒绝 400 `COLLECTOR_ROOM_URL_INVALID`；C. 保持写 `""`（不统一）；D. 无操作/保留旧值 | **推荐 A**：与创建时空值转 `NULL` 一致，库内只有一种“未设置”；需确认无调用方依赖 `""`（现有页面按 truthy 判断不受影响） |
| Q-43-5 | `eval_golden.py` 5 块场景如何对齐当前 69 条 demo？ | A. 不改 demo，评估隔离 `Settings` 使用小分块（69 条稳定 5 块）+ 校正 fixture 证据键；B. 扩大/替换 demo/评估数据到支持 5 块的规模；C. 保持夹具现状仅修轮询并在结果中标明 chunk3_fail 退化为首块失败 | **推荐 A**：不改用户可见 demo 与产品默认分块，场景语义恢复真实；B 影响 demo 与更多测试，C 无法覆盖部分失败边界 |
| Q-43-6 | DEV-39 预算 8,925,886 vs 9,031,915 tokens 差异如何处理？ | A. 先审计 usage 明细定位差异；只修正汇总模板/文档新增说明，不改历史原始产物；B. 直接以某个数字覆盖历史字段/报告；C. 不处理仅记录差异 | **推荐 A**：可核对、可追溯；无法还原的部分如实标“不可核对”；不改历史原始 JSON，不编造 |
| Q-43-7 | 历史孤儿数据处理策略与执行授权？ | A. 仅限当前白名单两类（run_chunks 2 + snapshot_comments 4），先只读审计，备份后事务删除；真实开发库执行前再次 dry-run 并请你确认；B. 只交付只读审计工具，不执行删除；C. 保留数据、仅加数据库约束/不做治理 | **推荐 A**：清除外键违规、备份/审计可回滚；不碰有效数据；是否本轮实际删除可再单独确认。白名单外孤儿只报告拒绝自动删 |
| Q-43-8 | 性能基线与目标是否按本规格 §6 口径？ | A. 采用固定数据集 A（T7 备份副本 29 场/15,302 评论）作对比 DEV-41 基线的硬门禁 + 当前清理后库做冒烟；目标 `/` SQL≤5 且延迟不劣化、`/analysis` 中位 ≤31.7ms（原 24.4ms×1.3）且 SQL≤33、筛选路径先补基线再验不回归；B. 只在当前 5 场库测绝对耗时、重新定目标；C. 调整目标阈值（请给出数值） | **推荐 A**：与 DEV-41 已确认目标、历史基线可比；且实现前会先在数据集 A 复测当前版本作为真实旧基线，不直接沿用旧数据代替复测；筛选路径无历史基线，先测后验 |

> **术语说明（便于非技术阅读）**：N+1 查询＝列表有 N 行就额外查 N 次数据库；覆盖索引＝把查询需要的列放在索引里，数据库只读索引不读整行数据；幂等＝重复执行结果一致、不会多删数据；孤儿行＝父记录已不存在、自己还留在子表里的数据；dry-run＝只展示将做什么、不真正删除；Alembic 迁移＝数据库结构变更脚本；TDD 红灯＝先写会失败的测试来证明测试有效。

---

## 6. AI 效果、性能与成本评估要求

### 6.1 AI 效果

- 本轮**不改生产 AI 代码/Prompt/模型/算法/黄金题集**；#21 只修评估脚本/夹具与账目可追溯性，使用 FakeModelGateway（假模型网关，零真实调用），不使用 LLM-as-a-Judge（用大模型裁判）付费调用。
- **不得宣称 AI 效果提升**；AI 侧验收是“评估基建正确 + 运行指纹完整 + 既有 AI 契约/评估测试不回归”：
  - 18 个评估/判分/Prompt 契约测试文件至少保持 **247 passed**（含新增 eval_golden 测试）；
  - `eval_golden.py` 4 场景终态/错误码/证据引用/提示词指纹满足 §2.7 与 A-43-16～19；
  - 真实开发库执行孤儿清理/索引迁移均不触及 Prompt/模型配置；若发现任何产品 AI 管线需改动，立即暂停提交规格变更确认。

### 6.2 性能基线、目标与验证方式

**现有可查基线（历史记录，供对照；实现前仍须按下方协议复测，不得直接替代复测）**

| 页面/场景 | 历史数据点 | 来源 |
|---|---|---|
| `/`（29 场，15,302 评论） | DEV-41 原始基线 31.9 ms / 63 SQL；DEV-41 终值 36.4 ms / 31 SQL；DEV-42 T0 29.0 ms / 31 SQL | `backup/dev-41-perf/baseline.txt`、`final.txt`；`backup/dev-42-perf/baseline.txt` |
| `/`（清理后 5 场，14,997 评论） | 19.3 ms / 7 SQL（`/` 无筛选，含逐场批次查询） | `backup/dev-42-perf/final_t7.txt` |
| `/analysis`（29 场，15,302 评论） | DEV-41 原始基线 24.4 ms / 30 SQL；DEV-41 终值 33.7 ms / 33 SQL（**+38.1%**，超过目标 ≤30%）；DEV-42 T0 35.7 ms / 33 SQL | `backup/dev-41-perf/baseline.txt`、`final.txt`；`backup/dev-42-perf/baseline.txt` |
| `/analysis`（清理后 5 场，14,997 评论） | 28.3 ms / 33 SQL | `backup/dev-42-perf/final_t7.txt` |
| `/compare?room_id=room_real_live`（29 场） | DEV-41 终值 11.6 ms / 3 SQL；DEV-42 T0 12.3 ms / 3 SQL | `backup/dev-41-perf/final.txt`、`backup/dev-42-perf/baseline.txt` |
| 筛选路径（平台/日期/`data_type` 过滤） | **无历史基线数据，须先测量** | 本轮实现前补测并入档 |

**固定评估数据集与测量协议（D-43-8 已确认）**：
1. **数据集 A（对比历史基线的主门禁）**：取 `backup/cleanup-test-data/20261220-041635/liveinsight.db`（DEV-42 T7 删前备份：29 场、15,302 评论、233 批次）的**临时副本**，绝不写原备份/真实库；以独立 `project_root` 启动应用或使用只读连接副本。
2. **数据集 B（当前真实形态冒烟）**：当前 `data/liveinsight.db`（5 场、14,997 评论、211 批次）的临时副本。
3. **测量方法**：同一台机器、无其他重型进程干扰、同一 Python/环境；HTTP 页面用 `TestClient`/本地 uvicorn 均可但同一轮前后必须一致；每页 1 次预热 + 5 次测量取中位数（同时记录全部样本）；通过 SQLAlchemy 事件统计每次请求 SQL 条数；对过滤组合逐项测量并记录 query string；记录日期、Python/依赖版本、DB SHA-256（数据集）、脚本版本。
4. **旧基线补测顺序**：先在实现前用当前候选代码在数据集 A 与 B 上按上述协议测量 `/`、`/analysis`、`/` 各筛选组合、`/compare?room_id=room_real_live`、`/data?session_id=...`，结果落 `backup/dev-43-perf/baseline.txt`；若旧版本基线缺失或条件不一致，明确标注并重新测量，不拿历史数字顶替。
5. **实现后复测**：同协议同数据集测量新版本，落 `backup/dev-43-perf/final.txt`；展示前后对比表与是否达标。

**目标（D-43-8 已确认）**：

| 指标 | 旧版本基线（实现前补测为准） | 本轮目标 | 验证方式 |
|---|---|---|---|
| `/` 批次计数 SQL | 29 场：31 SQL（随场次数 N 线性 +1/场） | **SQL 次数与展示场次数无关**：数据集 A 中位 **≤5 条**（预期 3 条：场次列表+来源统计+批次聚合；带 `session_id` 解析 +1），5 场与 29 场 SQL 差不超过固定查询数 | SQLAlchemy 计数 5 次中位数；断言 SQL 条数与 N 无关 |
| `/` 延迟 | 数据集 A 实现前中位（参考 29.0 ms） | 中位不劣化（≤实现前基线；允许 ±10% 测量噪声；SQL 条数为硬门禁） | 5 次中位、同机同日同协议 |
| `/` 筛选路径 | 实现前补测各组合（平台/日期/`data_type`/组合） | 所有筛选结果与旧实现逐项一致；各筛选组合延迟不劣化（≤基线 −? 至少 ≤基线 +10% 噪声内），SQL 次数 ≤ 实现前且不随场次线性增长 | 对照语义测试 + 每组合 5 次中位与 SQL 计数 |
| `/analysis` 主来源统计 | 数据集 A 实现前中位（参考 DEV-42 T0 35.7 ms；DEV-41 原基线 24.4 ms） | 中位 **≤31.7 ms**（=24.4 ms × 1.30，恢复 DEV-41 已确认的 ≤30% 目标），且不高于实现前基线；SQL 次数 ≤33（不增加） | 5 次中位；若零 schema 不达标，按 D-43-2 提交索引方案获批后复测 |
| `/analysis` 功能一致性 | — | 主来源标签、顺序、`data_type` 筛选结果与旧版完全一致 | 固定数据逐场对比测试 |
| 回归（其他页面） | `/compare`、`/data`、采集片段现有基线 | 不劣化（SQL 条数不增加，延迟在噪声内） | 同协议抽测并记录 |

### 6.3 成本

- 零真实模型调用、零付费成本；无新增外部服务或依赖。
- 本地磁盘成本：性能测试临时 DB 副本（约数十 MB，放临时目录或 `backup/`，结束清理）；孤儿清理备份保留在 `backup/cleanup-orphans/<ts>/`（约当前 DB 体积，必需保留用于回滚）；不得向 C 盘写备份。
- 评估基建修复不新增云端调用；预算对账仅基于已有产物，不重新发起 DEV-39 调用。

---

## 7. TDD 测试设计与验收标准

### 7.1 测试原则

- 严格先写失败测试再实现（TDD），单元/集成/工具脚本测试覆盖正常、边界、异常/失败恢复；新增测试不得删除或弱化既有断言。
- 每个任务保留红灯（失败）与绿灯（通过）真实输出到 `backup/dev-43-tdd/` 或 `backup/dev-43-pre/`；检查未完成不得宣称完成。
- 性能测试须先在固定数据集上补测旧基线，再对比新实现，数据真实留档。

### 7.2 测试文件规划（实现阶段可按现有组织微调，但须覆盖以下场景）

| 范围 | 测试文件（新建/扩展） | 关键用例 |
|---|---|---|
| R-43-01/03 `/` 批量计数与筛选 | `tests/unit/test_import_batch_counts.py`（新，或并入仓储单测）；`tests/integration/test_web_session_filters.py`（扩展）；`tests/integration/test_web_p44_home_perf.py`（新，路径名实现阶段定） | 0/1/多场次、0/多批次、>200 边界（按 Q-43-1）、空 ID 集合不查 SQL、SQL 条数不随 N 增长、筛选语义矩阵（平台/日期/`data_type`/非法/未知/`session_id` 补偿/前 50/排序）、DB 错误传播 |
| R-43-02 `/analysis` 性能与语义 | `tests/integration/test_web_evidence_and_scope.py`（扩展或新增性能/语义测试）、`tests/integration/test_migration_0014_*.py`（仅当 Q-43-2 选 B） | 主来源标签/顺序/空来源/并列/筛选结果与旧逻辑一致；SQL 计数 ≤33；固定数据集性能测量脚本/记录（不在普通单测里做脆弱时间断言可设宽松上限，性能门禁以固定数据集实测为准）；索引迁移 upgrade/downgrade（若批准） |
| R-43-04 清理路径 | `tests/unit/test_cleanup_test_sessions_script.py`（扩展） | 根内相对/绝对/嵌套通过；根外绝对、`..` 逃逸、指向根外的符号链接拒绝退出 1 且不读写不删；`--manifest/--output/--write-manifest` 全覆盖；默认路径仍通过 |
| R-43-05 合规关闭展示 | `tests/integration/test_web_p2_collection_room.py`（扩展） | 关闭态不出现全局 URL/“全局配置”文案（Q-43-3 选 A）；当前场次已保存有效/非法/custom 仍只读展示；无保存地址提示未设置；开启态与旧测试全部通过；首屏/片段一致；无 `\|safe` |
| R-43-06 PATCH 空串 | `tests/integration/test_web_p2_collection_room.py`、`tests/integration/test_sessions_api.py`（扩展） | `""` 按 Q-43-4：选 A 则库内 NULL/响应 null，且后续采集卡/start 视为未设置；空白仍 400；`null`/缺省无变化；标签原样；合法地址规范化；`custom` 不校验；`platform` 仍不落库 |
| R-43-07 eval_golden | 新 `tests/unit/test_eval_golden_script.py`；必要时扩展 `tests/unit/test_eval_infra.py` | 4 场景终态期望（ok 成功/0 invalid citation/报告；chunk3_fail 第 3 块失败、前两块成功记录；schema_error/empty 失败 0 结论）；轮询超时退出 1；`prompt_version/prompt_sha256/prompt_assembled_sha256` 非空且等于注册表；输出字段完整且不泄密；预算对账断言（字段/说明一致、历史产物未改）；旧 CLI 兼容 |
| R-43-08 孤儿治理 | 新 `tests/unit/test_cleanup_orphan_rows.py` | 只读模式不写库；构造 2+4 行孤儿 dry-run 输出准确；执行前强制备份/失败退出 3 零删除；事务删除只删孤儿、行数精确、其他表不变、外键检查归零；复核失败回滚退出 2；重复执行幂等退出 0；白名单外外键违规报告并拒绝；越界 DB/报告路径退出 1；dump 内容完整；报告脱敏 |
| 回归与 AI 契约 | 原有相关测试 + `tests/unit/test_eval_*.py`、`tests/contract/test_prompt_*.py` 等 | 全量不回归（至少 1785 + 新增）；AI 契约/评估测试至少 247 passed |

### 7.3 可执行验收标准（A-43-01 起）

| 编号 | 对应 | 验收标准（Given / When / Then，须有真实测试或测量证据） |
|---|---|---|
| A-43-01 | R-43-01 | Given 多个场次（有/无批次混合），When 打开 `/`，Then 每行 `batch_count` 与旧实现逐场一致（0 批次=0）。 |
| A-43-02 | R-43-01 | Given 批次数超过 200 的场次，Then 按 D-43-1 输出 `min(total,200)`，与旧实现逐场一致。 |
| A-43-03 | R-43-01 | Given 5 场与 29 场两个数据集，When 请求 `/`，Then SQL 次数不随展示场次数线性增长，数据集 A 中位 ≤5 条；空场次集合不执行无批次查询（或断言固定查询数）。 |
| A-43-04 | R-43-01/03 | Given 空库、仅有场次无评论、筛选无匹配，Then 页面提示/状态正常、无 500。 |
| A-43-05 | R-43-03 | Given 逐项筛选矩阵（平台、created_from/to、`data_type`、组合、非法/未知参数、`session_id` 补偿、前 50 截断、排序），Then 新旧实现返回的场次 ID 列表、计数与提示完全一致（契约/对照测试）。 |
| A-43-06 | R-43-03 | Given 带筛选的 `/` 请求（实现前补测基线），When 新版运行，Then 各组合 SQL 次数 ≤ 旧基线且不随场次线性增长，延迟中位不劣于基线（允许 ±10% 测量噪声，记录原始样本）；旧基线脚本与结果落 `backup/dev-43-perf/baseline.txt`。 |
| A-43-07 | R-43-02 | Given 固定数据集 A，When 请求 `/analysis`，Then 主来源标签/顺序与 `data_type` 筛选结果同旧逻辑完全一致（逐场对比）。 |
| A-43-08 | R-43-02 | Given 固定数据集 A，When 实现前/后各测 5 次中位，Then `/analysis` 中位 ≤31.7 ms（原基线 24.4 ms×1.30）且不高于实现前实测基线；SQL 次数 ≤33 且未增加；测量脚本/结果落 `backup/dev-43-perf/`。若无 schema 方案未达标，则按 Q-43-2 经批准后提供索引方案/迁移并同口径复测达标。 |
| A-43-09 | R-43-02 | Given 若 D-43-2 门禁经批准新增索引迁移，When upgrade/downgrade，Then 迁移可重复执行无错、表数据不变、索引存在/删除符合预期、相关页面行为一致；未批准/零 schema 达标场景下无新增迁移文件。 |
| A-43-10 | R-43-04 | Given `--manifest`/`--output`/`--write-manifest` 为项目根内路径（相对/绝对/嵌套），Then 行为与既有测试一致。 |
| A-43-11 | R-43-04 | Given 路径为项目根外绝对路径、`..` 逃逸、或根外符号链接，Then 退出码 1、stderr 有明确原因、不读 manifest、不写输出、不备份、不删除（临时目录/DB 零变化）。 |
| A-43-12 | R-43-05 | Given 合规开关关闭且配置了全局 `LIVEINSIGHT_COLLECTOR_ROOM_URL`，When 打开 `/data` 与 `/sessions/{sid}/collector`（D-43-3 方案 A），Then 页面不包含全局地址值及“全局配置”来源文案；仅显示当前场次平台/模式/已保存地址（或无地址未设置）；未知场次 200 降级保留。 |
| A-43-13 | R-43-05 | Given 合规开启或当前场次 `custom`/已保存有效/非法地址，Then 展示与 DEV-42 既有行为一致；模板输出全部转义、无 `\|safe`。 |
| A-43-14 | R-43-06 | Given `PATCH {"room_id": ""}`，Then 按 D-43-4：HTTP 200 且响应 `room_id=null`、数据库 `room_id IS NULL`；后续 `/data` 采集卡显示未设置、start 视为无场次地址；现有对比分组行为按未设置一致。 |
| A-43-15 | R-43-06 | Given `room_id` 为 `"   "`、`null`、缺省、普通标签、合法地址、非法地址、`custom` 平台标识，Then 行为全部保持：空白/非法 400，标签原样，合法规范化，`custom` 不校验，`null`/缺省不变；`platform` 仍不落库；既有场次 API 测试通过。 |
| A-43-16 | R-43-07 | Given 运行 `scripts/eval_golden.py --output <项目根内路径>`，Then 4 场景均轮询到终态：`ok` `succeeded`（5 块成功、merge 成功、结论 evidence 全 valid、引用 0 invalid、报告导出）；`chunk3_fail` 前两块成功、第 3 块失败并按预期终态失败/记录；`schema_error` 与 `empty` 失败、0 条结论；报告字段完整。 |
| A-43-17 | R-43-07 | Given `ok`/其余场景终态记录，Then `runs`（及 QA 记录如适用）的 `prompt_id`、`prompt_version`、`prompt_sha256`、`prompt_assembled_sha256`（及 merge 对应字段）非空且与当前 active 注册表/实际拼装指纹一致；隔离装配使用 `PromptLoader`，无 fallback 模板。 |
| A-43-18 | R-43-07 | Given 模拟运行超时/返回错误/场景期望不符，Then 脚本不崩溃、记录 timeout/失败原因、退出码 1；满足全部期望时退出 0；`--scenario`/`--output` 兼容可用。 |
| A-43-19 | R-43-07 | Given DEV-39 预算差异，Then 产出可核对 usage 明细/合计与两个数字来源对照；汇总模板/文档采用单一口径；无法还原的差异明确标注“不可核对”；历史 `backup/dev-39-20261219/results/*.json` 字节不变；相关文档同步。 |
| A-43-20 | R-43-08 | Given 运行孤儿工具默认只读（当前开发库），Then DB 文件 SHA-256 前后一致，输出外键检查总数（当前为 2+4=6 条）及明细摘要（不含长原文/密钥），不创建备份或删除。 |
| A-43-21 | R-43-08 | Given 测试库构造等价孤儿，When `--execute`，Then 先备份并校验（备份可用、SHA-256 记录）、导出 `orphans_dump.json`，事务内仅删除白名单孤儿且精确行数；`PRAGMA foreign_key_check` 归零（或仅余未纳入项）、`PRAGMA integrity_check=ok`、其他表计数不变、报告含前后哈希/计数/行数/路径；退出 0。 |
| A-43-22 | R-43-08 | Given 备份失败/删除后复核不一致/白名单外外键违规/路径越界/异常中断，Then 分别退出 3/2/非 0/1，原数据不被部分删除（事务回滚），错误说明清晰；重复执行 `--execute` 时 0 孤儿退出 0 且无新增删除/备份。 |
| A-43-23 | R-43-08 | Given 正式执行（经产品负责人确认后），Then 开发库外键检查仅余未纳入项（当前两类归零）、`integrity_check=ok`、有效场次 5 场与有效数据未变、报告与备份留在 `backup/cleanup-orphans/<时间戳>/`、文档记录执行结果；未获确认前不执行真实清理。 |
| A-43-24 | 全局 | Given 本轮改动完成，When 运行定向与全量 pytest，Then 既有 1785 用例不回归且新增用例全部通过（0 failed/skipped，允许既有 2 个第三方 warning）；评估/判分/Prompt 契约测试 ≥247 passed。 |
| A-43-25 | 全局 | Given 本轮改动，Then 无 Prompt/模型/分析算法变更；无新增真实模型调用；无未批准的 schema 迁移；文档（规格/技术方案按需、PRD 附录、架构、测试计划、指引手册、progress、decision-log、README 等）与实际变更一致，不重复未变内容。 |

### 7.4 验收汇总表（2026-12-21 交付检查按真实结果回填）

| 分组 | 验收编号 | 状态 | 证据与遗留 |
|---|---|---|---|
| `/` 批次批量与筛选 | A-43-01～06 | 通过（QA-43-05 已补测） | `backup/dev-43-tdd/`、`backup/dev-43-perf/`、`backup/qa-dev43/`；独立 QA 对照通过；DEV-44 新增 `test_dev44_delivery_closure.py` 覆盖 `/` 60 场次截断 50、显式旧 `session_id` 补偿与 `/analysis` 当前场次筛选补偿 |
| `/analysis` 性能 | A-43-07～09 | 通过 | 零 schema 33.72ms 未达 ≤31.7ms 后按 D-43-2 门禁加 0014 覆盖索引；最终中位 19.94ms/33 SQL（基线 27.67ms）；`test_analysis_query_optimization.py`、`test_migration_0014_comments_index.py` |
| 清理脚本路径 | A-43-10～11 | 通过 | `test_cleanup_test_sessions_script.py` 路径边界（根内、`..`、根外绝对、同前缀兄弟、符号链接/目录联结拒绝） |
| 合规关闭展示 | A-43-12～13 | 通过 | `test_web_p2_collection_room.py` 关闭态隐藏全局地址与“全局配置”、未知场次降级、模板无 `\|safe` |
| PATCH 空串语义 | A-43-14～15 | 通过（QA-43-05 已补测） | `""`→`NULL`/响应 `null`，`null`/缺省不变、空白/非法 400、`platform` 不落库；DEV-44 补清空后 start 按无地址 400 `ROOM_URL_REQUIRED` 边界测试 |
| 评估基建 | A-43-16～19 | 通过（DEV-44 关闭遗留） | `ok`/`schema_error`/`empty` 与 QA-43-01 证据状态断言通过，预算统一 8,925,886 且 QA-43-03 已修复硬编码并加回归测试；**DEV-44 修复 QA-43-02：`chunk3_fail` DB 状态为 1/2/4/5 succeeded、3 failed（`MODEL_UNKNOWN_ERROR`），整次 run 仍 `MAP_CHUNK_FAILED` 终态失败**；DEV-44 修复 QA-43-04：`eval_golden.py` 以捕获提示词实际文本重新计算 map 组合/merge 指纹并与 DB 一致（`prompt_map_assembled_recomputed`/`prompt_merge_assembled_recomputed`） |
| 孤儿治理 | A-43-20～23 | 通过 | dry-run 只读/SHA 不变、`--execute` 删除 6 行（2+4）、外键违规 6→0、完整性 ok，备份/报告 `backup/cleanup-orphans/20261220-210524/` |
| 回归与文档 | A-43-24～25 | 通过（DEV-44 复测；未发布） | QA-43-01/03 复测全量 **1835 passed / 2 warnings / 0 failed / 0 skipped**（`backup/qa-dev43/full_pytest_after_fix.txt`）；DEV-44 修复后全量结果见 `backup/dev44_full_pytest.txt`（117 项定向通过、golden 4/4）；AI 评估/契约 **324 passed**；2026-12-21 真实 AI Evals 语义质量通过（旧 V1.0 full20 accuracy 95%/overclaim 1 → 候选 100%/0），#26 30 次/版复测中位延迟比 1.253 临界超 1.25、均值/P95 优于旧版；文档已同步 |

> **交付判定（2026-12-21，DEV-44 收口后）**：QA-43-02/04/05 已由 DEV-44 修复并补测，A-43-16/17 关闭；`eval_golden.py` 4/4 通过，定向 117 passed；**代码/QA 严格验收阻断项已解除**。但 #26 延迟中位比 1.253 仍略高于 1.25 容差（均值 0.871、P95 更低，不构成稳定退化证据）、#27 独立人工金标抽检尚待产品负责人/第三方填写且旧 full20 原始生成产物不可恢复，故**仍不标记可发布、不提交/不推送/不部署**；正式放行需产品负责人确认延迟边界口径与人工抽检安排后授权。`v1.1-rc1` 仍仅指向 `ddad41c`（不含工作区 DEV-44 改动）。

---

## 8. 影响范围、依赖、风险与实施阶段建议

### 8.1 预计影响文件（实现阶段确认，不预先改代码）

- `src/liveinsight/api/routes_pages.py`、`src/liveinsight/api/routes_analyses.py`、`src/liveinsight/api/routes_sessions.py`、`src/liveinsight/api/session_view_helpers.py`
- `src/liveinsight/application/sessions.py`、`src/liveinsight/adapters/db/repositories.py`
- `src/liveinsight/web/templates/sessions/_collector_panel.html`（若 Q-43-3 选 A）
- `scripts/cleanup_test_sessions.py`、`scripts/eval_golden.py`、新增 `scripts/cleanup_orphan_rows.py`
- `tests/fixtures/golden/*.json`（按 Q-43-5）、相关既有测试扩展 + 新增测试文件
- 文档：`specs/dev-43-*.md`（本文）、技术方案（实现前准备）、`docs/progress.md`、`docs/decision-log.md`、`docs/08-test-plan.md`、`docs/09-evaluation-report.md`（§14.6 预算口径补注）、`docs/指引手册.md`（脚本路径/孤儿工具说明）、`docs/03-PRD.md` 附录、`README.md` 等按实际同步；无变更的不重复改。

### 8.2 依赖与约束

- 依赖既有 DEV-42 备份数据库 `backup/cleanup-test-data/20261220-041635/liveinsight.db`（只读副本用于性能数据集 A）；若该文件不可用，需先说明并按 Q-43-8 调整性能方案，不编造数据。
- 依赖既有 `tests/fixtures/golden/fake_*.json` 与 `mock_source` 生成 69 条 demo 数据；Q-43-5 选 A 时可在评估脚本内用隔离 Settings 覆盖分块参数，不改产品默认配置。
- 不新增第三方包；不调用真实模型；不写 C 盘备份。
- 真实开发库孤儿执行需产品负责人确认；执行前确保备份目录可写、磁盘足够。

### 8.3 主要风险与缓解

| 风险 | 等级 | 缓解 |
|---|---|---|
| 性能计时受机器负载影响，误判达标/回归 | 中 | 固定数据集 + 同机同轮 1 预热 5 次中位 + 记录原始样本/SQL 条数硬门禁；SQL 条数不达标直接失败；延迟异常复测 |
| 把筛选逻辑优化成结果变化（排序/前 50/补偿） | 中 | 先写新旧对照测试矩阵，覆盖全部筛选组合与边界；观察 `filter_sessions` 原逻辑作为对照 |
| Q-43-2 若新增索引遗忘 downgrade 或影响数据 | 中 | 仅索引、不改字段；迁移 upgrade/downgrade 测试；无批准不写迁移 |
| 改变 `PATCH room_id=""` 语义破坏调用方 | 中 | 按 Q-43-4 明确确认；更新测试/手册；验证现有页面/采集/对比逻辑按 truthy 兼容 |
| 改夹具让场景“假绿” | 中 | 固定期望断言（chunk3_fail 必须块 1/2 成功块 3 失败；ok 必须 0 invalid citation；指纹非空且等于 registry）；失败时如实红灯不降标准 |
| 孤儿清理误删有效行 | 高 | 白名单仅两类 + 精确 `WHERE NOT EXISTS` + 事务 + 行数等于审计值 + 备份/校验 + 删除前后完整性/表计数复核 + 先只读 dry-run 经确认再执行；失败回滚 |
| 评估脚本修改影响其他测试/文档 | 低 | 保留旧 CLI 与兼容字段；补充单元测试；更新文档说明新行为 |
| 真实开发库未经授权被修改 | 高 | 默认只读；`--execute` 需显式参数；真实库执行单列为 T8 且等待产品确认；备份先行 |

### 8.4 建议实施阶段（确认后执行，严格逐任务 TDD）

1. **T0 准备**：确认 Q-43-1～8；备份受影响文件/当前 DB 到工作区 `backup/`；保存安全基线（pytest 1785、AI 评估测试 247、性能实现前基线数据集 A/B 与筛选组合）。
2. **T1（R-43-01）**：`/` 批次批量聚合（先写失败测试：SQL 次数/逐场对照 → 实现 → 绿）。
3. **T2（R-43-03）**：`/` 筛选路径收口（先语义对照矩阵与筛选基线 → 实现 → 性能复测）。
4. **T3（R-43-02）**：`/analysis` 主来源性能达标（先补测旧基线 → 零 schema 优化 → 若不达标按 Q-43-2 决策索引方案 → 复测/语义对照；含迁移测试若适用）。
5. **T4（R-43-04/05/06）**：#20 三项低风险加固（路径限制、合规关闭展示、PATCH 空串语义；先红后绿；覆盖正常/边界/异常）。
6. **T5（R-43-07）**：评估基建修复（`eval_golden.py` 轮询/夹具/ PromptLoader 装配/指纹/预算对账；先写脚本失败测试 → 实现 → 4 场景实跑通过）。
7. **T6（R-43-08）**：孤儿治理工具实现与隔离测试；在真实开发库只读审计生成清单（不执行删除）。
8. **T7 交付检查**：全量回归（≥1785+新增）、AI 契约测试、性能前后对比表、文档同步、独立 QA 视角复核；确认后按授权执行真实孤儿清理（若批准）并复核报告/备份。
9. **T8 复盘与记录**：更新 progress/decision-log/README/需求池，保留全部可复现证据；未通过检查不标记可发布。

---

## 9. 附：本轮明确保持不变的关键规则（防回归清单）

- DEV-42 场次说明卡、`created=1` 回执、`/data` 零数据引导、采集卡保存/开始 JS 与令牌校验、`custom` 平台 400 与上传引导、未知场次片段 200 降级、地址白名单/优先级/显式回写规则全部不变（R-43-05 仅收敛关闭态全局地址展示）。
- `PATCH platform` 仍不落库；本轮不新增平台切换。
- 清理脚本业务白名单/禁止 `all` 与通配符/备份/审计/报告/退出码语义不变（仅新增路径边界）。
- 不得删除或掩盖既有测试/失败；不得修改历史评估原始数据或黄金题集题目；不得修改 Prompt/模型/算法。
- 真实用户价值与上线结果仍待验证，本规格不声称上线收益。

---

**决策状态汇总**：Q-43-1～Q-43-8 已于 2026-12-20 由产品负责人确认按推荐方案执行（D-43-1～D-43-8，见 §5）。  
**仍需在执行前单独确认的两个门禁**：  
1. D-43-2：若零 schema 方案未达 `/analysis` ≤31.7ms 目标，新增只读覆盖索引迁移前须再次确认；  
2. D-43-7：孤儿清理工具实现与测试完成后，对真实 `data/liveinsight.db` 执行 `--execute` 前须再次 dry-run 并确认。
