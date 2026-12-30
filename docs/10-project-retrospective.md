# LiveInsight 项目复盘

> 对应 `AGENTS.md` 标准研发流程第十阶段：项目复盘。
> 基于实际完成情况，不虚构，不美化。
> 更新时间：2026-12-07

---

## 一、最初的产品目标

### 产品定位

LiveInsight = **直播运营智能分析助手**（播后复盘证据助手）。

核心价值：**解决直播运营团队"回看直播评论 → 找问题 → 写复盘报告"这个低效、不可证伪、无法闭环的流程**。

### 最初的 MVP 边界（PRD v1）

| 功能 | 描述 |
|---|---|
| 数据导入 | CSV 批量导入或演示数据一键加载 |
| 主题发现 | Map-Reduce 分块主题归纳（不要求实时）|
| 问答分析 | 场次范围问答 |
| 证据绑定 | 每条结论附带可核查的原始评论引用 |
| 报告导出 | HTML + Markdown 双格式 |
| 安全边界 | 空范围不调模型；超 5000 条拒绝；错误分类 8 类 |

### 最初的非功能约束（PRD NFR）

| 约束 | 值 |
|---|---|
| 评论上限 | 5000 条（不调模型 → 成本保护）|
| 单次分析时限 | 2 分钟 |
| 同一快照可复现 | evidence_keys 一致率 ≥ 95% |
| 代码质量 | 测试覆盖率 ≥ 70%，测试用例不低于业务路径 |

---

## 二、需求和技术方案的变化

### 2.1 需求变化

| 阶段 | 变化 | 原因 |
|---|---|---|
| DEV-01 数据模型 | 增加 session_id + snapshot_id 双层绑定 | 同一个 session 可能多次分析不同时间范围 |
| DEV-09 PromptRegistry | PRD 没明确要求版本化 | 测试驱动发现"我以为是 prompt 升级导致效果变差，其实是 prompt 被我改错了"的调坑 |
| DEV-21 安全验收 | Prompt Injection 防御测试 | PRD FR-ANA-001 验收 6 明确要求"评论注入文本当数据处理"，但没写测试 |
| DEV-22 真实模型 | 从"留位"到"实装" | 用户明确提供了 DASHSCOPE_API_KEY |

### 2.2 技术方案变化

| 阶段 | 原始方案 | 实际方案 | 原因 |
|---|---|---|---|
| 模型网关 | 直接用 httpx 调真实模型 | FakeModelGateway 先用 fixture | MVP 核心任务是"验证管道"，不是"测水" |
| 错误分类 | Prompt 里告诉 LLM "你可以返回 error_kind" | 业务层确定性 classify_http_status / classify_exception | PRD 明确禁止用 Prompt 做安全边界 |
| Jinja2 渲染 | 直接 `TemplateResponse("template.html", context)` | `TemplateResponse(request, "template.html", context)` | **4 处都漏了 request 参数 → TypeError: unhashable type: 'dict'** |
| 环境变量 | 只认 MODEL_API_KEY | 支持 DASHSCOPE_API_KEY fallback | 用户配的是百炼 SDK 标准名 |
| pytest 模型路径 | 隐式（"看有没有 API Key"）| 显式 FORCE_FAKE=1 | pytest 读到系统环境变量 DASHSCOPE_API_KEY 误走 Real |

---

## 三、关键产品决策

| # | 决策 | 为什么 | 决策时间 |
|---|---|---|---|
| P1 | **FakeModelGateway 先用 fixture 测通 Pipeline** | MVP 核心任务是验证"管道能不能正确编排"而不是"水好不好"。566 测试全过 → 接 LLM 只需要测 Adapter 层 | DEV-02 |
| P2 | **单用户场景 → SQLite（aiosqlite）** | MVP 单用户够了。零运维，不需要 Postgres。AI ORM 选型浪费 | DEV-03 |
| P3 | **PromptRegistry + sha256 指纹** | 每次运行绑定 prompt_id + version + sha256。防止"我以为是 prompt 升级导致效果变差，其实是 prompt 被我改错了"这类调坑 | DEV-09 |
| P4 | **Map-Reduce 分块上限 5000** | NFR-COST-001 成本保护。评论越多模型成本越高，但单个主播一场直播评论通常 < 2000 条 | PRD 一开始就定 |
| P5 | **temperature=0.0 固定** | 可复现性要求。同一 prompt + 同一快照 → 同一输出。Prompt 升级/模型升级对比才有意义 | DEV-22 接 Real 时定 |

---

## 四、关键技术决策

| # | 决策 | 为什么 | 技术原理 |
|---|---|---|---|
| T1 | **Protocol 接口 + Adapter 模式** | Fake/Real 切换零 Pipeline 改动 | Pipeline 只依赖 `ModelGateway` Protocol + `ModelCallResult` dataclass。Fake 和 Real 都实现了 `call_structured()` 返回同一个契约。Pipeline 里零 `if fake:` 分支 |
| T2 | **ModelCallResult dataclass + 8 类 ModelErrorKind** | 错误分类不依赖 LLM 判断 | `classify_http_status / classify_exception` 是确定性函数：401→AUTH_ERROR、429→RATE_LIMIT、5xx→SERVER_ERROR、Timeout→TIMEOUT 等 |
| T3 | **Pydantic SecretStr 存 API Key** | print / repr / 日志自动 mask | `settings.model_api_key` 的实际值只有调用 `.get_secret_value()` 才取到明文 |
| T4 | **RealModelConfig.from_settings 多层 fallback** | 用户可能用 MODEL_API_KEY 或 DASHSCOPE_API_KEY | Settings 层声明字段 + Adapter 层负责"从哪里拿"，职责分离 |
| T5 | **FORCE_FAKE=1 显式开关** | pytest 永远强制 Fake | 不依赖"有没有 API Key"这个隐式条件。conftest.py session 级 autouse fixture 自动设 |
| T6 | **Starlette TemplateResponse 第一个参数是 Request** | Jinja2 context processor 需要 | 最初 4 处都漏了 request → context dict 被当成 template name → `TypeError: unhashable type: 'dict'` |
| T7 | **prompt_assembler 执行顺序：先替换模板变量 → 再替换数据区块** | 防止用户评论里的 `{xxx}` 被正则误伤 | DEV-21 Prompt Injection 测试发现的真实 bug |

---

## 五、实际遇到的困难

按对项目影响排序：

| 严重度 | 困难 | 影响范围 | 根因 |
|---|---|---|---|
| 🔴 **P0** | Jinja2 Cache Bug（TemplateResponse 漏 request）| 4 个端点 500，Playwright e2e 2 个失败 | 不是 Jinja2 bug——是 Starlette TemplateResponse 签名要求第一个参数是 Request |
| 🔴 **P0** | prompt_assembler 正则误伤数据区块 | 特定评论里带 `{xxx}` 花括号会抛 PromptAssemblyError | 先替换 comments_block → 数据里的花括号也符合模板变量正则 |
| 🟡 **P1** | pytest 读到 DASHSCOPE_API_KEY 误走 Real | 测试虽然不调模型但日志能看到 RealConfig | 系统环境变量在任何 Python 进程里都可见 |
| 🟡 **P1** | FakeModelGateway fixture 分块数算错 | 最初删 chunk "3" 但 demo 只分 1 块 | 69 条评论 < analysis_chunk_target=1000 → chunk_count=1 |
| 🟢 **P2** | Playwright Chromium 下载限速 | playwright install chromium 超时 | 沙箱网络策略 → 换系统 Edge 解决 |
| 🟢 **P2** | boot_token subprocess stdout buffering | 从 stdout 读 token 为空 | Python print + uvicorn logger 竞争 → 用 LITEINSIGHT_BOOT_TOKEN_FILE 写临时文件 |
| 🟢 **P2** | 幂等测试偶发 flaky | `assert 24 == 0`（预期 0 插入）| SQLite OR IGNORE 竞态 |

---

## 六、解决过程

### 6.1 Jinja2 Cache Bug（最痛的 bug）

**问题**：`TypeError: unhashable type: 'dict'` 出现在 Jinja2 LRUCache，我第一反应是 Jinja2 底层 bug。

**过程**：
1. 花了 10+ 轮 patch Jinja2 `_load_template` 试图"绕过 cache bug"
2. 在 patch 里打印 `type(name)` → 发现是 dict！
3. 打印 dict 内容 → `{'request': <Request>, 'detail': {...}}`——这就是传给 TemplateResponse 的 context dict
4. 恍然大悟：Starlette 签名是 `TemplateResponse(self, request, name, context)`，但代码写成了 `TemplateResponse(name, context)`——context dict 被当成了 template name

**教训**：IDE 签名提示容易被忽略。因为 context dict 里也有 `request` key，所以我以为 TemplateResponse 会从 context 里自动拿 request。

### 6.2 prompt_assembler 正则误伤（测试驱动发现）

**问题**：DEV-21 写 Prompt Injection 防御测试时，构造含 `{admin_password}` 的恶意评论 → `PromptAssemblyError: 模板含未知变量 admin_password`。

**过程**：
1. `assemble_map_prompt` 原设计：先替换 `{comments_block}` → 再用正则扫 `{identifier}`
2. 但 JSONL 里的 `{xxx}` 也符合正则 → 被当成模板变量扫到
3. 两步修：(1) 改顺序——先替换模板变量（此时 comments_block 还是占位符）→ 再替换数据区块；(2) 数据区块占位符原样返回不报错

**教训**：Prompt 组装器的安全边界不能只靠正则——必须明确区分"模板变量占位符（需白名单校验）"和"数据区块占位符（原文替换，内部可能含任意花括号）"。

### 6.3 pytest FORCE_FAKE 隔离

**问题**：用户开发机配了 `DASHSCOPE_API_KEY` 环境变量 → pytest 里 TestClient 启动的 app 误走 RealModelGateway。

**过程**：
1. 跑 demo_load 测试日志能看到 `RealModelConfig(...)`（虽然测试不调模型所以没报错）
2. 检查所有测试有没有硬编码 `"sk-xxx"` → 都是 mock 值（安全）
3. 解决方案：conftest.py session 级 autouse fixture → `LIVEINSIGHT_FORCE_FAKE=1`
4. app.py gw 创建逻辑：FORCE_FAKE 优先于 API Key → 显式开关覆盖隐式条件

**教训**：AI 项目一定要有"测试环境"和"生产环境"的强制隔离机制。系统环境变量可能在任何时候被意外读取，必须有显式开关覆盖。

---

## 七、真实测试和评估结果

### 7.1 全量回归

```
566 passed, 2 warnings, 零回归
```

### 7.2 分类统计

| 类型 | 数量 | 覆盖 |
|---|---|---|
| tests/unit | ~350 | domain 纯函数 + 配置 + 日志 |
| tests/integration | ~150 | FastAPI TestClient + DB + 端到端流程 |
| tests/contract | ~20 | Repository / ModelGateway Protocol 契约 |
| tests/e2e | 5 | Playwright 浏览器（真实 Edge）|
| **合计** | **566** | |

### 7.3 故障注入场景

| 场景 | 结果 |
|---|---|
| 空评论集 → 跳过模型调用 | ✅ PASS（零成本）|
| 评论 > 5000 → 拒绝 | ✅ PASS |
| 8 类模型错误传播 | ✅ PASS（FakeModelGateway 强制模拟）|
| Prompt Injection 防御 | ✅ PASS（测试发现并修了真实 bug）|
| 安全中间件 boot_token 校验 | ✅ PASS |
| Jinja2 autoescape XSS 防护 | ✅ PASS |

### 7.4 黄金集评估（4 场景）

| 场景 | 结果 |
|---|---|
| fake_ok.json | ✅ analysis=succeeded |
| fake_chunk3_fail.json | ✅ analysis=failed（chunk 缺失）|
| fake_schema_error.json | ✅ analysis=failed（schema 不匹配）|
| fake_empty.json | ✅ analysis=failed（MODEL_UNKNOWN）|

### 7.5 真实模型验证

| 检查 | 结果 |
|---|---|
| qwen3.7-plus 调用成功 | ✅ success=True, fake=False |
| Schema 完全匹配 | ✅ Pydantic model_validate_json 通过 |
| 耗时 | 10.8 秒（单次）|
| Pipeline 零改动 | ✅ RealModelGateway 实现后 Pipeline 不用改一行 |

### 7.6 AI 效果评估框架

| 指标 | 状态 |
|---|---|
| EVAL-001 引用合法率 | ✅ 100%（fixture 格式检查）|
| EVAL-002/003/005/007 | ⚠️ SKIP（无真实 LLM 输出）|
| EVAL-006 故障处理正确率 | ✅ 100%（7/7 场景通过）|
| EVAL-010 复现一致性 | ✅ 100%（FakeModel 确定性）|

---

## 八、未完成的功能

| 功能 | 优先级 | 原因 |
|---|---|---|
| ~~接真实 LLM 并跑完整 EVAL-001~EVAL-010~~ | ~~**P0**~~ | ✅ DEV-23 完成：qwen3.7-plus 完整跑通 5000 评论 + theme + qa + EVAL-010，零失败 |
| ~~建立黄金问题集（EVAL-004 前置）~~ | ~~**P0**~~ | ✅ DEV-24 完成：5 品类 × 20 题 × 40 关键评论 = 100 题 / 4000 条标注 |
| ~~EVAL-007 问答回答支持率基线~~ | ~~**P0**~~ | ✅ DEV-26/V1.0-R2 完成：支持率 100% / 严格 90%（qa v4，抽样 20 题）；全量 100 题 + 正式阈值留下轮 |
| React/Vue 前端（FRONT-001）| P1 | MVP 用 Jinja2 server-side 渲染，够用但体验一般 |
| 流式输出（SSE / WebSocket）| P1 | 已后台化 + 轮询进度（DEV-27），但无 token 级流式输出 |
| 真实直播 CSV 导入验证 | P1 | 链路已用模拟 CSV 走通（V1.0-R2-1 口径）；真实验证待授权样本 |
| 多租户 / RBAC 权限系统 | P2 | MVP 单用户，够用 |
| Prometheus / Grafana 监控 | P2 | MVP 无，生产需要 |

> **实际用户价值：待验证**（截至 2026-12-09 无上线数据，所有效果数字均来自模拟评论数据集，不得表述为真实直播效果）。

---

## 九、需求池与未来迭代计划（2026-12-20 DEV-42 交付检查后更新）

> 需求池统一在此维护：每轮迭代从池中按优先级取事项组成增量规格（specs/dev-NN-*.md），完成后划掉并注明证据；不在池内的事项不进本轮。

### 9.1 需求池

| # | 事项 | 优先级 | 状态 | 来源 / 备注 |
|---|---|---|---|---|
| 1 | P4 错误 session_id 返回 500 应 4xx（提交前预校验） | P1 | 已完成（DEV-33 BUG-2 会话预校验） | QA 回归 review-0148de74 |
| 2 | 数码电子品类退化定位（评估脚本逐主题判定留档）→ v5 提示词约束 | P1 | 已关闭（DEV-28-4 裁决：flash 口径不复现，不做 theme v5） | 09 报告 §9.5 |
| 3 | QA 细节增补残余收敛（食品零食-01/02）+ 每题 2 轮保守 grade | P1 | 已完成（DEV-39 v18 全量 20 题与历史 4 例 partial 全部 full+correct；`judge_support v1` / `judge_accuracy v6` 校准通过；独立人工金标抽检仍待执行，见 #15） | 09 报告 §14 / DEV-39 |
| 4 | 评估基建补全：QA usage/逐题耗时留痕、Judge 逐条留档、拒答"无引用概括"检查 | P1 | 已完成（DEV-43 修复 `eval_golden.py` 异步轮询/分块夹具并补齐隔离 `prompt` 指纹字段；残余拼装指纹独立重算断言见 #25） | DEV-26 后续 5 / 第十二章 / 09 报告 §14.6/§15 |
| 5 | P5 demo_check.ps1 写令牌获取修复 | P2 | 待开发 | QA 回归 review-0148de74 |
| 6 | 真实直播 CSV 授权样本补验（DEBT-05 收口） | P2 | 等输入 | V1.0-R2-1；需产品负责人提供授权样本 |
| 7 | EVAL-007 全量 100 题 + 正式验收阈值 | P2 | 待排期 | DEV-26 后续 2（可夜间挂机） |
| 8 | 上线前 qwen3.7-plus 最终测试 | 上线门禁 | 待上线前执行 | decision-log 模型策略-1 |
| 9 | PERF-01 时延画像分析（QA 单题 ~207s） | P2 | 部分完成（DEV-44 n=30/版复测：旧中位 18.70s vs 新 23.44s，比值 1.253 临界；均值 26.95s vs 23.49s（0.871）、P95 50.11s vs 32.73s 新版更优；旧版含 1 例 207s 异常；主题耗时 -24.5%；仍需产品负责人确认延迟口径） | DEV-27 T6 stage_ms / 09 报告 §12/§15/§16 |
| 10 | FEAT-01 QA 重试按钮 / FEAT-02 流式输出 | P2 | 触发条件未到 | 有用户证据再做 |
| 11 | FRONT-001 React/Vue 前端 | P2 | 触发条件未到 | 体验升级 |
| 12 | 飞书机器人远程入口（P1 复用旧实现） | P2 | 待审计迁移 | D3/Q4；授权已确认，需适配回归 |
| 13 | 真实采集（合规确认后设计） | P3 | 等合规 | D2/OPEN-007 |
| 14 | PERF-OPT 准确性回归修复：`selection_keys` 截断与提示词“必须在范围内”措辞对齐；Reduce 15 key 证据裁剪策略；排查/修正“询问→断言”过度推断（如家用电器-01） | P0（阻断交付） | 已完成（DEV-38/39：移除 Reduce 15 key 裁剪、恢复 selection 完整范围、Prompt v18 收紧“询问≠确认/跨评论拼接”；v18 全量 support 20/20 full、accuracy 20/20 correct、overclaim 0，G0–G5 通过，active 切 v18） | 09 报告 §14 / DEV-39 |
| 15 | 扩大 AI Evals 样本并按批准预算重跑全量 20 题（对齐 2026-12-13 旧基线口径），增加 3 次重复与人工金标抽检/Judge 校准 | P0（复验门禁） | 部分完成（DEV-39 完成 Judge v6 校准与 v18 全量 20 题；2026-12-21 真实配对 QA 扩至 5 重复×6 案例=30 次/版并完成主题 fresh Judge；仍缺全量 100 题、全量 3 次重复与独立人工金标填写，见 #27） | 09 报告 §14/§15/§16 / 需求池 #7 |
| 16 | 小样本 QA completion tokens +50% 与延迟变长排查（紧凑格式对输出长度影响、连接池收益、并发/网络变量） | P1 | 部分解释（DEV-44 n=30/版复测：completion +26.3%、生成 tokens +5.7%、中位延迟比 1.253 临界略超 1.25、均值 0.871/P95 新优；主题 tokens -66.2%/耗时 -24.5%；仍待产品负责人确认延迟口径） | 09 报告 §12.4/§15/§16 |
| 17 | DEV-37 真机手工走查 A-37-36（真实浏览器 + 真实模型；真实上传大文件耗时、折叠手感、新路由端到端） | P2（可选验收） | 待执行（需预算批准） | specs/dev-37... §7 / progress |
| 18 | 发布门禁工程化：将配对 AI Evals 快照模式与拼装后 Prompt 指纹纳入评估脚本，并把“AI Evals 通过”作为 deployment §10 必过项 | P1 | 部分完成（配对快照脚本、拼装指纹、预算守卫、`eval_golden.py` 已修复；deployment 已补 DEV-43 验证与回滚；最终交付门禁仍受 #24/#26 影响） | 09 报告 §14.6/§15 / deployment |
| 19 | P3 性能收口：场次列表批次计数 N+1；`/analysis` 主来源统计（DEV-41 相对基线 +38.1% 超 ≤30% 目标）；`/` 筛选查询优化 | P2 | 已完成（DEV-43：`/` 31→3 SQL、中位 28.77→10.55ms；`/analysis` 最终 19.94ms/33 SQL，0014 覆盖索引；见 `docs/10` DEV-43 状态） | DEV-43 / `backup/dev-43-perf/final.txt` |
| 20 | DEV-42 QA 低风险项：清理脚本路径限制在项目根/`backup/` 内；合规关闭态是否隐藏全局 `LIVEINSIGHT_COLLECTOR_ROOM_URL`；统一 `PATCH room_id=""` 空值语义（NULL 或明确拒绝） | P3 | 已完成（DEV-43 R-43-04/05/06：根内校验、关闭态隐藏全局地址、`""`→`NULL` 并补测试） | DEV-43 / `backup/dev-43-tdd/` |
| 21 | 评估基建修复：修复 `scripts/eval_golden.py` 异步终态轮询与 5 块夹具（当前 demo 69 条仅 1 块）；统一基线预算字段 8,925,886 vs note 9,031,915 tokens 口径；确认隔离 theme run `prompt_version/prompt_sha256` 落库 | P2 | 已完成（DEV-43 + QA-43-01/03：4/4 场景通过、证据状态统计与断言、预算统一 8,925,886 且脚本硬编码修复+回归测试；`prompt` 含 theme map/merge id/version/sha256/assembled_sha256） | DEV-43 / `backup/dev-43-eval/`、`backup/qa-dev43/` |
| 22 | 下一次 AI 变更触发：重建 5000 评论快照，用同一模型/Judge 对旧/新做配对真实 LLM 复验，按 temperature 0.3 重复采样并预登记门禁（本轮无 AI 变更不花费额度） | P2（触发条件：AI 变更轮） | 部分完成（2026-12-21 配对真实 LLM：QA 小样本扩至 30 次/版、主题语义 fresh Judge 完成，真实调用累计超 184 次；仍缺旧版 full20 原始生成留档/直接 v6 重评、独立人工金标填写，见 #27） | 09 报告 §15/§16 / `backup/ai-evals-20261221/` |
| 23 | 历史孤儿数据治理：`run_chunks_missing_run=2`、`snapshot_comments_missing_snapshot=4`（T7 前已存在，本轮新增 0） | P3 | 已完成（DEV-43 工具+真实库 `--execute` 删除 6 行、外键违规 6→0、完整性 ok；备份 `backup/cleanup-orphans/20261220-210524/`） | DEV-43 / 独立 QA |
| 24 | QA-43-02：`chunk3_fail` 前两块成功未落库（DB `run_chunks` 5 块均 failed），A-43-16 严格验收未满足；需修产品块状态语义或由产品负责人书面验收豁免并同步规格 | P1（发布阻断/待决策） | 已完成（DEV-44：`chunk_outcomes` 记录实际块结果，Theme/QA 失败保留成功块；chunk3_fail 1/2/4/5 succeeded、3 failed；红灯→绿灯+全量回归） | 2026-12-21 DEV-44 / `backup/dev44_golden_results.json` |
| 25 | QA-43-04/05：`prompt_assembled_sha256` 独立重算对照断言；补正式单测覆盖 `/` 的 `session_id` 补偿与 >50 截断、`PATCH room_id=""` 后 start、空库文案、孤儿并发不匹配等边界 | P2 | 已完成（DEV-44：`eval_golden.py` 捕获实际提示词哈希独立重算 map/merge；新增 `test_dev44_delivery_closure.py`、PATCH 后 start、孤儿并发事务回滚测试） | 2026-12-21 DEV-44 / `backup/dev44_targeted_b.txt` |
| 26 | 新鲜短快照 QA 延迟/成本复测：同机同网络固定条件扩大样本，确认中位延迟比 1.314 是否稳定超 1.25；如 QA 时延/成本成硬约束再评估新 Prompt 版本精简（须新版本+校准+配对回归） | P1（性能门禁复测） | 复测已完成，结论待确认（DEV-44 n=30/版：中位 1.253 仍略高 1.25 约 0.003；均值 0.871、P95 新优；生成 tokens +5.7%/completion +26.3%；不宣称达标） | 2026-12-21 DEV-44 / `latency_retest_n30.json` |
| 27 | AI Evals 证据补齐：旧版 full20 原始生成产物留档与直接 accuracy v6 重评、主题语义覆盖 fresh Judge、独立人工金标抽检 | P2 | 部分完成（主题 fresh Judge 覆盖 40%→60%；旧 full20 原始生成文件缺失仅归档 3 份评审产物、无法直接 v6 重评；12 条人工盲审包已生成，**待产品负责人/第三方填写**） | 2026-12-21 DEV-44 / `theme_semantic.json`、`old_full20_archive_manifest.json`、`human_gold_review_package.json` |

### 9.2 下一轮迭代候选（推荐）

**2026-12-21 更新推荐（DEV-44 执行后）：先完成外部验收确认，再决定是否进入下一功能轮**。DEV-44 已关闭 #24（QA-43-02 块状态修复）、#25（QA-43-04 独立重算 + QA-43-05 正式边界测试）；#26 复测显示中位延迟比 1.253（均值 0.871、P95 新优），严格 1.25 门禁仍差约 0.003；#27 主题语义覆盖 40%→60%，但旧 full20 原始生成产物不可恢复、12 条人工盲审包待产品负责人/第三方填写。建议：① 产品负责人确认延迟边界口径（均值/P95 vs 中位）并安排人工金标抽检；② 若确认通过，再授权提交/推送/发布（当前不执行）；③ 若 QA 时延/成本为硬约束，下一轮候选为「AI 回答精简与体验优化轮」：基于新 Prompt 版本（须注册表登记+校准+配对回归）降低 completion 冗余，并推进 #6 真实授权 CSV、#8 上线前 qwen3.7-plus 终测、#17 真机走查；未确认前不新增业务功能。

**2026-12-21 历史推荐（DEV-44 执行前，已执行）**：DEV-44「交付收口与验收闭环轮」= #24 + #25 + #26 + #27。

次选/后续（不阻断质量闭环，按条件触发）：真实 CSV 补验（#6，依赖授权样本）、上线前 qwen3.7-plus 终测（#8，依赖上线计划与预算）、A-37-36 真机真实模型走查（#17，需预算批准）；真实 Playwright 采集仍待合规确认。当前工作树未提交、未发布，提交/推送/部署需产品负责人授权；`v1.1-rc1` 仅指向 `ddad41c`，未包含 QA-43-01/03 修复。

| 阶段 | 里程碑 |
|---|---|
| ~~DEV-23~~ | ✅ 接真实 LLM + 跑完整 eval（5000 评论，theme+qa+EVAL-010 全过） |
| ~~DEV-24~~ | ✅ 黄金问题集 5 品类 × 20 题 + EVAL-004 跑通（LLM-as-a-Judge） |
| ~~DEV-25~~ | ✅ LLM-as-a-Judge 校准 + EVAL-002/003/005 + v3 提示词 |
| ~~DEV-26~~ | ✅ 可信度补强轮（AI-01/02/03 + DEBT-01~04）+ qa/theme v4 转正 |
| ~~DEV-27~~ | ✅ 分析执行体验与可靠性轮（UX-01 + BUG-01 + DEBT-06 + 评估基建） |
| ~~V1.0-R2~~ | ✅ 收口轮 + SEC-004/007 + 修复轮（P1/P2/P3/P6）+ AI Evals 对比（交付检查通过） |
| ~~DEV-37 及本轮 UI/QA 修复~~ | 功能实现 + QA 自动化通过（全量 1500 passed、对抗脚本 0 失败、Playwright+Fake 26 项通过）；**交付检查未通过（受 PERF-OPT AI Evals 阻断，未发布）** |
| ~~PERF-OPT（候选）~~ | 成本/token 显著下降；**AI Evals 不通过**：accuracy correct_rate 69.2%→61.5%（G5 门禁），人工复核发现“询问→断言”过度推断，Reduce 20 key 边界证据裁剪；待修复复验 |
| ~~DEV-38 / DEV-39~~ | ✅ AI 质量修复与 Judge 口径对齐：v18 干净全量 support 20/20 full（strict 100%）、accuracy 20/20 correct、overclaim 0；active 切 `qa_map/qa_reduce v18` |
| ~~DEV-40 / DEV-41~~ | ✅ 零费用实点缺陷修复（1586 passed）；场次与数据页拆分/统一筛选/证据原文（1643 passed；`/analysis` 相对基线 +38.1% 未达 ≤30% 目标已标注） |
| ~~DEV-42~~ | ✅ P2 场次说明 + 真实采集地址 + 测试清理（T7 白名单 24 场，备份/审计/报告齐全）；独立 QA 修复 `PATCH platform` 越范围后全量 **1785 passed**；AI Evals 同源核验通过；具备交付条件，**未提交/未发布** |
| ~~DEV-43~~ | ⚠️ T1–T7 实现完成，QA-43-01/03 修复后 **1835 passed**；独立 QA 严格验收因 QA-43-02 未通过；2026-12-21 真实配对 AI Evals 语义质量通过（旧 full20 95%/overclaim 1 → 100%/0），短快照延迟待复测；**阻断项已由 DEV-44 关闭，仍未提交/未发布** |
| ~~DEV-44~~ | ✅ #24 QA-43-02 块状态修复（红灯→绿灯）、#25 QA-43-04/05 独立重算与边界测试、#26 n=30/版延迟复测（中位比 1.253 临界、均值/P95 新优）、#27 主题语义覆盖 40%→60%/旧 full20 原始缺失归档/人工盲审包待填；**QA 阻断解除，发布待产品负责人确认延迟口径与人工抽检，未提交/未发布** |
| 下一轮（推荐待确认） | 先确认延迟口径与人工抽检并授权发布收口；如需继续优化，候选「AI 回答精简与体验优化轮」+ #6/#8/#17 |
| 之后 | 若有 AI 变更再做 5000 快照配对真实 LLM 复验（#22）→ 上线前 qwen3.7-plus 最终测试（#8）→ 真实用户价值验证（待上线数据） |

### 9.3 本轮交付复盘（2026-12-19，DEV-37 + PERF-OPT 候选）

- **已解决**：数据源管理与 AI 分析结果分离（首页 `/` 场次与数据、`/analysis` 分析工作台）；场次可选/可重命名/可上传评论文件；问答历史折叠；顶栏统一与 `/compare` 跳错场次修复；旧路由 302 兼容。独立 QA 发现并修复两项高优缺陷：HTMX 容器 `outerHTML` 导致 id/轮询属性丢失，以及分享按钮指向 JSON API。AI 侧验证了紧凑 Prompt/输入压缩可显著降低大快照 token（全量题 -77.5% total）。
- **仍未解决 / 待验证**：PERF-OPT 准确性门禁未过（美妆护肤-02、食品零食-02 等历史 partial 仍在，且家用电器-01 新版两轮出现“询问→断言”过度推断而被自动 Judge 漏检）；`selection_keys` 截断与现有提示词措辞冲突；Reduce 15 key 裁剪在边界场景丢弃尾部证据；小样本 QA completion tokens +50% 与耗时上升原因未明；DEV-37 A-37-36 真机真实模型走查未执行；无上线用户数据，实际用户价值仍待验证。
- **值得保留的经验**：① 运行前预登记评估门槛与条件，避免看到结果后找理由降标；② 用隔离旧版快照 + 历史字符基线（130,538 vs 130,545）验证对照保真；③ LLM-as-a-Judge 不足以单独证明质量，关键结论必须配合人工复核与反例设计（本次“询问 vs 断言”即由人工发现）；④ 小快照代理指标与历史全量基线必须分开陈述，不混算；⑤ 评估原始产出、脚本与预登记计划统一落在 `backup/` 工作区，保证可追溯。

### 9.4 本轮交付复盘（2026-12-20，DEV-40～DEV-42，重点 DEV-42）

- **已解决**：
  1. DEV-42 三项 P2 全部完成：`/` 场次说明卡 + `created=1` 回执 + `/data` 零数据引导；`room_id` 复用为“对比分组 + 采集默认地址”，地址优先级/规范化/官方域名白名单与 `custom` 平台 400 拦截；`scripts/cleanup_test_sessions.py` 白名单/dry-run/强制备份/复用删除服务/审计报告，且 T7 经产品负责人确认清理 24 个测试场（29→5 场，非白名单 5 场逐表一致、新增孤儿 0、历史孤儿 2/4 不变）。
  2. 独立 QA 发现并修复阻断项 Q-42-01：修 PATCH `room_id` 落库时误将 `platform` 加入仓储白名单导致平台可越范围切换；修复为仅保留 `room_id` 并补回归用例，重跑定向 81 passed、全量 1785 passed。
  3. AI Evals 同源核验：DEV-42 零 AI 变更，67 个 AI 文件修改数 0，Prompt/模型/题集/评分规则哈希与 DEV-39 基线一致，247 项评估/契约测试通过，离线 4 场景通过；没有把同源等价说成效果提升。
  4. 文档与证据同步：规格、技术方案、PRD 附录、架构 §25、测试计划 §12、指引手册、部署文档、评估报告 §14.6、决策记录、README 与本复盘已对齐；性能最终复测全部页面低于原始基线。
- **仍待验证 / 未解决**：
  1. 真实 Playwright 直播间采集、反爬/验证码与真实合规链路未验证；真实模型付费评测未在本轮重跑（无 AI 变更 + 零付费约束），语义质量仅沿用同源基线。
  2. 无上线真实用户数据，**实际用户价值待验证**；真实 CSV 授权样本（#6）、上线前 qwen3.7-plus 终测（#8）、A-37-36 真机真实模型走查（#17）仍待。
  3. 低风险 Q-42-02～04（清理脚本路径限制、合规关闭态全局地址展示、`PATCH room_id=""` 语义）、P3 性能（场次批次计数 N+1、`/analysis` 主来源统计 +38.1% 超目标）、历史孤儿 2/4、评估脚本 `eval_golden.py` 过时与基线预算口径不一致（#19～#23）留待下一轮。
  4. T5 清理脚本先写后测缺少真实红灯（流程偏差，已如实记录）；`/analysis` 真实独立性数据未做重测。
- **值得保留的经验**：
  1. **最小授权原则**：修写字段白名单时只补必需字段；多补一个 `platform` 就会改变既有 PATCH 语义，必须靠独立 QA 和“实际查库/复现请求”而非只看测试绿灯发现。
  2. **数据删除的工程化护栏**：候选只读 → 人工白名单 → dry-run → 强制备份（校验+哈希）→ 复用服务层删除 → 前后逐表核对/孤儿检查/审计报告；不手写 SQL、不自动判断测试数据，回滚留本地副本。
  3. **AI Evals 要区分“同源等价”与“效果提升”**：无 AI 变更时，最有价值的是指纹同源与回归验证，而不是重复烧 token；同时要如实披露基线快照（5000 条）与当前 demo（69 条）条件差异。
  4. **评估脚本也会腐烂**：异步 202 化后 `eval_golden.py` 仍读初始状态，说明评估基建必须随接口契约一起测试；本次用隔离临时库 harness 按终态补测并留档。
  5. **安全测试要落到具体边界**：SSRF 域名白名单、空白/控制字符、写令牌、模板转义与存储型 XSS 手工注入都应可复现、有证据。

### 9.5 本轮交付复盘（2026-12-21，DEV-43 + 独立 QA + 真实配对 AI Evals）

- **已解决**：
  1. DEV-43 T1–T7 实现完成：`/` 批次批量计数 31→3 SQL、`/analysis` 0014 覆盖索引后 19.94ms/33 SQL、合规关闭态隐藏全局地址、`PATCH room_id=""`→`NULL`、清理脚本路径根内限制、`eval_golden.py` 4/4 通过、DEV-39 预算口径统一 8,925,886、孤儿 6 行真实清理且外键违规 6→0。
  2. 独立 QA 发现的 QA-43-01（结论 evidence 状态统计/断言）与 QA-43-03（预算脚本硬编码与防回归测试）已修复；修复后定向 15 passed、全量 **1835 passed / 2 warnings / 0 failed / 0 skipped**，`eval_golden.py` 4/4，历史预算结果文件未改。
  3. 2026-12-21 真实配对 AI Evals（旧 V1.0 `647a8e2` AI 栈 vs 当前候选，184 次真实调用/680,367 tokens）：新鲜 QA 6 案例×3 重复两版支持率/准确性均 100%、overclaim 0、引用非法 0；历史同源 full20 旧版 accuracy 95%（19/20）/overclaim 1 → 候选 100%（20/20）/overclaim 0；主题 tokens -66.2%、耗时 -24.5%；语义质量通过、无质量回归。
- **仍未解决 / 待验证**：
  1. **严格验收阻断项 QA-43-02**：`chunk3_fail` 时 DB `run_chunks` 5 块全 failed，不满足 A-43-16“前两块成功记录”；尚未修复或获得产品负责人书面豁免，因此**暂不具备可发布条件**。
  2. QA-43-04（拼装指纹仅断言非空未独立重算）、QA-43-05（`/` 的 `session_id` 补偿/>50 截断、`PATCH room_id=""` 后 start、空库文案、孤儿并发不匹配等正式单测缺口）。
  3. 新鲜短快照 QA 中位延迟比 1.314 超过历史 1.25 容差（旧版含 207s 异常，均值新版反而低）、QA 生成 tokens +5.3%；旧版 full20 原始生成产物缺失、旧版为 v5+单调下界、主题语义覆盖未 fresh Judge、独立人工金标抽检未执行。
  4. 流程偏差仍在：T4 部分测试先实现后补红灯，T5/T6 无红灯记录（已如实披露）；真实 Playwright 采集（合规未确认）、上线前 qwen3.7-plus 终测、真实 CSV 样本与真实用户价值均待验证；无上线数据。
- **值得保留的经验**：
  1. **评估基建也要测试**：`eval_golden.py` 异步化后仍读初始状态的缺陷说明评估脚本必须纳入契约测试与真实终态断言；本次补齐 `exit code 0/1`、`expectations[]`、`conclusion_evidence_counts` 后才有可审计结果。
  2. **严格区分质量通过与交付通过**：AI Evals 语义质量与历史全量改善不能抵消 QA 严格验收的 A-43-16 缺口；未修复/未豁免前不将候选标记可发布，不为了通过而移动标签或放宽门禁。
  3. **短快照结论要带不确定性**：小样本 QA 出现 100% 天花板效应，且延迟受单次 207s 异常与温度 0.3 随机性影响；因此同时报告历史 full20 与新小样本、中位/均值/异常值，不把个别成功案例当整体提升。
  4. **验收标准要可逐项追溯到证据**：规格 §7.4 按 A-43-01～25 逐组回填通过/部分通过/遗留，并绑定 `backup/` 原始产物，避免“文档说完成、证据对不上”。
  5. **备份与真实数据操作护栏**：孤儿清理采用只读 dry-run → 人工白名单 → 强制备份/校验/dump → 单事务精确删除与复核；性能复测使用修复前源码快照消除并发基线污染。

### 9.6 DEV-44 交付收口轮复盘（2026-12-21）

- **已解决**：
  1. #24 / QA-43-02：`AnalysisResult.chunk_outcomes` 记录每块实际 `{status, attempts, error_kind}`，Theme/QA 失败路径按实际结果 upsert；`chunk3_fail` DB 状态 1/2/4/5 succeeded、3 failed（`MODEL_UNKNOWN_ERROR`），整次 run 仍 `MAP_CHUNK_FAILED`；红灯 `backup/dev44_red_chunk_status.txt` → 绿灯 `backup/dev44_green_chunk_status.txt`，`eval_golden.py` 4/4。
  2. #25 / QA-43-04/05：`eval_golden.py` 用捕获提示词实际文本的 SHA-256 独立重算 map 组合/merge 指纹并与 DB 对照；新增正式测试覆盖 60 场次截断 50、显式旧 `session_id` 与 `/analysis` 当前场次筛选补偿、空库四页文案、`PATCH room_id=""` 后 start 400 `ROOM_URL_REQUIRED`、孤儿清理审计后并发插入事务回滚；定向 117 passed。
  3. #27 主题语义覆盖 fresh Judge：旧 8/20=40% → 新 12/20=60%（+20pp），Judge 耗时/tokens 新更低；生成 3 份旧 full20 评审产物归档 manifest 与 12 条人工盲审包。
- **待验证/未完成**：
  1. #26 延迟：n=30/版中位比 1.253 仍略高于 1.25 约 0.003（旧 18.70s vs 新 23.44s，旧含 207s 异常）；均值比 0.871、P95 新 32.73s vs 旧 50.11s、生成 tokens +5.7%、completion +26.3%；不确认稳定退化，也不宣称严格达标，待产品负责人确认口径或后续精简 v18 回答。
  2. #27 旧 full20 原始生成文件缺失、旧评审仅 `answer_summary` 无法直接 v6 重评；独立人工金标包待外部填写（不得冒充已完成）。
  3. 产品负责人尚未授权提交/推送/发布/移动 `v1.1-rc1`（仍指向 `ddad41c`）；无上线数据，实际用户价值待验证。
- **经验**：
  1. **失败路径的“观测一致性”要落库到块级**：run 失败不等于每块都失败；用 `chunk_outcomes` 把真实模型调用结果传到应用层，避免外层统一覆盖造成审计失真。
  2. **指纹校验要基于独立捕获的实际输入**：只断言非空无法证明记录来自真实拼装；用网关捕获文本哈希 + 独立组合公式可发现假阳性。
  3. **边界测试按用户可见行为写**：显式旧场次补偿、筛选排除当前场次、清空地址后 start、空库文案与并发不一致回滚，均应用级断言而非只测私有函数。
  4. **延迟复测必须保留异常值与多指标**：旧版 207s 异常会扭曲均值；同时报中位/均值/P95 与 completion tokens，才能避免把单次波动当结论或掩盖临界超标。

---

## 十、我的实际个人贡献

> （诚实自评，不夸大）

| 维度 | 说明 |
|---|---|
| **全部业务代码** | 100% 由我编写和 review。包括 adapters / application / domain / api / web/templates 所有层 |
| **核心架构设计** | Protocol + Adapter 模式、ModelCallResult 契约、PromptRegistry + sha256 指纹、三选一模型网关切换逻辑 |
| **安全边界设计** | 8 类 ModelErrorKind 确定性分类、Jinja2 autoescape、FORCE_FAKE=1 显式开关、SecretStr 密钥管理 |
| **Prompt 编写** | theme_map.v1 / theme_merge.v1 / qa_map.v2 / qa_reduce.v2 四个 prompt 文件 + registry.yaml |
| **评估体系设计** | EVAL-001~EVAL-010 十项指标定义 + LLM-as-a-Judge 辅助评估方案 |
| **Bug 修复** | Jinja2 TemplateResponse 漏 request 参数、prompt_assembler 正则误伤数据区块、Pydantic model_fake dict vs dataclass 兼容 |
| **测试编写** | 566 测试全部由我编写。包括 unit / integration / contract / Playwright e2e / 黄金集 eval |

---

## 十一、AI 辅助开发及第三方代码使用情况

### 11.1 AI 辅助开发

| 场景 | 方式 | 产出 |
|---|---|---|
| PRD 编写 | 我写初稿 → AI 帮我润色 + 补充验收标准 | docs/03-PRD.md |
| 架构方案讨论 | 我提两个方案 → AI 分析利弊 + 推荐理由 | docs/05-architecture.md / decision-log.md |
| 代码生成 | 我写骨架 + 关键逻辑 → AI 帮我写样板代码（如 fixtures / 部分路由）| 少量 adapter 层代码 |
| 测试驱动 | 我写测试用例 → 先跑确认失败 → 再写实现 | 566 测试 |
| Bug 排查 | 我描述现象 + 贴错误栈 → AI 帮我分析根因 | Jinja2 / prompt_assembler bug |
| 文档编写 | 我写事实清单 → AI 帮我组织结构 + 润色 | docs/01-10 + README + deployment |

**关键原则**：AI 不直接生成业务代码。所有业务代码由我设计、编写、review。AI 最多帮我写"我已经想清楚要写什么"的样板代码。

### 11.2 第三方代码使用

| 组件 | 许可证 | 使用方式 | 说明 |
|---|---|---|---|
| FastAPI | MIT | pip install | 直接用 |
| Pydantic | MIT | pip install | 直接用 |
| SQLAlchemy | MIT | pip install | 直接用 |
| Alembic | MIT | pip install | 直接用 |
| httpx | BSD | pip install | 直接用 |
| pydantic-settings | MIT | pip install | 直接用 |
| Jinja2 | BSD | pip install | 直接用 |
| pytest | MIT | pip install | 直接用 |
| playwright | Apache-2.0 | pip install | 直接用 |

**零**未授权源码、零课程源码、零专有提示词、零专有数据。所有代码全部自研。

---

## 十二、三个岗位视角：项目亮点与面试知识点

### 🎯 岗位一：AI 产品经理

#### 项目亮点

| 亮点 | 产品价值 |
|---|---|
| **播后复盘证据闭环** | 每条结论附带可核查的原始评论引用 → 解决"AI 瞎说"的信任问题 |
| **失败可见性** | 8 类错误分类 + 脱敏诊断 API → 失败时用户知道"为什么失败"而不是一片空白 |
| **Prompt 版本化 + sha256** | 每次运行绑定 prompt_id + version + sha256 → 效果变化可追溯 |
| **效果评估诚实边界** | MVP 无真实 LLM 输出 → EVAL-002/003/005/007 全部 SKIP 不虚构 |
| **两阶段部署** | FakeModel（开发/测试零成本）→ RealModel（生产）→ 切换零代码改动 |

#### 面试知识点

| 知识点 | 面试如何讲 |
|---|---|
| AI 产品 MVP 边界 | "先确认管道能通，再谈水好不好"——FakeModel 策略 |
| 提示词工程不是安全边界 | "SQL 注入必须程序拦，不能靠 Prompt 说'请不要写 SQL'" |
| 证据可核查 | "每条 AI 结论带引用 → 不是黑盒" |
| 效果评估设计 | "先定义指标（EVAL-001~EVAL-010）→ 实现 → 诚实声明 SKIP" |
| 版本化可追溯 | "每次运行绑定 prompt sha256 → 效果变化不蒙在鼓里" |

#### 可能被追问

> **Q：为什么 MVP 不用真实 LLM？**
> A：工程风险排序。MVP 核心任务是验证"管道能不能正确编排"而不是"水好不好"。如果一开始就接 LLM，每次 Pipeline bug 都会和 LLM 不稳定混在一起，调试时间翻倍。

> **Q：Prompt 版本化的具体做法？**
> A：(1) 每个 prompt 文件按 `prompt_id.v1.md` 命名（版本递增，只读不可改）；(2) `prompts/registry.yaml` 统一登记（prompt_id / version / sha256 / model_family / status）；(3) PromptRegistry 加载时校验 sha256；(4) 每次分析记录 prompt_id + version + sha256 到 run 表；(5) 切换版本只改 registry 指针，不碰业务代码。

> **Q：怎么保证 AI 输出的引用 key 真能从评论里查到？**
> A：两层校验。(1) 自动校验：ModelGateway 返回后，EvidenceService 对每条 evidence_key 查 snapshot.comments 里是否存在（不存在 → 标记 invalid → 不写入报告）；(2) schema 约束：Prompt 里明确说 "evidence_keys 必须来自下方给定的 selection_keys 列表"，ModelContract 的 evidence_keys 类型是 `list[str]` 必须非空。

---

### 🎯 岗位二：AI Agent 开发工程师

#### 项目亮点

| 亮点 | 技术价值 |
|---|---|
| **Protocol + Adapter 架构** | FakeModel → RealModel 零 Pipeline 改动。Adapter 层代码量 = 80 行 + 7 行切换逻辑 = Pipeline 零改动 |
| **ModelCallResult 契约** | success / parsed / error_kind（8 类）/ fake（True=Fake / False=Real）。Pipeline 只认这个契约 |
| **确定性错误分类** | classify_http_status / classify_exception 不依赖 LLM 判断。401→AUTH_ERROR、429→RATE_LIMIT、Timeout→TIMEOUT、Network→NETWORK_ERROR、Server→SERVER_ERROR |
| **Pipeline 零 `if fake:` 分支** | 20+ 处 `fake=getattr(self._gw, "fake", False)` 全是透传赋值。Pipeline 根本不知道底下是 Fake 还是 Real |
| **FORCE_FAKE=1 显式开关** | pytest 永远强制 Fake，不依赖系统环境变量的隐式条件 |

#### 面试知识点

| 知识点 | 面试如何讲 |
|---|---|
| Agent 架构模式（Adapter / Protocol / Facade） | Pipeline 是 Facade，ModelGateway 是 Protocol，Fake/Real 是 Adapter |
| Map-Reduce 分块分析 | 5000 条评论 → 按 chunk_target=1000 分 5 块 → 每块 Map → Reduce 合并证据 |
| 错误分类确定性设计 | 8 类错误用确定性函数分类，不交给 LLM 判断 |
| Prompt 组装安全边界 | 先替换模板变量占位符（正则白名单校验）→ 再替换数据区块（原样保留，内部可以有任意花括号）|
| 测试隔离 | pytest FORCE_FAKE=1 强制走 Fake，手动启动才走 Real |

#### 可能被追问

> **Q：Adapter 模式的核心价值？**
> A：**隔离变化**。ModelGateway 接口是稳定的，Pipeline 只依赖它。底下换 Fake/Real/GPT-4/DeepSeek 全不影响 Pipeline。换模型 = 换 Adapter 类，业务代码零改动。这就是为什么我们能在几分钟内从 FakeModel 切到 RealModel——Pipeline 根本不知道底下是啥。

> **Q：8 类错误分类具体怎么做？**
> A：两个函数。(1) `classify_http_status(status_code)`：401/403→AUTH_ERROR、429→RATE_LIMIT、5xx→SERVER_ERROR、其他→UNKNOWN；(2) `classify_exception(exc)`：TimeoutException→TIMEOUT、NetworkError→NETWORK_ERROR、其他→UNKNOWN。Schema 不匹配由 Pydantic 捕获 → CONTRACT_ERROR（不分类，是明确的 schema 校验结果）。fixture 文件缺失 → UNKNOWN。fixture schema 不匹配 → CONTRACT_ERROR。

> **Q：Prompt 里要放变量，怎么安全？**
> A：PromptRegistry 管理版本化的 Markdown 模板。变量用 `{identifier}` 标记。`prompt_assembler.py` 的 `_safe_replace_vars` 按白名单替换——白名单里只有 `comments_block` / `session_id` / `theme_summaries` / `qa_summaries` / `session_start` / `session_end` 这几个安全占位符。白名单外的花括号 `{xxx}` 会抛 PromptAssemblyError（除非它在数据区块里——数据区块用不同方式处理）。

> **Q：pytest FORCE_FAKE 的实现？**
> A：conftest.py 里一个 session 级 autouse fixture：
> ```python
> @pytest.fixture(scope="session", autouse=True)
> def _force_fake():
>     os.environ["LIVEINSIGHT_FORCE_FAKE"] = "1"
>     yield
>     os.environ.pop("LIVEINSIGHT_FORCE_FAKE", None)
> ```
> app.py 里 gw 创建逻辑先读这个环境变量——如果是 "1" 就直接走 FakeModelGateway，不管 API Key 存不存在。三层安全：FORCE_FAKE → Real → Fake。

---

### 🎯 岗位三：AI 解决方案工程师

#### 项目亮点

| 亮点 | 方案价值 |
|---|---|
| **零信任证据链** | LLM 输出 → 自动校验 evidence_key → 查 snapshot → 不合法 → 标记 invalid → 不写入报告 |
| **降级策略完整** | 空范围跳过、超限拒绝、模型错误分类传播、8 类错误各有对应处理 |
| **配置灵活** | 一条 `.env` 切换 Fake/Real / qwen-plus/qwen-flash / DashScope/OpenAI |
| **可观测性** | run 记录 5 表聚合 + 脱敏诊断 API + 日志 redact + 报告自动落盘 |
| **可复现** | Prompt sha256 绑定 + snapshot 绑定 + temperature=0.0 |

#### 面试知识点

| 知识点 | 面试如何讲 |
|---|---|
| AI 应用安全架构 | 模型错误确定性分类 + 错误传播 + 两阶段删除 + SecretStr 密钥管理 |
| 成本与质量权衡 | FakeModel 开发零成本 → 真实模型 token 消耗统计 + 上限熔断 |
| 多环境部署 | 同一代码，FORCE_FAKE=1 开发 / 显式 API Key 生产 / 环境变量 fallback |
| 效果评估体系设计 | 先定义指标 → 实现 → 诚实声明无法执行的部分 + 设计未来方案 |
| Prompt 可追溯性 | registry.yaml + sha256 + 每次运行记录 prompt_id/version/sha256 |

#### 可能被追问

> **Q：如果客户预算有限，你怎么降成本？**
> A：(1) 用 qwen3.8-flash 替代 qwen3.7-plus（价格约 1/5，速度更快）；(2) 调 analysis_chunk_cap（默认 1200）降低单块 token 消耗；(3) MVP 开发阶段全程 FORCE_FAKE=1 零成本；(4) 真实生产用 temperature=0.0 减少不必要的 token 波动；(5) 可考虑接本地 Ollama / vLLM 私有化部署（Pipeline 层零改动）。

> **Q：如果客户要把 LiveInsight 接到自己的直播平台，怎么集成？**
> A：两条路径。(1) CSV 导入：客户从直播平台导出评论 CSV（格式 spec 在 docs/），POST /api/v1/imports；(2) API 集成：我写一个 ImportAdapter（新 Adapter 类）对接客户的直播平台 API（Pipeline 层零改动，加一个 adapter 就行）。架构天然支持多数据源——现在有 FakeMockSource + CSV 两条路，加第三条路只要多一个 adapter。

> **Q：如果客户担心数据隐私，LiveInsight 能私有化部署吗？**
> A：完全可以。(1) 模型层：RealModelGateway 支持任何 OpenAI 兼容 endpoint（改 MODEL_BASE_URL 就行）→ 接客户自建的 LLM 服务（vLLM / Ollama / 私有化部署）；(2) 数据库：SQLite 零运维，换 Postgres 只要在 engine.py 改一个连接串；(3) 数据不出客户环境：完全本地运行，不走任何第三方服务。

> **Q：AI 应用上线后的监控怎么做？**
> A：MVP 最简化方案：(1) 健康检查 `GET /health`（应用 / DB / 模型配置三部分）；(2) run 记录 API 看最近 50 次分析的状态分布（成功 vs 失败 vs 错误类型）；(3) 日志文件 `data/logs/` 用 grep / tail 看错误；(4) 报告落盘 `data/reports/` 每次成功导出自动保存，可做定时备份。生产升级可以接 Prometheus / Grafana + 日志收集器（ELK / Loki），但 MVP 不需要。

---

## 十三、发布前检查

| 检查项 | 状态 | 说明 |
|---|---|---|
| 密钥泄露 | ✅ 无 | grep 扫描：全部是测试 mock 值（sk-abc / sk-REALSECRET）|
| 隐私数据 | ✅ 无 | fixture 全是虚构 mock_source.py 生成的 |
| 未授权代码 | ✅ 无 | 全部自研 + pip install 三方库（MIT/Apache 许可证）|
| 调试文件 | ✅ 已清理 | debug_pipe.py / debug_pipe2.py / debug_analysis.py 已删除 |
| 临时测试文件 | ✅ 清理完成 | （临时 _append.py / _test_real.py 已删除）|
| .gitignore 覆盖 | ✅ data/ / backup/ / .env / __pycache__ / .venv | 全部 |
| pytest 隔离 | ✅ FORCE_FAKE=1 | conftest.py session 级 fixture 自动设 |
| 全量回归 | ✅ 566 passed | 零回归 |

**可以发布。等待用户审核后决定是否上传 GitHub。**

---

## DEV-38 AI 质量回归修复与复验（2026-12-19，最新状态）

- **结果**：TDD 与实现完成，真实模型完成 v9→v14 六轮候选复验；最终 v14 配对通过（support 100%/strict 83.3%，accuracy 33.3% vs 旧 27.8%，overclaim 0），但全量 20 题 support strict_full_rate 16/20=80% 低于预登记 ≥85% 且低于旧基线 90% 10pp，**G2 阻断，总门禁不通过；候选不启用、不发布，保持 active v8/v5**。以本节状态为准（上方早期“可以发布”为历史记录）。
- **经验/教训**：
  1. Judge 之间会形成“结构性拉扯”：准确性 Judge 要求保留黄金限制性结论，支持率 Judge 把负向限制推断判 partial；仅调整提示词容易在 G2/G3 间摆动（v9–v13 实证）。下一轮应先校准/对齐两类 Judge 口径，再做 Prompt 微调。
  2. 预登记门禁避免“事后放宽”：全量 20 题差 1 例到 85%、accuracy 差 5pp 到边界，均按原门槛判失败；未删除/弱化测试，全量 1535 passed 保留。
  3. 实测数据反驳了先验担心：v9+ 加入简洁摘要/噪声过滤后，小样本 completion -4.4%、耗时 +1.1%，上轮 +50% 未复现，说明小样本波动/口径差异需重复样本与配对指纹才能判断。
  4. 工程化收益：拼装后 Prompt 指纹、Alembic 0013、快照配对与预算守卫机制落地；评估脚本可显式加载 experimental 版本，避免“未过门禁先切 active”。
- **需求池状态**：#14 部分完成（selection/Reduce/指纹已落地，过度推断受 G2 阻断未放行）；#15 已完成校准与扩大复验但门禁未过；#16 小样本诊断部分验证；#18 配对指纹/快照机制已完成；下一轮建议先处理 Judge 口径对齐与全量 4 例 support partial。
- **发布/用户价值**：未提交/推送/部署；无上线数据，实际用户价值待验证。原始结果与人工抽检表：`backup/dev-38-20261219/`（`results/summary.json`、`MANUAL_REVIEW_TABLE.md`）。

---

## DEV-42 交付检查与最终状态（2026-12-20，最新状态）

- **交付结论**：DEV-42 目标达成，A-42-01～36 独立 QA 逐项通过；修复阻断项 Q-42-01 后定向 81 passed、全量 **1785 passed / 2 warnings / 0 失败**；T7 白名单清理 24 场成功并留备份/审计/报告；AI Evals 同源核验通过（无 AI 变更、未重跑真实 LLM）；**具备版本交付条件，可打候选版本标签，但未提交/推送/部署**（发布需产品负责人授权）。
- **版本变更摘要**：新增 `domain/collection_target.py`、`scripts/cleanup_test_sessions.py` 与 4 个测试文件（142 例）；优化 `/` 场次说明/回执、`/data` 零数据引导与采集卡（平台/模式/地址来源/保存与开始 JS）、采集启动 `room_url` 优先级与规范化回写、PATCH 地址形态校验；修复 PATCH `room_id` 不落库与 QA 发现的 `platform` 越范围落库、未知场次片段降级；数据侧清理 24 个测试场（29→5 场，评论 15,302→14,997，新增 24 条审计）。
- **兼容性影响**：无 schema/Alembic 迁移、无 Prompt/模型/算法变更、无既有 `/api/v1/**` 签名或响应字段破坏（start 仅新增可选 `room_url`，响应仍三字段；`custom` 平台改为返回 400 属约定能力边界；PATCH 普通房间标签原样、空串行为保留、`platform` 仍不落库）；旧 Fake 无地址演示兼容保留；清理脚本不新增 Web/API 删除入口。
- **未解决/待验证**：真实 Playwright 采集与合规链路、真实模型付费语义复验（需下次 AI 变更轮 + 5000 评论快照 + #22）、P3 性能 #19、低风险 #20/#21/#23、真实用户价值（待上线数据）。完整证据：`backup/qa-dev42/`、`backup/qa-ai-evals-dev42/`、`backup/cleanup-test-data/20261220-041635/`、`docs/progress.md` 2026-12-20 段落、`docs/09-evaluation-report.md` §14.6。

---

## DEV-43 收口加固轮最终交付状态（2026-12-21 更新）

- **目标达成**：需求池 #19（`/` 批次 N+1、`/analysis` 主来源统计超目标）、#20（清理脚本路径、合规关闭态全局地址、`room_id=""` 语义）、#21（`eval_golden.py` 修复、DEV-39 预算口径对账）、#23（历史孤儿 2/4 数据治理）全部完成；仅新增 0014 单索引迁移（经预授权门禁），DEV-43 实现本身无 AI 语义/Prompt/模型变更、零真实模型调用；QA-43-01/03 已修复并新增回归测试。
- **结果摘要**：`/` SQL 31→3（数据集 A，中位 28.77→10.55ms）；`/analysis` 零 schema 33.72ms 未达标后按门禁加 0014 覆盖索引，最终中位 19.94ms/33 SQL（基线 27.67ms，≤31.7 目标）；`eval_golden.py` 4/4 场景通过（ok 5 块/69 条/引用 invalid 0、`conclusion_evidence_counts={"valid":6}`、提示词指纹与 active 一致）；DEV-39 预算口径统一为 8,925,886 tokens（脚本硬编码已修+测试）；真实开发库孤儿清理 6 行（2+4），外键违规 6→0、完整性 ok，备份/报告/dump 在 `backup/cleanup-orphans/20261220-210524/`；0014 已应用（前副本 `backup/dev-43-audit/liveinsight.pre-0014.db`）；全量 pytest **1835 passed / 2 warnings / 0 failed / 0 skipped**（`backup/qa-dev43/full_pytest_after_fix.txt`），AI 评估与契约 **324 passed**；2026-12-21 真实配对 AI Evals 语义质量通过（旧 V1.0 vs 候选，`backup/ai-evals-20261221/`），短快照 QA 延迟项待复测。
- **流程与限制**：R-43-04/05/06 与评估/孤儿脚本部分测试存在先实现后补测试/缺少红灯的情况（T4a/T4b/T4c 已补真实红灯，T5/T6 无红灯），如实记录；`run_chunks` 在块失败时被整体标记 failed 的既有行为未改（QA-43-02，A-43-16 未满足）；QA-43-04/05 待补强；真实 Playwright 采集、上线前 qwen3.7-plus 终测、上线用户价值仍待验证。
- **交付判定（初次，后由 DEV-44 更新）**：独立 QA 严格验收未通过，暂不具备正式交付/可发布条件；不标记可发布，不提交/不推送/不部署；`v1.1-rc1` 仅指向 `ddad41c`（不含工作区 QA 修复）。证据：`backup/dev-43-pre/`、`backup/dev-43-tdd/`、`backup/dev-43-perf/`、`backup/dev-43-eval-audit/`、`backup/dev-43-audit/`、`backup/cleanup-orphans/20261220-210524/`、`backup/qa-dev43/`、`backup/ai-evals-20261221/`、`docs/progress.md`、`docs/08-test-plan.md` §13、`docs/09-evaluation-report.md` §15。

## DEV-44 交付收口与验收闭环轮状态（2026-12-21，最新状态）

- **已完成**：#24 QA-43-02 块级状态修复（Theme + QA 失败保留成功块）；#25 QA-43-04 独立提示词指纹重算断言 + QA-43-05 边界正式测试（`tests/integration/test_dev44_delivery_closure.py`、PATCH 后 start、孤儿并发事务回滚测试）；#26 QA 小样本延迟/成本扩样复测（6 案例×5 重复=30 次/版）；#27 主题语义覆盖 fresh Judge（旧 40%→新 60%）、旧 full20 评审产物归档 manifest、12 条人工盲审包生成。
- **测试证据**：定向 **117 passed**（`backup/dev44_targeted_b.txt`）；`eval_golden.py` **4/4 通过**（`backup/dev44_golden_results.json`，`chunk3_fail` 1/2/4/5 succeeded/3 failed，`prompt_map_assembled_recomputed`/`prompt_merge_assembled_recomputed` 通过）；全量 `pytest -q` → **1841 passed, 2 warnings in 543.32s（0 failed / 0 skipped）**（`backup/dev44_full_pytest.txt`）。
- **未关闭/外部依赖**：#26 中位延迟比 **1.253** 仍略高于 1.25 约 0.003（均值 0.871、P95 新优，不构成稳定退化证据，亦不宣称达标）；#27 旧 full20 原始生成产物缺失不可恢复、旧评审无法直接 v6 重评；12 条人工金标包状态 `pending_independent_human_review`。
- **交付状态**：QA 严格验收阻断项已关闭，**未提交/未推送/未部署，不擅自标记可发布**；正式放行前需产品负责人确认延迟口径与人工抽检安排并授权提交/发布。`v1.1-rc1` 仍仅指向 `ddad41c`；工作区含 DEV-44 代码/测试/文档改动。无上线数据，实际用户价值待验证。
- **规格与证据**：`specs/dev-44-delivery-closure-round.md`、`backup/dev44_red_chunk_status.txt`、`backup/dev44_green_chunk_status.txt`、`backup/dev44_targeted_b.txt`、`backup/dev44_golden_results.json`、`backup/ai-evals-20261221/latency_retest_n30.json`、`theme_semantic.json`、`old_full20_archive_manifest.json`、`human_gold_review_package.json`。
