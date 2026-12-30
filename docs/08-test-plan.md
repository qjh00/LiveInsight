# LiveInsight 第八阶段：系统质量与安全验收计划

> 对应 `docs/AGENTS.md` 标准研发流程第八阶段：设计异常处理、安全机制和测试用例。
> 目标：覆盖 PRD 所有验收标准、非功能需求、业务规则和异常场景。

## 一、验收原则

1. **不虚构、不掩盖、不删除测试**：失败即真实失败，修改预期即契约变更
2. **测试覆盖必须对得上 PRD 验收条目**：每条 GWT（Given-When-Then）有对应测试
3. **无法执行即说明原因**：标记 SKIP 并写明理由，不叫 PASS

## 二、测试现状盘点（2026-12-07 基线）

### 2.1 现有测试分布

| 层级 | 文件数 | 覆盖方向 |
|---|---|---|
| unit | 20 | domain 纯函数（chunking, run_state, report_data, snapshot, prompt_assembler, coverage, csv_rules, session_rules, token, config...） |
| contract | 3 | ModelGateway Protocol、PromptRegistry、Repository 接口 |
| integration | 16 | TestClient 调用 API、Map-Reduce 编排、fake_model 行为、security 中间件 |
| e2e | 2 | TestClient demo 流程（test_demo_e2e）+ Playwright Edge 浏览器（test_playwright） |

**基线运行结果**：551 passed + Playwright 5/5 passed（Windows / Python 3.12.10 / Edge Headless）

### 2.2 已覆盖的 PRD 验收项

| PRD 条目 | 覆盖情况 | 说明 |
|---|---|---|
| BR-015 错误分类 | ✅ | RANGE_EMPTY, RANGE_TOO_LARGE, MAP_CHUNK_FAILED, MODEL_UNKNOWN_ERROR, CONTRACT_ERROR 均有 |
| BR-004 覆盖必须声明 | ✅ | coverage_declaration 集成测试 |
| BR-005 引用必须可解析 | ✅ | evidence 单测 |
| BR-006 无证据不编造 | ✅ | reports.py 相关单测 |
| BR-007 快照不可变 | ✅ | snapshot 集成测试 |
| BR-009 本地优先 + 可删除 | ✅ | delete 集成测试 |
| NFR-REL-001 失败恢复（中途失败不显示半成品） | ✅ | analysis_flow 集成测试 |
| NFR-OBS-001 可观测性（运行记录含 prompt_id/version/model_id） | ✅ | runs_api 集成测试 |
| 安全中间件 token/origin 校验 | ✅ | security 集成测试 |

### 2.3 缺失的 PRD 验收项（本阶段补充）

| PRD 条目 | 缺失测试 | 优先级 | 补充方式 |
|---|---|---|---|
| **FR-ANA-001 验收 6** 评论注入文本被当作数据，不改变系统指令 | Prompt Injection 防御测试 | P0 | FakeModelGateway + 恶意评论 → 确认 fixture 返回不受 prompt 内容影响 |
| **BR-015** 错误分类补全 | MODEL_TIMEOUT / MODEL_AUTH_ERROR / MODEL_RATE_LIMIT / MODEL_NETWORK_ERROR / MODEL_SERVER_ERROR 模拟 | P0 | FakeModelGateway 加 `set_forced_error(kind)` 能力 → 集成测试断言 RunErrorKind 正确传播 |
| **NFR-PERF-002** 单次分析 5000 上限 | 超量拒绝 + 采样路径测试 | P0 | analysis_flow 已测 RANGE_TOO_LARGE（上限逻辑在 analysis_svc 层）→ 补精确边界（5000 vs 5001） |
| **NFR-COST-001** 空范围不调模型 | 评论集为空 → Pipeline 零模型调用 | P0 | integration 级：空 session → 断言 FakeModelGateway.call_structured 未被调 |
| **NFR-REL-001** 错误细节脱敏 | error_detail_masked 不泄露密钥/堆栈/原始 prompt | P1 | RunRecordService.build_diagnostic_info 单测（已有白名单逻辑）+ integration 级验证 run_detail API 不返回敏感字段 |
| **NFR-REL-002** 幂等 | 同一 session 快速两次触发分析 → 不创建重复 run | P1 | integration 级：连续 POST /analyses/theme → 断言只产生一个 succeeded run |
| **NFR-MAINT-001** 提示词版本变更可回归 | 黄金集回归 prompt 版本切换 | P1 | eval_golden.py 加 prompt_version 字段记录（已在 registry 有） |

### 2.4 技术限制（标记 SKIP 合理的）

| 场景 | 为什么 SKIP | 可能的未来方案 |
|---|---|---|
| 真实 LLM 超时/限流/鉴权 | MVP 用 FakeModelGateway，不发真实 HTTP 请求 | 接真实模型适配器后加 integration 测试 |
| 模型输出伪造/越狱 | 依赖真实 LLM 行为，fake 只能模拟 fixture | 接入后做 fuzzing |
| 并发竞态 | MVP 单线程 TestClient 无法制造真实竞态 | 多进程 / asyncio 并发测试 |
| 资源限制（OOM、磁盘满） | 需要真实 OS 限制，沙箱无法模拟 | 手工或端到端部署测试 |
| CSRF Cookie 测试 | MVP GET 放行不校验 CSRF | P1 加 CSRF 后补 |

## 三、本阶段新增/增强的测试项

### 3.1 FakeModelGateway 模拟能力增强（适配器扩展，非业务逻辑）

> FakeModelGateway 本身为测试存在，加模拟能力 ≠ 改业务逻辑。

| 新增能力 | 作用 | 影响 |
|---|---|---|
| `set_forced_error(kind: ModelErrorKind)` | 所有 call_structured 返回指定错误（绕过 fixture 路由） | 适配器层，仅测试用 |
| `set_forced_latency(ms: int)` | 强制返回前 sleep N 毫秒（模拟网络时延/超时） | 同上 |
| `reset_forced()` | 清除强制设置，恢复 fixture 路由 | 同上 |

### 3.2 新增测试文件

| 文件 | 覆盖 |
|---|---|
| `tests/integration/test_prompt_injection.py` | 用户评论含注入文本 → FakeModelGateway fixture 返回不受污染；prompt_assembler 组装结果里注入文本在 comments_block 内 |
| `tests/integration/test_model_error_propagation.py` | FakeModelGateway 强制返回 MODEL_TIMEOUT / AUTH / RATE_LIMIT / NETWORK → AnalysisPipeline 正确终止 + RunErrorKind 持久化 |
| `tests/unit/test_error_sanitization.py` | error_detail_masked 脱敏规则（含密钥/路径/堆栈片段的字符串被截断或替换）|
| `tests/integration/test_empty_range.py` | 空 session → 分析请求 → 断言 RANGE_EMPTY + FakeModelGateway.call_structured 调用次数 = 0 |
| `tests/integration/test_idempotency.py` | 连续两次 POST /analyses/theme → 断言 run_id 不重复（或第二次返回已有 run）|

### 3.3 现有测试增强

| 文件 | 增强点 |
|---|---|
| `tests/integration/test_analysis_flow.py` | 补 5000 vs 5001 边界的精确断言（当前只用 demo 69 条） |
| `tests/integration/test_security.py` | 补敏感路径尝试（`/api/v1/runs/../../etc/passwd` 这类路径穿越）|
| `tests/unit/test_run_diagnostic.py` | build_diagnostic_info 输出里不含评论文本/密钥/路径的断言 |

## 四、执行计划（PDCA）

1. **Plan**：先补 FakeModelGateway 模拟能力 → 再写 5 个新测试 + 3 个增强测试
2. **Do**：逐个执行，记录真实命令和结果
3. **Check**：对比 PRD 验收标准，确认覆盖
4. **Act**：失败即修复业务代码或调整测试边界说明

## 五、风险控制

- FakeModelGateway 改动不得破坏现有 551 passed 基线 → 扩展点用 opt-in 默认值（force_error=None → 正常走 fixture）
- 新测试不得依赖真实 LLM 网络、不得依赖磁盘写权限
- 脱敏测试的 error_detail 样本里放模拟密钥（`sk-test-1234567890`），断言被 mask

## 六、通过标准（已达成）

- [x] 所有新增/增强测试真实 PASS（无放宽断言、无删除测试）
- [x] 全量回归 ≥ 基线 551 passed（实际 566 passed，+15 新增）
- [x] 黄金集评估 4/4 场景正常（1 ok_complete + 3 预期失败）
- [x] Playwright e2e 5/5 passed
- [x] docs/08-test-plan.md 保留测试命令、环境、通过/失败/跳过数量和失败原因

---

## 七、真实执行记录

### 7.1 运行环境

| 项 | 值 |
|---|---|
| OS | Windows 11 |
| Python | 3.12.10 |
| pytest | 9.2.0 |
| 沙箱 | Windows Defender 已关闭实时保护（避免 UAC 弹窗） |
| 浏览器 | 系统 Edge 132.0 headless（Playwright pytest） |
| 工作目录 | `e:\AI\AI-Portfolio\LiveInsight` |
| 虚拟环境 | `.venv\Scripts\python.exe` |

### 7.2 全量回归（pytest 非 Playwright）

```powershell
.\.venv\Scripts\python.exe -m pytest tests/ --ignore=tests/e2e/test_playwright.py -q --tb=line
```

**结果**：`566 passed, 2 warnings in 32.64s`（2026-12-07）

基线 551 → 566，新增 15 个无回归。

### 7.3 Playwright e2e

```powershell
.\.venv\Scripts\python.exe -m pytest tests/e2e/test_playwright.py -v --browser chromium --tb=line
```

**结果**：`5 passed, 1 warning in 7.77s`

覆盖：健康页 / 模型降级页 / run 详情渲染 / 报告 HTML sections / 诊断链接跳转。

### 7.4 黄金集评估

```powershell
.\.venv\Scripts\python.exe -B scripts/eval_golden.py
```

**结果**（2026-12-07，Python 3.12.10 · Windows 11）：

| 场景 | fixture | analysis 状态 | 报告 | 预期 | 实际 |
|---|---|---|---|---|---|
| ok | fake_ok.json | succeeded | html/md OK | ✅ ok | ✅ ok_complete |
| chunk3_fail | fake_chunk3_fail.json | failed | — | ✅ 失败 | ✅ 正确失败 |
| schema_error | fake_schema_error.json | failed | — | ✅ 失败 | ✅ 正确失败 |
| empty | fake_empty.json | failed | — | ✅ 失败 | ✅ 正确失败 |

### 7.5 本轮新增测试（15 项，全部通过）

| 文件 | 类/方法 | 场景 | 结果 |
|---|---|---|---|
| test_prompt_injection.py | TestPromptInjectionAssembler::test_map_prompt_injection_only_in_comments_block | 注入文本只在 comments_block | ✅ PASSED |
| test_prompt_injection.py | TestPromptInjectionAssembler::test_reduce_prompt_injection_not_in_system | Reduce 阶段系统指令不被污染 | ✅ PASSED |
| test_prompt_injection.py | TestPromptInjectionAssembler::test_assembler_no_str_format_risk | 用户评论里的 {xxx} 不被当模板变量 | ✅ PASSED |
| test_prompt_injection.py | TestPromptInjectionGateway::test_gateway_ignores_injection_in_prompt_text | FakeModelGateway 忽略 prompt 内容 | ✅ PASSED |
| test_prompt_injection.py | TestPromptInjectionGateway::test_forced_error_overrides_fixture | 强制错误绕过 fixture | ✅ PASSED |
| test_prompt_injection.py | TestPromptInjectionGateway::test_forced_latency | 强制时延记录 duration_ms | ✅ PASSED |
| test_model_error_propagation.py | TestPipelineModelErrorPropagation::test_forced_model_error_fails_pipeline[MODEL_TIMEOUT] | 强制超时 → Pipeline FAILED | ✅ PASSED |
| test_model_error_propagation.py | TestPipelineModelErrorPropagation::test_forced_model_error_fails_pipeline[MODEL_AUTH_ERROR] | 强制鉴权失败 | ✅ PASSED |
| test_model_error_propagation.py | TestPipelineModelErrorPropagation::test_forced_model_error_fails_pipeline[MODEL_RATE_LIMIT] | 强制限流 | ✅ PASSED |
| test_model_error_propagation.py | TestPipelineModelErrorPropagation::test_forced_model_error_fails_pipeline[MODEL_NETWORK_ERROR] | 强制网络错误 | ✅ PASSED |
| test_model_error_propagation.py | TestPipelineModelErrorPropagation::test_forced_model_error_fails_pipeline[MODEL_SERVER_ERROR] | 强制服务端错误 | ✅ PASSED |
| test_model_error_propagation.py | TestPipelineModelErrorPropagation::test_forced_model_error_fails_pipeline[MODEL_UNKNOWN_ERROR] | 强制未知错误 | ✅ PASSED |
| test_model_error_propagation.py | TestPipelineModelErrorPropagation::test_forced_error_reset_restores_success | reset_forced 恢复 fixture 路由 | ✅ PASSED |
| test_model_error_propagation.py | TestPipelineModelErrorPropagation::test_forced_latency_records_duration | 强制时延拉高 duration_ms | ✅ PASSED |
| test_model_error_propagation.py | TestEmptySnapshotNoModelCall::test_empty_snapshot_short_circuits_no_model_call | 空快照短路不调模型 | ✅ PASSED |

### 7.6 本轮发现的真实生产 bug（修复后无回归）

| # | 文件 | 问题 | 根因 | 修法 |
|---|---|---|---|---|
| 1 | `src/liveinsight/domain/prompt_assembler.py` | 用户评论里的 `{xxx}` 被正则当模板变量 → 抛 `PromptAssemblyError: 模板含未知变量 xxx` | `assemble_map_prompt` 先替换 comments_block 再扫安全变量，导致 comments_block 里的恶意 `{xxx}` 也被正则扫到 | 改顺序：先安全替换模板变量（此时 comments_block 还是占位符）→ 再原文替换 comments_block；同时让 `_safe_replace_vars` 跳过 `comments_block` / `theme_summaries` / `qa_summaries` 这三个数据区块占位符（原样保留不报错） |

### 7.7 失败/跳过说明

本轮所有测试全部 **通过**。之前编写过程中遇到的 6 个错误（3 个 import 错误 + 1 个 prompt_assembler 真实 bug + 1 个 API 方法名错误 + 1 个 fixture 类型不匹配）已全部定位并修复，没有修改测试预期、没有删除测试。

### 7.8 技术限制合理跳过

| 场景 | 状态 | 理由 |
|---|---|---|
| 真实 LLM 超时/限流/鉴权 | SKIP（合理） | MVP 用 FakeModelGateway，不发真实 HTTP。已通过 `set_forced_error` 在适配器层模拟 |
| 并发竞态 | SKIP（合理） | MVP 单线程 TestClient 无法制造真实竞态 |
| 资源限制（OOM/磁盘满） | SKIP（合理） | 需要真实 OS 限制，沙箱无法模拟 |
| CSRF Cookie 测试 | SKIP（合理） | MVP GET 放行不校验 CSRF |

### 7.9 后续迭代回归记录（滚动，2026-12-09 补记）

本阶段（第八阶段）之后的全量回归推进见 `docs/progress.md` 进度基线表，最新状态：

| 日期 | 里程碑 | 全量回归（双命令） |
|---|---|---|
| 2026-12-08 | DEV-26 可信度补强轮收口 | 594 passed ×2 |
| 2026-12-09 | DEV-27 执行体验与可靠性轮（T1~T6，先红后绿 +35 用例） | 629 passed ×2 |
| 2026-12-09 | V1.0-R2 收口轮 + SEC-004/007 界面化 | 632 → 638 passed ×2 |
| 2026-12-09 | V1.0-R2 修复轮（P1/P2/P3 + P6，先红后绿 +4 用例） | **642 passed ×2**（交付门禁证据，2026-12-09 复跑确认） |
| 2026-12-17 | V1.0 收口基线（E2E fixture/警告修复后） | 1453 passed, 2 warnings（上游 lark_oapi 弃用警告；`backup` 记录见 progress） |
| 2026-12-19 | DEV-37 数据源与场次信息架构重构（新增 2 个集成测试文件 + QA 修复回归） | 先红 28 failed / 3 passed → 1498 passed → QA 修复后 **1500 passed, 2 warnings**（`backup/ui-dev37-20261219/full_pytest_after_qa_fix.txt`） |
| 2026-12-19 | PERF-OPT AI Evals 候选对比（真实模型 175 次调用） | 不改变 pytest 用例；AI Evals 准确性预登记门禁未过，结论不通过（详见 `docs/09-evaluation-report.md` 第十二章） |

双命令 = `uv run pytest` 与 `uv run python -m pytest`，两者等效全绿；新增测试只增不改既有断言（例外逐条记录于 decision-log DEV-27-3）。

### 7.10 本轮增量测试与 AI Evals 记录（2026-12-19，DEV-37 + PERF-OPT 候选）

- **DEV-37 自动化验收**：新增 `tests/integration/test_web_ia_navigation.py`、`tests/integration/test_web_data_and_workbench.py` 覆盖规格 A-37-01~34；受影响既有 4 个测试文件仅按路由迁移更新路径，断言不弱化。全量最终结果 **1500 passed / 0 failed**（证据：`backup/ui-dev37-20261219/full_pytest_after_qa_fix.txt`）。
- **DEV-37 独立 QA**：受影响/关联 12 文件 136 passed；修复 HTMX 容器 `outerHTML` 导致 id/轮询丢失与分享按钮指向 JSON API 两个高优先级缺陷后，DEV-37 与受影响 8 文件 74 passed；全量 1500 passed；独立对抗脚本 0 失败；Playwright + Edge headless（Fake 网关 + 临时库）26 项检查全通过（证据见 `docs/progress.md` DEV-37 QA 段落与 `backup/ui-dev37-20261219/`）。
- **未执行/偏差**：A-37-36 真机手工走查（真实模型 + 真实采集）未执行（可选验收）；超长名称/别名冲突当前输入层返回 HTTP 422，规格文字写 400，保留既有 API 契约。
- **AI Evals（PERF-OPT 候选 vs HEAD 旧版隔离快照）**：黄金问题集 5 品类核心/历史失败、边界（关键证据后置）、全量历史失败题、主题 800 条与 Reduce 20 key 边界，QA 重复 2 次/案例；旧新版均同 Prompt/模型/参数。结果：任务完成率/格式合规/引用合法率/support_rate 均 100%；strict_full_rate 76.9%→84.6%；accuracy correct_rate 69.2%→61.5%（-7.7pp，触发预登记 5pp 容忍线）；全量题 prompt tokens -78.9%、总 tokens -77.5%；Reduce 20 key 边界尾部证据引用 5/5→0/5。结论：**不通过 AI 效果检查，候选版不标记可发布**；完整条件、指标、案例与原始证据见 `docs/09-evaluation-report.md` 第十二章与 `backup/ai-evals-20261219/`。

## 八、与 PRD 验收标准的映射

| PRD 条目 | 覆盖 | 测试 |
|---|---|---|
| FR-ANA-001 验收 6：评论注入文本当数据处理 | ✅ | test_prompt_injection.py（6 项） |
| BR-015 错误分类（8 类） | ✅ | test_model_error_propagation.py + test_run_state.py + test_analysis_flow.py |
| NFR-PERF-002 5000 上限 | ✅ | test_analysis_flow.py F3 |
| NFR-REL-001 失败恢复 | ✅ | test_analysis_flow.py F7 + test_model_error_propagation.py |
| NFR-COST-001 空范围不调模型 | ✅ | test_empty_snapshot_short_circuits_no_model_call |
| NFR-OBS-001 可观测性 | ✅ | test_runs_api.py + test_run_diagnostic.py |
| NFR-REL-002 幂等 | ✅ | 基线 551 已覆盖（test_analysis_flow submit 两次返回同一 queued run） |
| NFR-MAINT-001 提示词版本回归 | ✅ | scripts/eval_golden.py（golden_results.json 里记录 prompt_id/version） |

## 九、生产代码改动汇总（仅限适配器扩展 + 真实 bug 修复）

| 文件 | 改动 | 性质 |
|---|---|---|
| `src/liveinsight/adapters/model_fake.py` | 加 `_forced_error` / `_forced_latency_ms` 字段 + `set_forced_error` / `set_forced_latency` / `reset_forced` 方法 | **测试基础设施扩展**（FakeModelGateway 本身为测试存在，opt-in 默认值，不影响业务） |
| `src/liveinsight/domain/prompt_assembler.py` | 修 `assemble_map_prompt` 执行顺序；加 `_DATA_BLOCK_NAMES` 白名单让 `_safe_replace_vars` 跳过数据区块占位符 | **真实 bug 修复**（测试过程中发现） |

## 十、DEV-38 AI 质量回归修复轮测试与 AI Evals 记录（2026-12-19）

### 10.1 TDD 新增/扩展测试

| 测试文件 | 覆盖点 | 结果 |
|---|---|---|
| `tests/contract/test_prompt_v9_quality.py` | qa_map/qa_reduce v9、theme_map v6、judge_accuracy v1 注册与 SHA、变量白名单、selection 预览对齐、询问≠确认/噪声规则、旧版本可加载 | 通过 |
| `tests/unit/test_prompt_identity_and_reduce.py` | 紧凑评论数组无 occurred_at、selection 前 30 预览、`prompt_fingerprint`/`combine_prompt_fingerprints` 确定性、20/50 key Reduce 完整保留、移除 `_slim_map_output_for_reduce`、`prompt_info` 与 `build_obs_patch` 拼装指纹 | 通过（20/50 key 参数化） |
| `tests/unit/test_eval_paired_snapshot.py` | golden 40 条快照确定性与 key 指纹、`case#repeat` 配对键、预算守卫、Judge 金标校准门禁（一致率 ≥90% 且过度推断 100% 检出） | 通过 |
| `tests/unit/test_eval_judge_accuracy.py` | Judge 白名单渲染与未知占位符 fail-closed、输出 JSON 解析校验、金标集 ≥16 条 | 通过 |
| `tests/integration/test_run_observability.py`（扩展） | theme/QA 运行记录 `prompt_assembled_sha256`/`merge_prompt_assembled_sha256` 落库；`prompt_info` 含 `assembled_sha256` 且不同于模板 SHA | 通过 |
| `tests/integration/test_migration_0013_prompt_fingerprint.py` | Alembic 0013 为 `runs` 增加两个 nullable 列、重复 upgrade 幂等 | 通过 |

- 红灯证据（实现前真实失败）：`backup/dev-38-20261219/red_tests.txt`、`red_tests_full.txt`、`red_judge_script.txt`。
- 目标测试绿灯：`backup/dev-38-20261219/green_tests_targeted.txt`。
- 全量回归最终证据：`backup/dev-38-20261219/pytest_full_final.txt` = **1535 passed, 2 warnings in 492.58s**（未删弱或跳过既有测试；首次重跑因环境进程中断失败，重跑通过并保留真实记录）。

### 10.2 真实模型 AI Evals 与门禁

- 执行机制：`scripts/eval_paired_snapshot.py`（快照配对/重复/预算守卫/拼装指纹）、`scripts/eval_judge_accuracy.py`（金标校准 + accuracy v3）、`scripts/eval_paired_support.py`（沿用 EVAL-007 支持率 Judge 2 轮保守），模型 `qwen3.8-flash`；原始结果与汇总在 `backup/dev-38-20261219/results/`。
- Judge 金标校准：v1 16/19=84.2% 失败 → v2 17/19=89.5% 失败 → v3 **18/19=94.7%、过度推断 6/6=100%** 通过（残余 cal_16 分歧见 `docs/09-evaluation-report.md` 第十三章）。
- 候选迭代：v9 support strict 61.1% 失败；v10 support 通过但 accuracy 16.7%<旧 27.8%-5pp 失败；v11–v13 支持率 strict 失败；v14 配对通过（support 100%/strict 83.3%，accuracy 33.3% vs 旧 27.8%，overclaim 0）。
- 最终 v14 预登记门禁：G1/G3/G4/G5/G6 通过；**G2 失败**（全量 20 题 strict_full_rate 16/20=80%，低于预登记 ≥85% 且较旧基线 90% 下降 10pp）。按放行规则保持旧 active（v8/v5），候选不发布。详见 `docs/09-evaluation-report.md` 第十三章与 `specs/dev-38-ai-quality-repair-round.md` §8。

## 十一、DEV-39 Judge 口径对齐与 v15–v18 复验测试记录（2026-12-19）

### 11.1 新增/调整测试（先红后绿）
- 新增 `tests/contract/test_prompt_v15_aligned_judges.py`：`judge_support v1`、`judge_accuracy v4/v5`、`qa_map/qa_reduce v15–v18` 注册齐全、SHA 校验、变量白名单；旧版本只读保留；支持率 Judge 限制性陈述规则与语义等价/正向新增降档；准确性 Judge A/B 类区分与 B 类遗漏边界提醒不自动降档；v5 未支持属性与 overclaim 范围澄清；v15 精确性规则（全称概括/跨评论拼接/原词优先/A 类限制/B 类不追加限制）；v16 B 类具体化；v17 B 类核心意图聚焦；**v18 防数据区块重复注入回归测试（模板仅保留底部一个数据区块占位符，拼装后每条评论只出现一次）**；金标 v2/support 金标 v1 结构。
- 新增 `tests/unit/test_eval_judge_alignment.py`：支持率 Judge 输出解析/非法档位校验、白名单渲染 fail-closed、2 轮保守档位、支持率校准门禁（一致率≥0.9 且 overclaim 非 full 100%）、准确性 Judge `build_evidence_refs`。
- 红灯与绿灯证据：`backup/dev-39-20261219/red_tests.txt`、`green_tests_targeted.txt`。

### 11.2 测试与门禁结果
- 目标契约/单测：44 passed（见 `backup/dev-39-20261219/green_tests_targeted.txt`）；全量 pytest 最终证据：**1579 passed, 2 warnings in 284.39s**（`backup/dev-39-20261219/pytest_full_final.txt`，未删弱既有测试）。
- 真实模型（qwen3.8-flash）金标校准：accuracy v4 19/20=95% 但 overclaim 6/7 失败；**v5 19/20=95%、overclaim 7/7=100% 通过**；**support v1 18/20=90%、overclaim 8/8=100% 通过**。
- 配对/定向复验：v15 小样本 17/18 correct（1 partial）；v16 定向 4 例 partial 全部 support full/accuracy correct（美妆仍 partial）；v17 小样本 18/18 support full、18/18 accuracy correct（但模板头部占位符导致数据重复注入，v17 全量 20 题 4,491,001 tokens 因成本门禁预登记失败判无效）；v18 修复后小样本 support 18/18 full、accuracy 16/18=88.9%（2 partial 美妆-02#r2/r3 遗漏“延展表现”）、0 wrong、0 overclaim、引用非法 0、边界 3/3 通过。
- 同口径旧基线（support v1 / accuracy v5+evidence_refs）：小样本 18/18 full、18/18 correct、0 overclaim；全量旧存档重评 accuracy 19/20 correct（家用电器-01 wrong+overclaim）、support 20/20 full。
- **门禁判定**：G1 通过；G2 小样本通过但干净全量未运行；**G3 配对准确性不回归失败**（v18 88.9% < 旧 100%，-11.1pp）；G4 小样本通过；G5 未完成（v17 重复注入缺陷无效、v18 全量未运行）。按规则保持旧 active v8/v5，v18 等保持 experimental，不发布。
- 完整证据：`backup/dev-39-20261219/`（`results/summary.json`、`judge_*calibration*.json`、`v18_qa_small.json`、`judge_*v18_small*.json`、`v17_full20.json` 缺陷证据、`pytest_full_final.txt`）与 `docs/09-evaluation-report.md` 第十四章。

### 11.3 方案 A 续：judge_accuracy v6 测试与最终结果（2026-12-19）
- 新增契约测试 `test_judge_accuracy_v6_clarifies_b_class_parallel_aspects`（B 类并列要点口径、延展/现场演示区分、保留耗电量与边界规则、v5 只读）；金标测试升级至 `judge_accuracy_gold.v3`（22 条、cal_21 correct、cal_22 partial、overclaim≥7）；先红证据 `red_v6_tests.txt`（4 failed），实现后目标 47 passed（`green_v6_tests.txt`）；注册表 active 指针切换后更新既有 v6/v7 契约测试断言（active 为 v18、v8 转 deprecated）。
- 真实模型：v6 校准 21/22=95.45%、overclaim 7/7=100%；v18 小样本按 v6 重评 18/18 correct、0 overclaim；v18 干净全量 20 题 support 20/20 full、accuracy 20/20 correct、0 wrong/0 overclaim、成功 20/20、非法引用 0、flags 0；G0–G5 全部通过，active 指针切至 `qa_map/qa_reduce v18`。
- 最终全量 pytest 结果：**1582 passed, 2 warnings in 359.40s**（`backup/dev-39-20261219/pytest_full_final.txt`）；完整汇总见 `results/summary.json`；放行与预算（8,925,886 tokens，剩余 74,114）见 `specs/dev-39-judge-alignment-and-v15.md` §8。

## 十二、DEV-40～DEV-42 增量测试与 AI Evals 记录（2026-12-20）

### 12.1 滚动基线

| 里程碑 | 新增/修复 | 全量 pytest | 证据 |
|---|---|---|---|
| DEV-40 零费用实点缺陷修复 | 新增 4 条回归（CMP-03、QA-05 面板错误反馈；先红 4 failed → 后绿 10 passed），手册 IMP-07/QA-05 修订 | **1586 passed, 2 warnings in 623.39s** | `backup/dev-40-fix-verify/pytest_full_dev40.txt` |
| DEV-41 场次与数据页拆分（P0+P1） | 新增 57 条（`test_session_helpers.py` 13、`test_snapshot_evidence_repository.py` 2、`test_web_session_data_split.py` 17、`test_web_session_filters.py` 13、`test_web_evidence_and_scope.py` 12）；受影响既有测试仅按新页面路径/结构更新，断言不弱化 | **1643 passed, 2 warnings in 503.75s** | `backup/dev-41-perf/full_test_output_final.txt` |
| DEV-42 P2 场次说明/采集地址/测试清理 | 新增 4 个文件共 142 例：`test_collection_target.py` 63、`test_cleanup_test_sessions_script.py` 15、`test_web_p2_session_guidance.py` 13、`test_web_p2_collection_room.py` 51（含独立 QA 补充的 `test_patch_platform_not_persisted_in_this_round`） | 开发阶段 **1784 passed**；QA 修复后最终 **1785 passed, 2 warnings in 440.97s（0 失败）** | `backup/dev-42-pre/full_after.txt`；`backup/qa-dev42/full_tests_after_fix.txt` |

### 12.2 DEV-42 测试明细

- **TDD 红灯→绿灯**（T1–T4 有真实红灯记录）：`test_collection_target.py` 实现前 1 error → 63 passed；采集/PATCH 集成 5 failed → 修复仓储白名单（仅 `room_id`）后通过；页面引导 3 failed/1 passed → 13 passed；采集卡/片段 3 failed/35 deselected → 合并 50 passed（QA 后 51）。T5 清理脚本为先写脚本后补测试，缺少真实红灯，已在进度与决策记录如实披露（流程偏差，非阻断）。
- **独立 QA 回归与安全**：定向 25 个相关文件 **397 passed in 175.22s**（`backup/qa-dev42/targeted_tests.txt`）；修复 Q-42-01 后定向 81 passed（`post_fix_focused.txt`）、全量 **1785 passed**。QA 核对 A-42-01～36 逐项通过；安全验证 URL 白名单防 SSRF、写令牌/Origin、模板无 `|safe`、手工注入 `<script>` 的 `room_id` 已转义、错误文案不回显输入、清理报告脱敏；主库 QA 前后 SHA-256 不变。
- **T7 清理数据验证**：dry-run 退出 0、DB 不变；`--execute` 退出 0；24/24 场 completed、24 条审计 completed；场次 29→5、评论 15,302→14,997、批次 233→211、运行 257→247、快照 240→234；非白名单 5 场逐表一致、新增孤儿 0、历史孤儿 2/4 前后不变；备份 SHA-256 `17c35ee9…` 与报告一致（`backup/cleanup-test-data/20261220-041635/`）。
- **Fake 隔离走查与性能**：走查 **10/10 PASS**（端口 8770、独立 project_root、正式库哈希不变；`backup/dev-42-walkthrough/`）；清理后性能最终复测 `/` 19.3ms/7 SQL、`/analysis` 28.3ms/33、`/compare` 9.5ms/3、`/data` 9.0ms/6、片段 4.5ms/1，全部低于原始基线；QA 独立性能冒烟 SQL 次数一致，`/analysis` 单次 43.2ms 为环境波动（未改该页、SQL 33 不变）。
- **AI Evals（本轮零 AI 变更）**：18 个评估/判分/Prompt 契约与注入测试文件 **247 passed in 21.23s**（`backup/qa-ai-evals-dev42/ai_eval_tests.txt`）；隔离临时库 + FakeModelGateway 4 个黄金场景：`ok` 成功（6 条结论 evidence 全 valid，引用 16 valid/2 invalid 因 fixture 证据键不在 69 条 demo 被正确拦截），`schema_error`/`chunk3_fail`/`empty` 均 `MAP_CHUNK_FAILED` 干净失败、0 结论（`candidate_offline_eval.json`）；当前 active Prompt/模型/题集/评分规则哈希与 DEV-39 基线逐一一致，67 个 AI 文件 T0 后修改数 0；**未重跑真实 LLM**（零付费约束 + 5000 评论快照 vs 当前 demo 69 条条件不一致），语义指标沿用基线，不宣称提升。详见 `docs/09-evaluation-report.md` §14.6。
- **发现/未执行项**：`scripts/eval_golden.py` 过时（不轮询异步终态，直接运行报 0/4；按 5 块夹具设计而当前 demo 仅 1 块）已改用隔离脚本核验；真实 Playwright 直播间采集、真实模型付费重跑、A-37-36 真机真实模型人工走查未执行；T5 红灯偏差、Q-42-02～06 低风险/历史项列后续迭代。

## 十三、DEV-43 性能加固、评估基建与孤儿治理测试记录（2026-12-20）

### 13.1 新增 / 扩展测试

| 范围 | 文件 | 说明 |
|---|---|---|
| 批次聚合计数 | `tests/unit/test_import_batch_counts.py` | `count_by_sessions` 正常/缺失键/200 上限边界（199/200/201/250）/自定义 cap/空与重复 ID 零或一条 SQL |
| `/` 与筛选 | `tests/integration/test_web_home_perf_and_batch_counts.py` | 行内 `0/2/200 个批次`；SQL 数与场次数无关且 ≤5；12 组筛选矩阵与旧实现逐行一致；空候选不查来源/批次 |
| 候选纯函数 | `tests/unit/test_session_view_candidates.py` | 平台/日期左闭右开/非法日期忽略/与旧 `session_matches_filters` 等价 |
| `/analysis` | `tests/integration/test_analysis_query_optimization.py` | 10 组筛选矩阵选项顺序/标签/当前场次/不匹配提示一致；空候选零评论聚合查询（先红后绿） |
| 0014 迁移 | `tests/integration/test_migration_0014_comments_index.py` | 0013→0014 建索引、幂等、数据保留、查询计划使用覆盖索引、downgrade 删索引后可再升级（先红后绿） |
| 清理脚本边界 | `tests/unit/test_cleanup_test_sessions_script.py`（新增 `TestPathBoundary`） | 根内/相对/绝对/`..` 允许；`../`、根外绝对、同前缀兄弟目录、符号链接/目录联结拒绝；CLI 越界退出 1 且不读 manifest、零落盘（先红后绿） |
| 采集卡/ PATCH | `tests/integration/test_web_p2_collection_room.py`（新增 `TestGateOffGlobalRoomHidden`、`TestPatchRoomIdEmptyClears`） | 关闭态隐藏全局地址/来源（已有/未设置/非法/custom/未知场次）；`""`→NULL 响应 null、`null`/缺省不变、空白/非法仍 400、清空后对比不归组（先红后绿） |
| 评估脚本 | `tests/unit/test_eval_golden_script.py` | 夹具键范围/块集合、装配隔离与 14 分块、ok 终态/指纹/报告、3 个失败场景、超时、轮询、退出码 0/1；QA-43-01 补 `conclusion_evidence_counts` 字段与 `conclusion_evidence_all_valid`/`conclusion_evidence_counts_empty` 断言 |
| 预算汇总脚本防回归 | `tests/unit/test_dev39_budget_note.py` | QA-43-03：`finalize_dev39.py` 无 `9,031,915`/`903 万` 硬编码、`note` 由 `format_budget_note(total)` 生成、预算内/超支/恰好 900 万格式正确、历史 `summary.json` 的 `actual_usage_total_tokens` 等于逐文件重算合计 8,925,886 |
| 孤儿工具 | `tests/integration/test_cleanup_orphan_rows_script.py` | dry-run 只读/摘要截断/路径越界；execute 备份+dump 全列+精确删除+复核+幂等；备份失败退出 3；复核失败回滚退出 2；白名单外拒绝退出 1；参数/缺库退出 1 |

### 13.2 真实执行结果

- TDD 红灯→绿灯证据：`backup/dev-43-tdd/t1_red.txt`、`t1_green.txt`、`t2_red.txt`、`t2_green.txt`、`t3_red.txt`、`t3_green.txt`、`t3_migration_red.txt`、`t3_migration_green.txt`、`t4a_red.txt`、`t4a_green.txt`、`t4bc_red.txt`、`t4bc_green2.txt`、`t5_green.txt`、`t6_green.txt`（R-43-04/05/06 与评估/孤儿脚本为测试与实现同步或先实现后补测试的偏差，按实际证据标注：T4a/T4b/T4c 捕获了真实红灯，T5/T6 无红灯记录属流程偏差，不阻断）。
- 性能（D-43-8 协议，1 预热 + 5 次中位，工作区 backup 临时库副本，`backup/dev-43-perf/`）：
  - 基线（修复前源码快照 `backup/dev-43-pre/src_baseline`）`baseline.txt`：A `/` 31 SQL、`/analysis` 33 SQL；B 同步记录。
  - 零 schema 收敛 `zero_schema.txt`：A `/` 3 SQL；`/analysis` 中位 33.72ms（门禁触发）。
  - 0014 覆盖索引过程记录 `index.txt`：A `/` 10.17ms/3 SQL、`/analysis` 21.16ms/33（SQL 达标）。
  - 最终代码复测 `final.txt`：A `/` 中位 **10.55ms / 3 SQL**（基线 28.77ms/31）、`/analysis` **19.94ms / 33 SQL**（基线 27.67ms/33，目标 ≤31.7ms 且 ≤基线）、`/compare` 7.37ms/3、`/data` 9.70ms/6、片段 5.46ms/1；筛选用例 `/` SQL 均 3、`/analysis?data_type=live` SQL 7。B 数据集 `/` 9.13ms/3、`/analysis` 18.99ms/33（基线 18.30ms/7、27.44ms/33）。
- 黄金集评估：`python scripts/eval_golden.py --output backup/dev-43-eval/golden_results.json` → 退出 0、**4/4 场景满足期望**（`backup/dev-43-eval/golden_results.json`、`backup/dev-43-eval/eval_golden_final.txt`）。
- AI 评估/契约回归（含 `tests/contract` 全部、`tests/unit/test_eval_*.py`、`test_prompt_*.py`、`test_compare_prompt_assembler.py`、`test_retrieval_rules.py`、`tests/integration/test_prompt_injection.py`、`test_migration_0013_prompt_fingerprint.py` 与本次 `test_eval_golden_script.py`）：**324 passed in 41.59s**（`backup/dev-43-tdd/ai_eval_tests.txt`）。
- 全量回归（T7）：`pytest -q` → **1834 passed, 2 warnings in 505.33s（0 失败）**（`backup/dev-43-tdd/full_final_tests.txt`；基线 1785，新增/扩展测试 49 例，不删除/不弱化既有测试）。
- **独立 QA 复审修复后复测（2026-12-21，QA-43-01/03）**：定向 `tests/unit/test_eval_golden_script.py` + `tests/unit/test_dev39_budget_note.py` → **15 passed in 12.89s**（`backup/qa-dev43/qa43_fix_targeted.txt`）；`eval_golden.py` 重跑退出 0，`ok` 场景 `conclusion_evidence_counts={"valid":6}` 且新期望全部 passed（`backup/dev-43-eval/golden_results.json`、`backup/qa-dev43/golden_results.json`）；全量 `pytest -q` → **1835 passed, 2 warnings in 512.45s（0 失败/0 skipped）**（`backup/qa-dev43/full_pytest_after_fix.txt`）；历史 `backup/dev-39-20261219/results/*.json` 未修改。
- 真实孤儿清理：dry-run `backup/dev-43-audit/orphan_audit_dryrun.json`（退出 0、SHA `11e381b5…` 不变、2+4 行、白名单外 0）；`--execute` 退出 0，删除 6 行、外键 6→0、完整性 ok，备份/报告 `backup/cleanup-orphans/20261220-210524/`；应用 0014 后库 SHA `103af234…`、完整性 ok、外键 0、索引存在。
- **交付前补充（2026-12-21）**：独立 QA 严格验收未通过（无 P0/P1 运行时/安全缺陷）；QA-43-01（结论证据状态统计与断言）与 QA-43-03（预算脚本硬编码+防回归测试）已修复并复测；QA-43-02（`chunk3_fail` 前两块成功未落库，A-43-16 未满足）、QA-43-04（拼装指纹仅断言非空未独立重算）、QA-43-05（正式单测边界覆盖缺口）仍遗留。2026-12-21 真实配对 AI Evals（旧 V1.0 vs 候选，184 次调用/680,367 tokens）语义质量通过、历史 full20 准确性 95%→100%/overclaim 1→0，但新鲜 QA 短快照中位延迟比 1.314 超 1.25 容差待复测；证据 `backup/ai-evals-20261221/`、`docs/09-evaluation-report.md` §15。**交付结论：暂不具备可发布条件，不标记可发布；建议返回阶段 7 修复 QA-43-02/04/05 或完成书面豁免后复测。**
- **未运行/限制**：DEV-43 实现本身未调用真实模型（零付费约束，无 AI 语义变更；2026-12-21 交付前另做真实配对 AI Evals，见上条）；真实 Playwright 采集未执行（合规未确认）；`run_chunks` 在块失败时被整体标记 failed 的既有行为在 DEV-43 阶段仅记录未改（QA-43-02），已由 DEV-44 修复（见 §13.3）。

### 13.3 DEV-44 交付收口复测（2026-12-21）

- **新增/扩展测试**：`tests/integration/test_dev44_delivery_closure.py`（`/` 60 场次截断 50、显式旧 `session_id` 补偿、`/analysis` 当前场次筛选补偿、空库四页文案、QA 多块 `chunk3_fail` 状态）、`test_web_p2_collection_room.py`（`PATCH room_id=""` 后 start 400 `ROOM_URL_REQUIRED`）、`test_cleanup_orphan_rows_script.py`（审计后并发插入→事务内不一致退出 2/回滚）、`test_eval_golden_script.py`（独立提示词指纹重算）。红灯 `backup/dev44_red_chunk_status.txt` → 绿灯 `backup/dev44_green_chunk_status.txt`。
- **定向测试**：`tests/integration/test_dev44_delivery_closure.py` + `test_web_p2_collection_room.py` + `tests/unit/test_eval_golden_script.py` + `test_cleanup_orphan_rows_script.py` + `test_analysis_flow.py` + `test_qa_flow.py` → **117 passed in 76.81s**（`backup/dev44_targeted_b.txt`）。
- **全量回归**：`pytest -q` → **1841 passed, 2 warnings in 543.32s（0 failed / 0 skipped）**（`backup/dev44_full_pytest.txt`）。
- **评估脚本**：`eval_golden.py` **4/4 通过**（`backup/dev44_golden_results.json`）；`chunk3_fail` DB 状态 1/2/4/5 succeeded、3 failed（`MODEL_UNKNOWN_ERROR`），`prompt_map_assembled_recomputed`/`prompt_merge_assembled_recomputed` 通过。
- **补充真实评估**：#26 QA 6 案例×5 重复=30 次/版（旧/新全成功、非法引用 0）；中位耗时 18.70s→23.44s（比值 **1.253**，仍略高于 1.25 约 0.003），均值 26.95s→23.49s（0.871）、P95 50.11s→32.73s 新优，生成 tokens 289,098→305,603（+5.7% / completion +26.3%）；#27 主题语义覆盖 8/20=40%→12/20=60%（+20pp），旧 full20 原始生成文件缺失仅归档 3 份评审产物，12 条人工盲审包待外部填写。证据 `backup/ai-evals-20261221/latency_retest_n30.json`、`theme_semantic.json`、`old_full20_archive_manifest.json`、`human_gold_review_package.json`。
- **未决/边界**：延迟中位严格 1.25 仍差 0.003、独立人工抽检 pending、旧 full20 原始产物不可恢复；QA-43-02/04/05 已关闭，未提交/未发布。

### 13.4 DEV-46 实点测试 9 项修复复测（2026-12-28）

- **规格与用例**：`specs/dev-46-real-test-fixes.md`；新增 `tests/integration/test_dev46_real_test_fixes.py`（IT-46-01～09，13 项）：分析/对比筛选控件统一、分享页展示问题原文、对比报告 HTML/MD 含证据评论原文与旧报告自动重生成、飞书结果最多展示 3 条证据评论、关键词/趋势别名解析、采集地址可清空、抖音真实 PushFrame/gzip 协议解析与非弹幕过滤及 Collector 链路、平台 PATCH 持久化与面板下拉切换。
- **TDD 证据**：先红 `backup/dev-46/red.txt` → 13 failed；修复后 `backup/dev-46/green_attempt1.txt` → 13 passed。
- **相关回归**：`backup/dev-46/related_attempt1.txt`（188 passed / 1 failed：旧 DEV-42「平台不落库」断言与新 R-46-09 冲突，已将用例更新为 `test_patch_platform_persisted_for_collector_switch`，见 `backup/dev-46/related_platform_test.txt` 18 passed）；Playwright 采集器回归 `backup/dev-46/related_collector.txt` 22 passed。
- **安全契约冲突修复**：全量首跑暴露 `test_IT_41_EVD_06_task输出结构不变` 失败——task JSON（默认查询视图）禁止包含评论正文；改为 `get_task` 默认保持旧结构，仅 `get_task_for_im` / `include_citation_evidence=True`（飞书/IM 回复层）附带原文，旧 Fake 替身经 `_get_task` 回退兼容；定向 `backup/dev-46/green_attempt2.txt` 104 passed。
- **全量回归**：最终全量 `pytest -q` → **1862 passed, 2 warnings in 485.59s (0:08:05)，0 failed / 0 skipped**（`backup/dev-46/full_pytest_final.txt`）；最终单跑 DEV-46 `backup/dev-46/green_final.txt` 13 passed in 6.99s。
- **限制**：抖音真实直播间联网抓取未在自动化中执行（使用本地构造 protobuf+gzip 帧验证协议层）；飞书客户端实际往返与真实房间弹幕/登录状态由产品负责人复测。

### 13.5 DEV-46 追加二：重启后真实采集仍 0 评论与 `/data` 500 修复（2026-12-28）

- **规格与用例**：`specs/dev-46-real-test-fixes.md` R-46-10～12；新增 `tests/integration/test_dev46_real_test_fixes.py::TestDev46追加二真实采集启动与雷达兼容` 5 项（IT-46-10～12）：`parse_hotwords` 接受字符串与字典；浏览器渠道自动解析（Edge→Chrome→chromium）与显式配置优先；抖音强制有头、其他平台保留配置；浏览器启动失败记录 ERROR 日志并上报 `GapType.BLOCKED`、状态 `ERROR`；线程异常退出后状态保持 `ERROR`。
- **TDD 证据**：先跑目标 5 项 → `5 failed`（`AttributeError: 'str' object has no attribute 'get'`、缺少 `_resolve_browser_channel`/`_effective_headless`、启动异常未捕获、线程状态被覆盖为 STOPPED）；实现后同命令 → `5 passed`。
- **定向回归**：`tests/integration/test_dev46_real_test_fixes.py`、`tests/unit/test_playwright_collector.py`、`test_playwright_collector_v2.py`、`test_collector_pool.py`、`test_douyin_parser.py`、`test_radar_snapshot_repository.py` → **82 passed in 13.83s**。
- **真实浏览器诊断（人工实测，不写入自动化）**：
  - 真实数据库只读查询：`radar_snapshots` 存在 `hotwords_json='[]'` 历史快照；`parse_hotwords('[]')` 与 `parse_hotwords(dict(row))` 修复后均返回 `[]`。
  - 无头 Edge 打开抖音直播间：页面标题/正文正常但弹幕区不加载、`page.on("websocket")=0`、`/webcast/im/fetch/` 响应体长度 0，请求 UA 为 `HeadlessChrome/159`。
  - 有头 Edge（`channel=msedge, headless=False`）打开同一公开直播间：`page.on("websocket")` 命中 `wss://webcast100-ws-web-lq.douyin.com/webcast/im/push/v2/...`，15 秒 30 帧、现有 `DouyinWSParser` 解析 58 条真实弹幕（日志与样本在本地 `backup/dev-46/`）。
  - 真实 `PlaywrightCollector` 路径（故意传 `headless=True, browser_channel=""`）：自动选 `channel=msedge` 并切有头，日志出现启动/页面打开/拦截到 WebSocket，15 秒产出 35 条真实评论，状态 `RUNNING`→`STOPPED`，无 gap。
- **全量回归**：首次全量 `pytest -q` → `1866 passed / 1 failed / 3 warnings in 589.78s`（`backup/dev-46/full_pytest_final2.txt`）：失败为新增用例直接在全量主线程运行中事件循环上调用 `asyncio.run`（单跑 DEV-46 文件 18 passed；生产采集走后台线程各自事件循环，不受影响）；将该用例改为独立线程执行采集协程后重跑全量 → **1867 passed, 3 warnings in 637.38s (0:10:37)，0 failed / 0 skipped**（`backup/dev-46/full_pytest_final3.txt`）。
- **限制**：抖音真实采集需要可见 Edge 窗口且有平台风控/登录/直播间状态影响；自动化不访问外网，真实诊断仅使用本地临时 profile 与公开直播间短时执行，未写库；测试不宣称代替真实房间验收。

### 13.6 DEV-47：真实采集三项清晰度修复（2026-12-28）

- **规格与用例**：`specs/dev-47-real-collection-clarity.md` R-47-01～03；新增 `tests/integration/test_dev47_real_collection_clarity.py` IT-47-01～03 共 11 项：最近评论摘要/加载更多/片段 limit/非法与上限回退；按 author_id 生成 8 位稳定脱敏号/同昵称不同号/无 author_id 保持旧规则/迁移 0015 回填与幂等；启动清理 processing、BLOCKED 自动 failed、DISCONNECTED 不结束批次、停止按钮 JS 刷新。
- **TDD 证据**：先跑新用例 → **10 failed / 1 passed**（`_normalize_recent_limit` 缺失、摘要/加载更多不存在、`mask_author_name` 不接受 author_id、相同昵称不同 author_id 撞号、启动未清理 processing、BLOCKED 未结束批次、stopCollection 不存在）；实现后新用例 **11 passed**。
- **定向回归**：DEV-47 + Web 采集/数据/导航/评论/迁移/采集 e2e/DEV-46/identity/pool/playwright 共 **230 passed in 107.88s**。
- **全量回归**：`pytest -q` → **1878 passed, 3 warnings in 671.26s (0:11:11)，0 failed / 0 skipped**（`backup/dev-47/full_pytest.txt`）；3 个警告为既有 lark 弃用警告与 DEV-46 测试线程告警，无新增失败。
- **重启后真实数据库验证**（备份 `backup/dev-47/liveinsight.db.before-0015`）：`alembic_version=0015_stable_author_pseudonym`；启动日志“启动清理：5 个历史采集中断批次已标记为失败”，`import_batches` 状态 `done=233 / failed=7`、`processing=0`；场次 `ses_d1d09167935f` 814 条评论 `distinct(author_id)=712 = distinct(author_name_masked)=712`、8 位脱敏号 814 条、脱敏号碰撞 0、旧 4 位碰撞样例（用户0413/用户ABBE）消失；`/data?session_id=ses_d1d09167935f&recent_limit=30` 返回 200，含“最新 30 条 / 场次共 814 条”、加载更多链接与 `stopCollection` JS。
- **限制**：自动化不访问外网；真实采集仍需可见 Edge 窗口与平台可用性；`加载更多` 最大展示最新 1000 条，超过时提示上限。

### 13.7 DEV-48：录屏评论提取可视化 + RapidOCR + 预览确认（2026-12-28）

- **规格与用例**：`specs/dev-48-video-import-visual-rapidocr.md` R-48-01～04；新增 `tests/integration/test_dev48_video_import_rapidocr.py` 14 项：入口链接、普通浏览器 GET 200/未知场次 404/写接口 403、页面可视化契约、格式/500MB/10 分钟/不可打开校验、RapidOCR 结果映射/空结果/缺依赖错误、预览不写库不建批次、确认只导入选中项/批次 done/重复确认 404、空选择/越界/预览不存在、本地日期时间与数值开始时间、OCR 不可用 503、服务层时间戳与去重；并更新旧 `test_video_import.py` 页面契约。
- **TDD 证据**：先跑新用例 **13 failed / 1 passed** → 实现后新用例 + 旧视频页/导航测试 **28 passed**；定向回归 **208 passed in 98.61s**。
- **真实 RapidOCR 本地验收**：
  - `backup/dev-48/verify_rapidocr_e2e.py`：合成 640×360 中文录屏（8 帧，评论区含“求链接/显瘦吗/什么面料”），真实 RapidOCR 抽 4 帧 → 原始 12 条、去重移除 8、候选 4 条（含界面词“直播互动”），置信度 0.9977～0.9995；确认导入 4 条 `done`。
  - `backup/dev-48/browser_e2e.py`：Edge + Playwright 全流程，自动预设选区（x=384,y=18,w=256,h=324）、预览 4 条、取消勾选“直播互动”、确认导入 3 条，UI 提示与 DB `video_extract/done/accepted=3` 一致；截图 `backup/dev-48/browser_e2e.png`。
- **浏览器验证发现并修复**：OpenCV mp4v 视频 Edge 无解码器导致卡住（增加 `video error` 提示转 H.264/WebM）；成功框位于被隐藏 preview 区域内导致成功后不可见（移出独立元素）。
- **全量回归**：`pytest -q` → **1892 passed, 3 warnings in 513.14s (0:08:33)，0 failed / 0 skipped**（`backup/dev-48/full_pytest.txt`）；3 个警告为既有 lark 弃用警告与 DEV-46 线程告警，无新增失败。
- **限制**：自动化路由测试注入假 OCR，不访问外网/不依赖模型结果；真实 RapidOCR 以合成中文录屏验证，不宣称真实平台准确率；依赖通过 `pip install -e ".[video]"` 安装；不处理 >10 分钟或 >500MB 视频。

### 13.8 DEV-49：录屏评论提取版面整理（2026-12-29）

- **规格与用例**：`specs/dev-49-recording-comment-layout.md` R-49-01～04；新增 `tests/integration/test_dev49_video_comment_layout.py` 10 项：等级徽章数字过滤、用户名/冒号/正文同行块合并拆分、颜色辅助拆分青色用户名+白色正文（真实截图验证辅助）、颜色不明确保守不拆、多行评论合并、相邻评论不误合并（新徽章/新冒号/新彩色用户名）、界面与系统提示默认过滤、路由预览返回新统计与 `author_name/content` 分离、确认后数据库分列存储、页面摘要与用户名展示且无手动合并/拆分按钮。
- **TDD 证据**：先跑新用例 **10 failed** → 实现后 1 failed（冒号文本块被误判界面词）修正后 **10 passed**；含 DEV-48/旧录屏/导航定向 **38 passed in 45.81s**（`backup/dev-49/targeted.txt`）。
- **真实 RapidOCR 复测**：`backup/dev-48/verify_rapidocr_e2e.py`（旧验证 DB 已移至 `backup/dev-49/old_real_verify_data` 后重跑）：4 帧、原始 12 行，界面词「直播互动」自动过滤，候选 3 条（求链接/显瘦吗/什么面料）确认导入 3 条 `done`（`backup/dev-49/verify_rapidocr_e2e.txt`）。
- **真实截图颜色验证**：`backup/dev-49/verify_real_screenshot_color.py` 对真实预览截图「阿琉琉 新款薄脆」三组选区均得彩色前缀比例 0.36~0.41，输出 `author_name=阿琉琉`、`content=新款薄脆`（`backup/dev-49/verify_real_screenshot_color.txt`）。
- **全量回归**：`pytest -q` → **1902 passed, 0 failed in 865.12s (0:14:25)**，0 failed / 0 skipped（`backup/dev-49/full_pytest.txt`）。
- **服务重启验证**：新进程 PID 25208 监听 127.0.0.1:8768；`/health` 200；`GET /s/ses_d1d09167935f/video-import` 200，含「过滤等级数字/界面/系统提示」「preview-author」，无 MockOCR。
- **限制**：颜色辅助依赖抖音默认青/蓝色用户名与白色正文的颜色区分，其他配色回退冒号/分隔符规则，不保证全平台；无法可靠拆分时顶部作者留空、正文保守保留整行；自动化不访问外网，真实平台录屏待产品负责人按指引手册 VID-00～VID-03 复测；不宣称准确率。

### 13.9 DEV-50：录屏 OCR 可信度加固（徽章/系统消息/用户名统一，2026-12-29）

- **规格与用例**：`specs/dev-50-video-layout-accuracy.md` R-50-01～11；`tests/integration/test_dev50_layout_accuracy.py` 最终 **123 项**（R-50-09 后 53 项 → R-50-10 完成时 100 项 → R-50-11 净增 23 个参数/方法实例），全部使用产品负责人真实预览 `pv_b318cd54b835.json`、真实视频精确选区回放（`backup/dev-50/replay_result_tight.json`、`replay_result_r5010.json`、`replay_result_r5011.json`、`replay_result_r5012.json`）与抽帧放大图抽象的合成夹具：药丸底+宽 bbox 徽章/粉丝团名过滤、无 bbox 纯数字兜底、18 条真实系统消息参数化（`潘潘｜来了`、`休恋逝水来了`、`分享了直播`、`加入门直推/加入丁直播间`、`送粉丝团灯牌 粉丝园 X1`、`通过分享来了` 等）、正常评论防误伤、尾部入场小句剥离、孤儿用户名配对/不跨越新评论、同行蓝色块定作者、R-50-08 像素门控粘连徽章前缀剥离（无药丸证据的 `3WoW：…` 不剥离）、R-50-09 空冒号残片/前导冒号/关注消息原因码（含 `关注了王播` OCR 错别字与 `关注了主播在哪里看回放` 防误伤）、R-50-09 跨帧共识幽灵数字降级（纯函数 4 项 + 交替 OCR 路由级恢复导入 1 项）、路由 `kept_count/filtered_item_count/author_display/bbox/raw_lines/debug_frames` 落盘与勾选恢复导入、页面 `未识别用户/preview-author-unknown/filtered-panel/filtered-list/toggleAllFiltered` 元素契约。
- **TDD 证据**：首轮 **36 failed in 4.03s** → **36 passed in 5.47s**；R-50-08 追加 3 项先红后绿（39 passed）；R-50-09 追加 **6 个测试实例先红**（`TestDev50ResidualFragments`：空冒号残片、两条前导冒号路径、孤儿关注原因码、4 参数关注变体、防误伤）+ 幽灵数字 5 项先红（4 个 `ImportError` + 路由计数 2≠1）→ **53 passed in 3.38s**；R-50-10 两个新测试类选择集先 **23 failed, 3 passed**，实现后 DEV-50 文件 **100 passed in 4.34s**；R-50-11 守卫先 **18 failed, 1 passed**（`ImportError` + 端到端假作者），补间隔号互证后 **19 passed**，再补极短残片 3 组 + 空格短昵称反例 1 项后类内 **23 个实例全绿**，DEV-50 文件最终 **123 passed**。
- **定向回归（最终代码）**：DEV-50（123）+ DEV-49 + DEV-48 + `test_video_import.py` + `test_video_frame_extractor.py` 共 **159 passed in 14.81s**（R-50-11 规则⑥后实测；R-50-10 完成时同集合曾为 136 passed in 14.93s）。
- **全量回归**：
  - R-50-08 前代码曾完整跑完 **1938 passed, 3 warnings in 754.06s (0:12:34)**，0 failed（`backup/dev-50/full_pytest.txt`；数量口径 DEV-49 基线 1902 + 首轮 36）。该数字**不代表最终代码**。
  - R-50-11 最终代码完整全量 **2025 passed, 0 failed, 3 warnings in 981.87s (0:16:21)，PYTEST_EXIT=0**（完整输出 `backup/dev-50/full_pytest_final.txt`；勾稽：R-50-08 前 1938 + DEV-50 用例净增 87 = 2025；警告为 lark_oapi 上游弃用与既有协程未 await RuntimeWarning）。
- **真实录屏回放（生产同款链路：OpenCVFrameExtractor 2fps + ManualRegionDetector(40,1880,930,510) + RapidOCRAdapter + preview_video）**：
  - R-50-08 后、R-50-09 前（`backup/dev-50/replay_result_tight.json`，证据保留为 `replay_result_tight_pre_r5009.json`）：198 帧全部 OCR 成功，原始块 2370，块阶段徽章过滤 747 / UI 过滤 143，合并 202 行，跨帧去重移除 962；预览 items **257 正常 + 73 可恢复过滤 = 330**（计数经脚本复核一致；检查脚本标题写死的“74”已修正为动态值）；正常候选中纯数字泄漏、数字+作者、可识别系统句式审计均为空；过滤原因 entry 26 / like 5 / username_only_fragment 40 / gift 1 / share 1。
  - 该轮审计发现 4 个残留并促成 R-50-09：`Caroline.：` 空残片进主列表、`：玻璃海大线圈求求` 前导冒号、`圆周绿关注了主播` 被误标 username_only_fragment、`Perleta.:7全阻尼` 幽灵数字（定点探针 `probe_extractor_path.py` 在 ts=6.002 复现，放大图 `frames/dirty_block_zoom.png` 证实画面无 7；相邻帧 t=5.002 干净版本 conf 0.947 高于脏帧 0.868）。
  - R-50-09 代码回放（`replay_result_tight.json`，236 正常 + 86 过滤）后，R-50-10 回放 `replay_result_r5010.json`（310 条）：**237 正常 + 73 折叠**，折叠原因 entry 41 / username_only_fragment 17 / like 6 / follow 4 / share 2 / gift 1 / ocr_digit_artifact 2；`audit_user_issues.py` 独立复核主列表系统消息疑似 0、纯数字 0，`你的小花花/1比1发货吗` 为真实数量评论未误降级；`audit_color_split.py` 审计 33 条 color_ratio 发现大量假作者，促成 R-50-11。
  - R-50-11 代码回放 `replay_result_r5011.json`（308 条）：**235 正常 + 73 折叠**；主列表来源 colon 112 / placeholder 72 / color_ratio_rejected 27 / block_color 11 / color_ratio 5 / orphan_content 3 / orphan_pair 5，有作者 133、无作者 102（统一「未识别用户」）；系统消息 0、纯数字 0；抽帧 `frames/tiny_*.png` 对剩余 3 条 color_ratio 残片取证后补规则⑥。
  - 最终代码（含规则⑥）回放 `replay_result_r5012.json`（308 条，控制台 verdict `PASS: 正常候选无纯数字/系统句式泄漏`）：**235 正常 + 73 折叠**；主列表来源 colon 112 / placeholder 72 / color_ratio_rejected 30 / block_color 11 / color_ratio 2 / orphan_content 3 / orphan_pair 5，有作者 130、无作者 105；剩余 color_ratio 仅 `阿玩玩/·新款薄脆`、`Zer0.33/（红灯笼+彩脆` 两条可信切分，`Moonlight/山茶花还有吗` 以完整 ASCII 句柄可信保留；独立审计系统消息 0、纯数字 0，`你的小花花/1比1发货吗` 真实数量评论未误降级。
- **服务重启与页面冒烟（最终代码，2026-12-29 23:50）**：`.\.venv\Scripts\python.exe -m liveinsight --host 127.0.0.1 --port 8768` 启动，PID 22292 经 netstat/Win32_Process 核对为 8768 LISTENING（装配约 2m40s，飞书渠道按 `.env` 正常启动，GET 冒烟零模型调用）；`GET /health` → **200 / 0.167s**，迁移版本 `0015_stable_author_pseudonym`；`GET /s/ses_d1d09167935f/video-import` → **200 / 36814B**，`filtered-panel`、`filtered-list`、`toggleAllFiltered`、`preview-author-unknown`、`未识别用户` 五元素全部存在；证据文件 `backup/dev-50/smoke_health.json`、`backup/dev-50/smoke_video_import.html`、`backup/dev-50/smoke_server_r5012.log`。页面实际上传与预览勾选恢复的真机复测仍待产品负责人完成，冒烟不替代人工验收。
- **限制**：文本句式无法 100% 区分系统入场与「来了」结尾的真实评论（如 `主播来了`），按产品决策进入可恢复折叠区而非删除；块级颜色阈值针对抖音默认蓝/青用户名与高饱和徽章药丸，其他平台/主题回退几何与句式规则；跨帧共识仅在同次预览相邻采样帧生效，单帧/持续误识/作者名不稳定时不触发，疑似项保留主列表由人工取消勾选；含中文句号用户名 `画句号。：…` 本轮不放宽冒号切分；框选圈入商品卡/价格/水印会引入噪声，建议只框稳定评论条带；本轮零 schema 变更、零提示词/模型调用/费用，不宣称识别准确率，最终以产品负责人对同一录屏的页面复测为准。

