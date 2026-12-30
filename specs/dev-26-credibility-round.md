# SpecDD：DEV-26 可信度补强轮（本轮增量 PRD / Spec）

> 规格驱动开发（Specification-Driven Development，先定可评审规格再写业务代码）文档。
> 适用任务：DEV-26「可信度补强轮」（在复盘文档原 DEV-26 计划"提示词升级 + 黄金集重跑"基础上扩展，吸收迭代事项 AI-01/02/03 + DEBT-01~04）。
> 对应需求：FR-QA-001、FR-ANL-001、FR-RUN-001（评估留痕）、BR-008、BR-021、AI-005、§12.2 EVAL-004/005/007、EXC-006/007/008。
> 状态：待产品负责人评审。本文档为**增量规格**，未涉及的既有需求（docs/03-PRD.md 全部 P0/P1/P2）保持有效，不重写产品 PRD。

## 0. 本轮问题与用户场景

### 0.1 当前问题（证据来源）

| # | 问题 | 证据 | 归属事项 |
|---|---|---|---|
| P1 | 单轮问答（FR-QA-001，P0 功能）没有任何质量数据，EVAL-007 至今 SKIP | docs/09-evaluation-report.md §3.7 | AI-01 |
| P2 | 幻觉率仍有 15%（eval_judge 实测 14.76%），典型为"轻度泛化"（把"询问"写成"关注"、用"观众/大家"暗示多数） | data/eval_judge_20261208_155245.json、09 报告 §3.8.3 | AI-02 |
| P3 | EVAL-004 数字口径矛盾（09 报告 §2.1 写 82%，§3.6 写 79%，未标注各自的提示词版本） | docs/09-evaluation-report.md §2.1 / §3.6 | AI-03 |
| P4 | 项目无 Git 版本控制，提示词"可回滚可复现"承诺缺少版本底座 | `git status` 返回 not a git repository | DEBT-01 |
| P5 | README「项目限制」过时（称"无 Web UI""无效果基线""MVP 用 FakeModelGateway"，与 DEV-14/22/23 现状矛盾） | README.md L211-L220 | DEBT-02 |
| P6 | progress.md / decision-log 断档（DEV-21~25 未登记） | docs/progress.md 章节止于 DEV-20 | DEBT-03 |
| P7 | 测试入口脆弱：`uv run pytest` 收集失败（ModuleNotFoundError: No module named 'tests'），必须 `python -m pytest` | 2026-12-08 本地实测 | DEBT-04 |

### 0.2 用户场景

- **US-006 延伸（直播运营问问题）**：运营问"发货时间有什么问题"后，需要确信回答不是 AI 编的——这要求 EVAL-007 有真实数据、EVAL-005 幻觉率有量化记录（对应 P1/P2）。
- **US-011 延伸（可审计）**：用户/评审者查看文档与运行记录时，文档数字与提示词版本必须对得上（对应 P3/P5/P6）。
- **维护者场景（新增）**：协作者在另一台机器复现"571 测试全绿"结论时，命令必须可靠（对应 P7）；回滚提示词/代码必须有版本历史（对应 P4）。

### 0.3 本轮目标

1. **AI-01**：完成 EVAL-007 问答回答支持率的首次真实测量并建立基线（PRD §12.1：目标值在基线测量后设定）。
2. **AI-02**：提示词 v4 收敛轻度泛化幻觉，并用同一口径与 v3 对比验证。
3. **AI-03**：EVAL-004 口径统一，历史数字全部标注提示词/数据版本，固化唯一"当前基线"。
4. **DEBT-01~04**：Git 版本控制、README 收口、progress/decision-log 补档、测试入口修复。

**非目标（本轮明确不涉及）**：见 §2.3。

## 1. 需求编号与适用范围

### 1.1 功能变更总表

| 事项 | 类型 | 涉及变更物 | 需求映射 |
|---|---|---|---|
| AI-01 EVAL-007 补测 | 评估任务 + 评估脚本扩展 | `scripts/eval_qa_support.py`（新增）或 `scripts/eval_judge.py` 扩展 QA 入口 | FR-QA-001、EVAL-007 |
| AI-02 提示词 v4 | 新增提示词版本 | `prompts/theme_map.v4.md`（新增）、`prompts/theme_merge.v4.md`（新增）、`prompts/registry.yaml`（新增条目 + active 指针切换） | FR-ANL-001、BR-008、BR-021、EVAL-005 |
| AI-03 口径统一 | 文档修正 + 基线固化 | `docs/09-evaluation-report.md`（标注版本 + 固化基线） | EVAL-004、§12.1 |
| DEBT-01 Git | 工程底座 | `.gitignore`（核查）+ 本地 Git 仓库 | NFR-PORT-001 |
| DEBT-02 README 收口 | 文档 | `README.md` | AI-005 |
| DEBT-03 进度补档 | 文档 | `docs/progress.md`、`docs/decision-log.md` | NFR-MAINT-001 |
| DEBT-04 测试入口 | 工程配置 | `pyproject.toml`（pytest 配置） | NFR-MAINT-001 |

### 1.2 移除项

无。本轮不删除任何功能、提示词版本、测试或历史数据。

### 1.3 非目标（本轮不做，保持原优先级）

| 非目标 | 原因 | 重启条件 |
|---|---|---|
| UX-01 后台执行 + 进度反馈（AnalysisWorker） | 动运行状态机，独立一轮做（已预排为下轮主线） | 本轮收官 |
| BUG-01 模型限流退避 | 与 UX-01 同属分析执行链路，合并改 | 随下轮 UX-01 |
| FEAT-02 流式输出、FEAT-01 QA 重试、React 前端、飞书、多轮问答 | 价值未到，不堆功能 | P2/P3 触发条件见迭代规划 |
| PERF-01 时延优化 | 瓶颈未定位（并发机制已有），先低成本实测 | 对比实验有数据后 |
| UX-02 新手引导 | 无用户证据 | 目标用户走查后 |
| 真实直播 CSV 验证、QA 多块 fixture（DEBT-05） | 非本轮目标 | 下轮 |

## 2. 输入输出

### 2.1 AI-01（EVAL-007 补测）

| 项 | 说明 |
|---|---|
| 输入 | ① 黄金问题集 `data/golden_questions.json`（data_version 记录于文件）；② 真实模型（qwen3.7-plus）QA 真实输出（answer_summary、evidence_keys、confidence，**必须从真实运行报告读取**）；③ Judge 提示词模板（09 报告 §4.2，与 EVAL-002/003/005 同款） |
| 输出 | `data/eval_qa_support_<时间戳>.json`（逐题评分 + 汇总：支持/部分支持/不支持分布）；09 报告 EVAL-007 行更新 |
| 副作用 | 模型调用费用（估算 < ¥0.3）；不修改任何业务表 |

### 2.2 AI-02（提示词 v4）

| 项 | 说明 |
|---|---|
| 输入 | v3 提示词全文（`prompts/theme_map.v3.md` / `theme_merge.v3.md`，只读）；5 品类评估数据集（与 DEV-24/25 相同） |
| 输出 | `prompts/theme_map.v4.md` / `prompts/theme_merge.v4.md`（新文件）；`prompts/registry.yaml` 新增 v4 条目；`data/eval_judge_<时间戳>.json` + `data/eval_004_report_<时间戳>.json`（v4 与 v3 同口径各一份） |
| 副作用 | 过门槛后 active 指针切换到 v4；新分析运行记录写 v4 版本号 |

### 2.3 DEBT-01~04

| 项 | 说明 |
|---|---|
| 输入 | 当前工作区状态 |
| 输出 | Git 本地仓库 + 首次提交；更新后的 README / progress / decision-log；pyproject.toml pytest 配置 |
| 副作用 | 无业务行为变化 |

## 3. 业务规则（确定性，由程序/流程保证）

### 3.1 AI-01 EVAL-007

1. **评估对象必须是真实运行输出**：QA 的 answer_summary 与 evidence_keys 从真实模型运行留档读取，禁止在评估脚本中硬编码主题/回答（历史教训：硬编码假数据曾导致 84% 幻觉率误判）。
2. **数据集一致**：评估脚本与业务逻辑使用同一份黄金问题集与同一分类映射，msg_id 必须可对齐（历史教训：两套数据集导致 msg_id 不匹配）。
3. **评分口径**：每题按"回答是否被其 evidence_keys 对应评论原文支持"判为 full / partial / none（与 EVAL-002/003 同一 Judge 三档口径）；EVAL-007 = full+partial 记支持的定义沿用 09 报告 §4.2 模板输出，最终计算公式在脚本中显式定义并在报告注明。
4. **可追溯**：结果 JSON 记录 prompt_id/version/sha256、model_id、temperature、data_version、运行时间。
5. **失败案例保留**：none 档逐条留档，不删除、不筛除。

### 3.2 AI-02 提示词 v4

1. **只增不改**：v3 及更早版本文件只读；v4 以新文件落地（BR-008、AGENTS.md §9.3）。
2. **v4 在 v3 基础上追加的约束**（核心改动，实现时可细化措辞但不得弱化）：
   - summary（摘要）只描述评论中**出现过的提问、咨询、反馈内容本身**；
   - 禁止评价性转述：不得把"询问/问了"改写为"关注/担心/满意"等带态度的词；
   - 禁止数量与范围推断：不得用"观众/大家/很多人/普遍"暗示多数，除非证据原文明确如此表述（v3 禁止词表继续有效）。
3. **v3 全部既有约束保留**：防幻觉硬约束、运营类主题（物流/价格/售后/库存）独立保留不被吞并、Map 阶段必须包含运营类。
4. **切换门槛（active 指针）**：v4 必须通过 §7 全部门槛测试后才允许切换；任一门槛不达标则保留 v3 为 active，v4 标记为实验版本，结果照实记录。
5. **黄金问题集回归**：提示词变更必须重跑黄金集（PRD §12.4.6），未通过不得切换 active。

### 3.3 AI-03 口径统一

1. 09 报告中每一个 EVAL-004 数字必须带**提示词版本 + 数据版本**标签；§2.1 与 §3.6 的矛盾通过标注澄清，**不删除历史数字**（保留演进轨迹）。
2. "当前基线"定义为：**同一数据、同一脚本下 v4 与 v3 各跑一次的同口径对比结果**；固化后单值表述（如"EVAL-004 当前基线 = X%（v4，data_version=Y）"）。

### 3.4 DEBT-01~04

1. **DEBT-01**：Git 仅建本地仓库；敏感内容不入库（`.env*`、`data/`、`backup/`、日志、数据库文件）；提示词全部版本文件入库（版本回滚依赖它们）。
2. **DEBT-02**：README 修改遵循 AI-005"能力表述诚实"——区分已实现/部分实现/未实现，不得把模拟数据结果表述为真实直播效果。
3. **DEBT-03**：progress.md 补记 DEV-21~25 摘要（从 09 报告与既有记录整理，只记事实）；decision-log 追加本轮决策；不改写历史条目。
4. **DEBT-04**：修改后 `uv run pytest` 与 `uv run python -m pytest` 行为等效；不删减、不跳过任何既有测试。

## 4. 变更后的业务流程

### 4.1 EVAL-007 评估流程（新增，评估侧，不进产品主链路）

```
黄金问题集(data_version 固定) → 每题构造 QA 请求（5 品类数据，范围同 DEV-24）
  → 真实模型 qa_map/qa_reduce（提示词版本固定并记录）
  → 保存真实输出 JSON（含 answer_summary + evidence_keys）
  → Judge（qwen3.7-plus, temperature=0.0）逐题评审 full/partial/none
  → 汇总 EVAL-007 + 失败案例留档 → 更新 09 报告
```

### 4.2 提示词 v4 验证流程（新增）

```
v3 提示词 + 5 品类数据 → 真实运行 → Judge 评估 → 基线结果（A 组）
v4 提示词 + 同一数据   → 真实运行 → Judge 评估 → 对比结果（B 组）
  → A/B 同口径对比（EVAL-002/003/004/005 四指标）
  → 全部门槛达标 → 切 active → 固化基线；否则保留 v3 active
```

### 4.3 产品主链路

**无变化。** 导入→分析→证据核对→报告导出的业务流程、API、UI、数据库结构本轮均不动。

## 5. 异常与安全边界

| 场景 | 处理 | 关联 |
|---|---|---|
| 评估脚本读不到真实运行输出 | fail-closed：报错终止，禁止回退到硬编码数据 | §3.1.1 |
| msg_id 对不上（数据集不一致） | 报错终止并提示数据集路径不一致，不静默跳过 | §3.1.2 |
| v4 输出不符合 ThemeItem/QAItem Schema | MODEL_CONTRACT_ERROR，同 v3 流程失败，不重试 | EXC-008 |
| 模型限流（429）/超时 | 评估脚本沿用冷却重试；产品侧行为不变（EXC-006/007 维持） | EXC-006/007 |
| v4 门槛未达标 | 不切 active，如实记录结果与差距，保留失败案例 | §3.2.4、§12.1.5 |
| Git 提交含敏感内容 | .gitignore 先行核查；密钥/真实数据/日志/数据库不入库（AGENTS.md 五.8） | §3.4.1 |
| 文档补档与 09 报告数字冲突 | 以 09 报告实测数字为准，补档只引用不新造 | §3.4.3 |

**安全边界不变**：本地回环绑定、写操作令牌、日志脱敏、Jinja2 autoescape、提示词密钥泄露检测等既有机制本轮零改动；v4 提示词文件在注册表加载时照常过密钥泄露检测与 SHA-256 校验。

## 6. 兼容要求

1. **历史运行记录**：runs 表已有 prompt_id/version/sha256 字段，历史运行保持 v3/v2 记录不变；v4 上线后新运行记录 v4（BR-008）。
2. **提示词历史版本**：v1/v2/v3 文件与注册表条目原样保留，可随时回滚（回滚只改 active 指针）。
3. **数据库**：无 schema 变更，无数据迁移，历史快照/结论/报告不受影响。
4. **API/UI**：无接口签名变化，前端无需改动。
5. **评估数据**：历史 eval JSON 留档不改；09 报告以"标注 + 追加"方式更新，不删除历史数字。
6. **既有测试**：571 个用例必须全绿；新增用例只增不改既有断言。

## 7. 评估要求（指标、基线、目标、验证方式）

### 7.1 指标与目标

| 指标 | 旧基线（来源） | 本轮目标 | 验证方式 |
|---|---|---|---|
| **EVAL-007 问答回答支持率** | **无基线（首次测量）** | 先测量建立基线；本轮**不设阈值**（遵循 PRD §12.1"目标值在基线测量后设定"），测得后下轮设定目标 | 真实模型 QA 运行 + Judge 逐题评审，全量黄金问题集 |
| **EVAL-005 幻觉率** | 14.76%（v3，eval_judge_20261208_155245.json） | **< 15%（不劣化底线）**，期望 ≤ 10%；同时逐条案例人工复核"轻度泛化"是否消除 | v3/v4 同口径各跑一次 5 品类，Judge 对比 |
| **EVAL-003 结论支持率** | 94%（v3） | **≥ 94%（不劣化）** | 同上 |
| **EVAL-002 引用支持率** | 100%（v3） | **= 100% 保持** | 同上 |
| **EVAL-004 主题覆盖率** | 79%/82%（口径矛盾，见 §3.3） | 以 v3/v4 同口径对比为准：**v4 不低于 v3**；固化为唯一当前基线 | 同一数据集同一脚本跑 A/B 两组 |
| **EVAL-001 引用合法率** | 100% | = 100% 保持（自动校验，零容忍） | 自动校验 |
| **回归** | 571 passed | 全绿（数量随新增用例增长） | `uv run pytest` 与 `uv run python -m pytest` 双命令验证 |

### 7.2 成本与性能

| 项 | 估算依据 | 说明 |
|---|---|---|
| EVAL-007 补测 | **2026-12-08 修正**：QA 路径每题需 5 Map + 1 Reduce 共 6 次调用（DEV-23 实测单题 163s）；全量 100 题串行 ≈ 4.5 小时 + ≈ ¥1。初版"< ¥0.3"仅算了 token 漏了时间成本，现予更正 | 估算值，以账单为准；规模方案见 §15 决策 D1 |
| v4 验证（A/B 两组） | 主题路径 ¥0.013/品类（EVAL-009 基线）× 5 品类 × 2 组 + Judge ≈ < ¥0.3 | 同上 |
| 时延 | 不设目标（非本轮关注点），但记录实际耗时供 PERF-01 后续使用 | 运行记录留痕 |

### 7.3 评估记录规范

每份评估 JSON 必须含：prompt_id、version、sha256、model_id、temperature、data_version、运行时间、脚本版本路径；09 报告同步登记。无基线项（EVAL-007）明确写"首轮测量值，未设验收阈值"，不得写成"达标"。

## 8. 验收标准（GWT）

### 8.1 AI-01 EVAL-007 补测

1. Given 黄金问题集 100 题，When 执行 QA 真实运行 + Judge 评估，Then 产出逐题 full/partial/none 评分 JSON，且 JSON 含提示词版本与 sha256。
2. Given 评估脚本运行，When 真实输出文件缺失或 msg_id 对不上，Then 脚本报错终止，不得回退到任何硬编码数据。
3. Given 评估完成，Then 09 报告 EVAL-007 行由 SKIP 更新为真实数值，标注"首轮基线，未设阈值"。
4. Given 评审结果存在 none 档案例，Then 失败案例全部留档可查。
5. **边界**：Given 某题 evidence_keys 为空（回答为"未找到足够证据"），When 评审，Then 按"正确拒答"单独归类统计，不计入支持率分母的规则需在报告显式注明。
6. **失败**：Given 模型调用失败/限流超过重试上限，Then 该轮评估标记失败并记录错误分类，不输出部分结果冒充完整评估。

### 8.2 AI-02 提示词 v4

1. Given v4 提示词文件创建，When 注册表结构测试 + 模板契约测试运行，Then 全部通过（变量白名单、SHA-256、密钥泄露检测）。
2. Given v4 与 v3 同口径 A/B 评估完成，When 对比四指标，Then EVAL-005 < 15%、EVAL-003 ≥ 94%、EVAL-002 = 100%、EVAL-004 ≥ v3 同口径值，四条全部满足才允许切换 active。
3. Given 任一门槛未达标，Then active 保持 v3，v4 状态记为实验，差距与失败案例写入 09 报告。
4. Given active 切换到 v4，When 新建分析运行，Then 运行记录 prompt_version=4 且 sha256 与注册表一致；历史运行记录不变。
5. Given 黄金问题集回归执行，Then 按 PRD §12.4.6 通过后才切换 active。
6. **边界**：Given v3 文件，When 本轮任何步骤结束，Then v3 文件内容与 sha256 与切换前完全一致（只读校验）。
7. **失败**：Given v4 输出 Schema 不匹配，Then 映射 MODEL_CONTRACT_ERROR 照常失败，不降级、不重试超限。

### 8.3 AI-03 口径统一

1. Given 09 报告更新，Then 每个 EVAL-004 数字带提示词版本 + 数据版本标签；§2.1 与 §3.6 不再出现无标签的矛盾数字。
2. Given A/B 对比完成，Then 报告给出唯一"当前基线"单值表述及设定理由。

### 8.4 DEBT-01~04

1. Given `git init` 完成，When `git status` / 首次提交，Then 仓库可用；`.env*`、`data/`、`backup/`、日志、数据库不在版本库中；提示词 v1~v4 全部在版本库中。
2. Given README 更新，Then 不再出现"无 Web UI""无效果基线"等与现状矛盾的表述；已实现/未实现如实区分。
3. Given progress.md 补档，Then 含 DEV-21~25 条目且数字与 09 报告一致；decision-log 含本轮决策记录。
4. Given pyproject.toml 配置完成，When 分别执行 `uv run pytest` 与 `uv run python -m pytest`，Then 两者均全绿且用例数一致。
5. **失败**：Given 任一命令下出现测试收集错误或用例被跳过/删除，Then DEBT-04 不得判完成。

## 9. TDD 测试设计（先红后绿）

| 测试 | 内容 | 阶段 |
|---|---|---|
| `tests/unit/test_eval_qa_support.py`（新增，若新增独立脚本） | ① 评分计算函数（full/partial/none → 支持率公式）；② 输入校验：真实输出文件缺失抛错、字段缺失抛错；③ 断言脚本内无硬编码回答/主题数据（AST 扫描，沿用 mock_source 的 AST 门禁做法） | 先红后绿 |
| 既有注册表/契约测试 | v4 条目过 sha256、白名单、密钥泄露检测（现有测试自动覆盖，新增 v4 fixture 数据） | 回归 |
| 黄金集门禁 `scripts/eval_golden.py` | v4 active 后 4 场景重跑 | 门禁 |
| 全量回归 | 571+ 全绿，双命令验证 | 门禁 |

## 10. 尚待产品负责人确认的关键问题

| # | 问题 | 我的建议 | 影响 |
|---|---|---|---|
| Q1 | Git 范围确认：是否仅本地仓库（不推送远端）？`评论模拟数据/`、根目录 2 个 PDF 资料是否入库（涉及数据授权，AGENTS.md 四.7）？ | 仅本地；`评论模拟数据/` 与 PDF 不入库（授权状态不明），加进 .gitignore | DEBT-01 执行边界 |
| Q2 | v4 切 active 的门槛：EVAL-005 用"<15% 不劣化底线"还是"≤10% 才切换"？ | 用"<15% 且其余三指标不劣化"作为切换底线、"≤10%"作为期望值写入报告；避免目标定死导致 v4 被迫搁置 | AI-02 切换判定 |
| Q3 | EVAL-007 本轮只测不设阈值（下轮设），是否认可？ | 认可（遵循 PRD §12.1，不编造目标值） | AI-01 验收口径 |
| Q4 | EVAL-007 评估范围：全量 100 题还是抽样？ | 全量 100 题（成本 < ¥0.3，且抽样会削弱代表性） | AI-01 成本与代表性 |
| Q5 | DEBT-03 补档是否同时把复盘中 DEV-26/27/28 的旧计划改写为新迭代编号（IR 序列）？ | 只补 DEV-21~25 事实 + 在 decision-log 记录"DEV-26 范围由本规格扩展"，旧计划文字保留不改写 | 文档一致性 |
| Q6 | "正确拒答"（回答"未找到足够证据"且确实无证据）在 EVAL-007 中如何计入？ | 单独统计为"正确拒答率"，支持率分母只含有证据支持需求的题目，公式写进报告 | EVAL-007 计算口径 |

## 11. 增量技术方案

### 11.1 现有实现盘点与可复用能力（只读检查结论，2026-12-08）

| 现有能力 | 位置 | 本轮复用方式 |
|---|---|---|
| Judge 调用封装 `judge_call()`（temperature=0.0、JSON mode、异常吞掉返回 None） | `scripts/eval_judge.py:154` | EVAL-007 直接 `import eval_judge` 复用（同目录，脚本模式 sys.path 已含 scripts/） |
| 按 msg_id 精确查评论原文 `load_comments_by_keys()` | `scripts/eval_judge.py:81` | EVAL-007 查证据原文同款逻辑（QA 的 evidence_keys 同为 msg_id） |
| checkpoint 断点续跑模式 | `scripts/eval_judge.py:331-348` | EVAL-007 长时运行照搬（每品类落盘一次） |
| QA 真实输出已含完整字段 | `scripts/eval_real_llm.py:241-249`：qa_id / question / answer_summary / evidence_keys / confidence | EVAL-007 的评估输入直接来自该输出结构，无需改 Pipeline |
| PromptLoader 显式版本加载 | `src/liveinsight/adapters/prompt_loader.py` + `prompts/registry.yaml` | A/B 评估按 `version=3/4` 显式加载，不切 active 指针即可对比 |
| 提示词注册表契约测试（sha256 / 白名单 / 密钥泄露检测） | `tests/contract/test_prompt_registry.py` | v4 条目自动过门槛，无需新测试框架 |
| pytest 配置块 | `pyproject.toml:40-44` `[tool.pytest.ini_options]` | DEBT-04 只需在现有块内加一行 |
| .gitignore 基础规则 | `.gitignore`（已排除 data/、backup/*、.env） | DEBT-01 补 4 条规则即可 |

### 11.2 各事项技术方案

**AI-01 EVAL-007（新增 `scripts/eval_qa_support.py`，约 150~200 行，不进产品包）**

```
输入：QA 真实输出 JSON（eval_real_llm.py --only qa 的 qa_answers）
     + 黄金问题集（题目与期望）+ 评论 CSV（evidence_keys → 原文）
流程：逐题组装 Judge 提示词（复用 09 报告 §4.2 三档口径 full/partial/none）
     → judge_call() 评分 → checkpoint 落盘 → 汇总 EVAL-007 + 正确拒答率
输出：data/eval_qa_support_<时间戳>.json（逐题评分 + 汇总 + 版本留痕）
```

- 评分计算函数（支持率公式、正确拒答单独归类）写成**纯函数**置于脚本顶部，配单测。
- 真实输出缺失 / msg_id 对不上 → 显式报错终止（fail-closed），禁止任何回退数据。
- Judge 提示词与 EVAL-002/003 同一风格、temperature=0.0，评分档位措辞与 09 报告 §4.2 一致。

**AI-02 提示词 v4（2 个新文件 + 注册表 2 条新条目）**

- `prompts/theme_map.v4.md` / `prompts/theme_merge.v4.md`：以 v3 全文为底，**只增不减**，追加三条收紧规则：
  1. summary 里禁止评价性动词（"关注/担心/满意/喜欢/期待"等）除非评论原文出现该词；"询问/问了/提到/说"为默认转述动词；
  2. 禁止多数暗示词（"观众/大家/很多人/不少/都"）除非证据原文明确如此表述；小样本用"有观众/评论中有人/一条评论提到"；
  3. v3 的"一句话原则"收紧为："把 summary 写成'哪条评论问了什么'，不写成'观众怎么样了'"。
- `prompts/registry.yaml`：新增 v4 两条，`status: "deprecated"`（注册表仅 active/deprecated 两态；deprecated 在此表示"已登记未激活"），changelog 写明 A/B 门槛；**门槛通过后**切 active 并把 v3 转 deprecated（只改指针，不动文件）。
- A/B 评估：`eval_004_theme_coverage.py` / `eval_judge.py` 现有脚本按显式 version 加载 v3 与 v4 各跑一组（同一数据集、同一模型、同一参数），产出同口径对比。

**AI-03 口径统一（仅改 `docs/09-evaluation-report.md`）**

- 每个 EVAL-004 数字加 `[提示词版本 | data_version]` 标签；§2.1 与 §3.6 的差异标注为 v2/v3 阶段数据，保留不删。
- A/B 完成后写入唯一"当前基线"单值 + 设定理由（PRD §12.1）。

**DEBT-01 Git（工程底座，最先做）**

- `git init`（仅本地，不加远端）→ 补 `.gitignore` 4 条：`评论模拟数据/`、`*.pdf`、`*.log`、`_smoke_judge.py`（临时调试脚本，按 AGENTS.md 五.9 实验后清理原则，不入库）。
- 首次提交前按 §15.3 基线清单核查；提示词 v1~v4 全部入库（版本回滚依赖）。

**DEBT-02/03 文档收口（仅改文档）**

- README：重写「项目限制」「功能清单」，按 AI-005 区分已实现/部分实现/未实现。
- progress.md：补 DEV-21~25 事实条目（只引用 09 报告与既有记录，不新造数字）；decision-log 追加本轮决策。

**DEBT-04 测试入口（1 行配置）**

- 根因（已确认）：9 个测试文件 `from tests.conftest import make_settings`，`uv run pytest` 可执行入口不把项目根加入 sys.path → ModuleNotFoundError。
- 修复：`pyproject.toml` `[tool.pytest.ini_options]` 加 `pythonpath = ["."]`（pytest ≥ 7.0 内置能力，**无新依赖**；当前 pytest>=8.0 已满足）。
- 备选对比：给 tests/ 加 `__init__.py`（改动面更大，涉及包语义）或文档只写 `python -m pytest`（治标）→ 均不如一行配置，选 pythonpath。

### 11.3 与现有架构的融合

- **产品架构零变化**：不新增/修改任何 src/liveinsight 模块、REST 端点、页面、数据库表、中间件；Map-Reduce 链路、证据校验、覆盖声明、报告渲染全部不动。
- **AI 链路唯一变化点**：提示词文本版本（v3→v4），经既有 PromptRegistry 契约进入 Pipeline；失败分类、重试策略、Schema 校验流程不变。
- **交互与状态**：无用户可见交互变化；唯一"状态"变化是注册表 active 指针（一个字段），切换/回滚都只改它。
- **评估侧**：全部在 `scripts/`（产品包之外的独立脚本），不进 src/，不进 API。

### 11.4 技术选型说明（无新引入）

| 决策点 | 采纳 | 备选 | 理由 |
|---|---|---|---|
| EVAL-007 脚本形态 | 新脚本 `import eval_judge` 复用函数 | 抽公共"评估框架"包 | 复用 3 个函数够用；抽框架属过度设计（AGENTS 五.2 不过度设计） |
| QA 评估输入 | eval_real_llm.py 真实输出（qa_answers 已含全字段） | 直接在产品 DB 里跑 QA 取结果 | 脚本路径与 DEV-23/24/25 一致、可复现；不污染产品库 |
| v4 实验期状态 | registry status="deprecated"（登记未激活） | 新增 status="experimental" 枚举 | 不改注册表数据结构与契约测试；AGENTS 九.2 只定义 active/deprecated 两态 |
| DEBT-04 修复 | pyproject `pythonpath=["."]` | tests/__init__.py；只改文档 | 一行、无新依赖、双命令等效 |
| Git | 本地仓库 | 推送远端 | Q1 已确认仅本地 |

### 11.5 影响分析

| 维度 | 影响 | 说明 |
|---|---|---|
| 现有功能 / 页面 | 无 | 零改动 |
| API 接口 | 无 | 无签名/行为变化 |
| 数据与历史数据 | 无 | 无 schema 迁移；历史 run/快照/报告不动；新增的只有 data/ 下评估 JSON（append-only） |
| 权限与安全 | 无 | 中间件、令牌、脱敏不动；v4 文件照常过密钥泄露检测 |
| 依赖 | 无新增 | pythonpath 为 pytest 内置能力；脚本复用 httpx（dev 依赖已有） |
| AI 链路 | 低 | 仅提示词文本变版本；若 v4 门槛不达标，active 保持 v3，产品行为完全不变 |
| 性能 | 无 | 产品运行性能不变；评估脚本长时运行属离线任务（见 D1） |
| 成本 | 低 | A/B 评估 ≈ ¥0.3~0.5 + EVAL-007 视 D1 规模（¥0.2~1），以账单实测为准 |

## 12. 预计修改范围清单

| # | 文件 | 操作 | 对应事项 |
|---|---|---|---|
| 1 | `.gitignore` | 修改（+4 条规则） | DEBT-01 |
| 2 | `pyproject.toml` | 修改（+1 行 pythonpath） | DEBT-04 |
| 3 | `prompts/theme_map.v4.md` | 新增 | AI-02 |
| 4 | `prompts/theme_merge.v4.md` | 新增 | AI-02 |
| 5 | `prompts/registry.yaml` | 修改（+2 条目；门槛后切指针） | AI-02 |
| 6 | `scripts/eval_qa_support.py` | 新增 | AI-01 |
| 7 | `tests/unit/test_eval_qa_support.py` | 新增（评分纯函数 + fail-closed + AST 防硬编码） | AI-01 |
| 8 | `docs/09-evaluation-report.md` | 修改（口径标注 + 基线固化 + EVAL-007 行） | AI-01/02/03 |
| 9 | `README.md` | 修改（限制/功能清单章节） | DEBT-02 |
| 10 | `docs/progress.md`、`docs/decision-log.md` | 修改（补档 + 追加决策） | DEBT-03 |
| 11 | `data/eval_qa_support_*.json` 等评估产出 | 新增（append-only，不入库） | AI-01/02 |
| 12 | `_smoke_judge.py` | 删除或移出工作区（临时调试脚本，AGENTS 五.9） | DEBT-01 顺手 |

**明确不改**：`src/liveinsight/**` 全部业务代码、`tests/` 既有用例断言、数据库、API、模板。

## 13. 分阶段任务清单与测试计划

| 阶段 | 任务 | 依赖 | 验收（对应 §8） | 测试方式 |
|---|---|---|---|---|
| T1 | DEBT-01：git init + .gitignore 补规则 + 清理 _smoke_judge.py + **基线快照首提**（含 §15.3 基线清单留档） | 无 | §8.4.1 | `git status` 核查敏感文件未跟踪；`git ls-files` 核对提示词 v1~v4 在库 |
| T2 | DEBT-04：pyproject 加 `pythonpath=["."]` | 无（可与 T1 并行） | §8.4.4、§8.4.5 | `uv run pytest` 与 `uv run python -m pytest` 双命令各跑一次，均 571+ 全绿、用例数一致 |
| T3 | AI-02a：撰写 theme_map.v4 / theme_merge.v4 + registry 新增 2 条目（deprecated） | T1（版本底座） | §8.2.1、§8.2.6 | 注册表契约测试 + 模板契约测试全过；断言 v3 文件 sha256 未变 |
| T4 | AI-02b：v3/v4 同口径 A/B 评估（eval_004 + eval_judge 各跑两组，显式 version 加载） | T3 | §8.2.2、§8.2.3 | 对比 JSON 留档；四指标门槛判定表写入 09 报告 |
| T5 | AI-02c：门槛达标 → active 切 v4、v3 转 deprecated；跑黄金集门禁 | T4 达标 | §8.2.4、§8.2.5 | `scripts/eval_golden.py` 4 场景 + 新建分析运行记录 prompt_version=4 断言 |
| T6 | AI-01：eval_qa_support.py + 单测 + 执行评估（规模按 D1） | T1、T2；建议在 T4 后（避免模型限流冲突） | §8.1.1~8.1.6 | 新脚本单测先红后绿；执行产出 JSON；失败案例留档核查 |
| T7 | AI-03 + DEBT-02/03：09 报告口径统一与基线固化、README、progress/decision-log | T4/T5/T6 完成（数字齐了再写） | §8.3.1、§8.3.2、§8.4.2、§8.4.3 | 文档一致性人工核对：09 报告数字 = 评估 JSON 汇总字段（逐项抽查） |
| T8 | 全量回归 + 收尾 | T1~T7 | 全部门槛 | 双命令全量回归 + 黄金集门禁 + 更新 10 号复盘 + 面试难点记录（如有） |

**门槛判定规则（T4/T5 之间）**：EVAL-005 < 15%、EVAL-003 ≥ 94%、EVAL-002 = 100%、EVAL-004 ≥ v3 同口径值——**四条全过**才执行 T5；任一不过 → 跳过 T5，v4 记实验版，结果与差距写 09 报告（§8.2.3）。

## 14. 主要风险、待确认决策与回滚方案

### 14.1 风险

| 风险 | 可能性 | 影响 | 缓解 |
|---|---|---|---|
| v4 门槛不达标（幻觉没降或副作用） | 中 | 无产品影响（active 保持 v3） | A/B 结果照实记录；失败案例进入 09 报告；必要时留 v5 |
| DashScope 429 限流打断长评估 | 中 | 评估中断 | 复用 checkpoint 断点续跑 + 冷却重试；T4/T6 错峰执行 |
| Judge 同源偏差（裁判与被测同为 qwen3.7-plus） | 中 | EVAL-007 数值可信度 | 沿用 DEV-25 已校准 Kappa=0.857/1.0 的 Judge 口径；报告中显式声明该限制 |
| 评估脚本再次出现"假数据"类错误 | 低 | 指标失真 | AST 防硬编码门禁测试 + fail-closed 校验（§8.1.2） |
| 首次提交把敏感/大文件带进 Git | 低 | 数据泄露/仓库膨胀 | T1 先核查 .gitignore 再提交；PDF/模拟数据/日志已排除 |

### 14.2 待确认决策（本轮新增，原 Q1~Q6 已确认）

| # | 决策 | 建议 | 说明 |
|---|---|---|---|
| D1 | **EVAL-007 规模修正**：全量 100 题逐题跑 QA ≈ 600 次模型调用、串行约 4.5 小时（DEV-23 实测单题 163s）、约 ¥1。初版规格"< ¥0.3"只算了 token 漏了时间成本，现更正 | **每品类抽 4 题共 20 题**全量 5000 条数据跑 QA（≈ 1.5 小时含冷却、≈ ¥0.2，带 checkpoint），建立首轮基线；100 题全量留待下轮或夜间挂机跑 | **2026-12-08 执行中修订（产品负责人确认）**：先前 D1 选"全量 100 题"，实跑遭遇上游瞬时拒绝致大面积失败（46/52 失败，见错题本），改回抽样 20 题口径建立首轮基线；抽样题按 theme_tag 分层轮转选取并在报告披露抽样口径；100 题全量留下轮或夜间挂机 |
| D2 | `_smoke_judge.py`（根目录临时调试脚本）删除还是移入 backup/？ | 删除（Git 首提前，历史无价值且属 AGENTS 五.9 禁留类） | 小事，但影响首次提交内容 |

### 14.3 开发前基线与稳定版本（T1 时固化）

| 类别 | 基线值 | 留档方式 |
|---|---|---|
| 稳定版本 | 当前工作区全量状态 | **Git 首次提交**（T1，一切回滚的底座） |
| 测试 | 571 passed（2026-12-08，`python -m pytest`，69.7s） | progress.md + 本规格 |
| AI 效果 | EVAL-001 100%、EVAL-002 100%、EVAL-003 94%、EVAL-005 14.76%、EVAL-004（v3 口径见 eval_004_report_20261208_152039.json）、EVAL-006 100%、EVAL-008/009/010 见 09 报告 | data/ 既有 JSON + 09 报告（Git 不入库但本地留存） |
| 提示词 | v3 sha256：theme_map `512510c3…891c2`、theme_merge `a52ab574…42ae82` | registry.yaml（入库） |
| 性能/成本 | Map 30.8s/块、Reduce 84~122s、¥0.013/5000 条 | 09 报告 |

### 14.4 回滚方案

| 变更 | 回滚方式 | 验证 |
|---|---|---|
| 提示词 v4 → v3 | 只把 registry active 指针改回 v3（一分钟、零代码） | 新建运行记录 prompt_version=3 |
| Git 提交的任何文件 | `git revert <commit>` 或检出稳定提交 | 双命令全量回归 |
| 评估结论 | 评估 JSON append-only 不覆盖；09 报告改动有 Git 历史 | diff 核对 |
| DEBT-04 配置 | 删除一行 pythonpath 即恢复原状 | `python -m pytest` 仍全绿 |

## 15. 变更记录

| 日期 | 变更 |
|---|---|
| 2026-12-08 | 初始增量规格：AI-01/02/03 + DEBT-01~04；吸收原 DEV-26 计划（提示词升级 + 黄金集重跑）；对应迭代事项编号见 §0.1 |
| 2026-12-08 | 追加 §11~§14 增量技术方案（只读代码检查结论、修改范围、T1~T8 任务清单、风险与回滚）；修正 §7.2 EVAL-007 成本估算（补时间成本，新增决策 D1）；新增决策 D2 |
