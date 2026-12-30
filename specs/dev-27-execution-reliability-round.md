# SpecDD：DEV-27 分析执行体验与可靠性轮（本轮增量 PRD / Spec + 技术方案）

> 规格驱动开发（Specification-Driven Development，先定可评审规格再写业务代码）文档。
> 适用任务：DEV-27「分析执行体验与可靠性轮」（V1.0-R1，吸收迭代事项 UX-01 + BUG-01 + DEBT-06 + 评估基建小改）。
> 对应需求：FR-ANL-001（分析执行）、FR-RUN-001（运行记录）、FR-QA-001（单轮问答执行链路）、EXC-006/007、NFR-MAINT-001。
> 状态：待产品负责人评审。本文档为**增量规格**，未涉及的既有需求（docs/03-PRD.md 全部 P0/P1/P2）保持有效，不重写产品 PRD。
> 本轮流程：场景快捷流程（目标明确、证据充分、无提示词变更、无数据迁移），保留 SpecDD + TDD + PDCA 核心环节。

## 0. 本轮问题与用户场景

### 0.1 当前问题（证据来源）

| # | 问题 | 证据 | 归属 |
|---|---|---|---|
| P1 | 分析提交后 HTTP 请求同步阻塞 2~5 分钟，界面卡死无法离开页面 | `src/liveinsight/api/routes_analyses.py` L109-L127（注释自认"MVP 阶段阻塞"）；DEV-23 实测单题 QA 163s | UX-01 |
| P2 | 模型限流/上游瞬时失败直接判失败，无指数退避；仅 1 次简单重试 | DEV-26 全量 EVAL-007 实测 46/52 题失败（失败均 <1s 非超时）；`model_real.py` L56 max_retries=1 | BUG-01 |
| P3 | 错误分类只认 401/403/429，其余 4xx 归 UNKNOWN；error_detail 被丢弃，排障只见错误种类不见原因 | `domain/model_contract.py` L157-L169；`analysis_pipeline.py` L257-L270 | DEBT-06 |
| P4 | 评估脚本对输入报告无完整性校验（误指单品类报告曾致一轮结论作废）；无 usage/预算护栏 | 2026-12-09 大样本重判误指事件；成本事故（09 报告/decision-log DEV-26 后续 5） | 评估基建 |

### 0.2 用户场景

- **US-002/US-006 基础体验**：运营点"开始分析"后要能离开页面做别的事、回来能看到进度与结果，而不是盯着卡死的页面 2~5 分钟（P1）。
- **弱网/限流场景**：直播高峰期 API 抖动时，分析应自动重试扛过去，而不是让用户重头再来（P2）。
- **维护者场景**：分析失败时，运行记录里要能看到真实原因（HTTP 状态、响应摘要），不用旁证推理（P3）。

### 0.3 本轮目标

1. **UX-01**：分析执行后台化 + 进度反馈（提交即返回，页面可见状态推进）。
2. **BUG-01**：模型调用指数退避重试（限流/瞬时错误自动恢复）。
3. **DEBT-06**：错误分类表补全 + error_detail 脱敏透传到运行记录。
4. **评估基建小改**（P4，非核心顺手项）：评估脚本输入完整性校验 + usage 留痕 + 调用次数上限。

**非目标**：见 §1.3。

## 1. 需求编号与适用范围

### 1.1 功能变更总表

| 事项 | 类型 | 涉及变更物 | 需求映射 |
|---|---|---|---|
| UX-01 后台执行 + 进度反馈 | 交互/执行架构 | `api/routes_analyses.py`、`application/analysis.py`、`web/templates/analysis/`、runs 状态展示 | FR-ANL-001、FR-RUN-001 |
| BUG-01 退避重试 | 可靠性 | `adapters/model_real.py`（重试策略）、`domain/model_contract.py`（可重试判定） | EXC-006/007 |
| DEBT-06 错误透明化 | 可观测性 | `domain/model_contract.py`、`adapters/model_real.py`、`application/analysis_pipeline.py` | NFR-MAINT-001 |
| 评估基建小改 | 评估脚本 | `scripts/eval_judge.py`、`scripts/eval_qa_support.py` | FR-RUN-001（留痕） |

### 1.2 移除项

无。

### 1.3 非目标（本轮不做）

| 非目标 | 原因 | 重启条件 |
|---|---|---|
| FEAT-02 流式输出、FEAT-01 QA 重试按钮 | 体验加分项，无用户证据 | P2 触发条件见需求池 |
| theme v4 门槛锚定重校 | 待产品负责人裁决方向 | 裁决后升 P1 |
| V1.0 文档交付物（演示脚本/安全清单/真实 CSV 验证） | V1.0-R2 收口轮 | 本轮收官 |
| PRD P1 功能族（多轮追问/对比/趋势/PDF/导入增强/真实采集/飞书） | §15 P1，V1.0 后分三批 | V1.0 完成且触发条件成立 |
| PERF-01 时延优化 | 仅本轮顺手埋阶段耗时点（数据采集），不做优化 | 画像有数据后 |
| 提示词变更、数据库 schema 变更 | 本轮零涉及 | — |

## 2. 输入输出

### 2.1 UX-01

| 项 | 说明 |
|---|---|
| 输入 | 用户点击"开始分析"/"提问"（现同步接口的同一批请求参数） |
| 输出 | 提交立即返回 run_id + 当前状态（QUEUED/RUNNING）；进度查询接口返回状态 + 阶段 + 完成块数/总块数；终态返回 SUCCEEDED（含结果跳转）或 FAILED（含错误分类 + 脱敏 error_detail） |
| 副作用 | runs 表新增/复用状态字段；无 API 签名破坏（见 §6） |

### 2.2 BUG-01 + DEBT-06

| 项 | 说明 |
|---|---|
| 输入 | 模型网关 HTTP 响应（200/4xx/5xx/超时/网络异常） |
| 输出 | 错误分类（扩展枚举）+ 可重试判定 + 指数退避重试；失败时 ModelCallResult 保留脱敏 error_detail（响应体摘要 ≤200 字符、去密钥） |
| 副作用 | 单次分析的最大时长上限随重试次数增加（见 §5 边界） |

## 3. 业务规则（确定性，由程序保证）

1. **提交即返回**：分析提交接口在 run 落库（QUEUED）后立即返回，执行转后台任务；不得阻塞 HTTP 响应超过 1 秒。
2. **状态机**：run 状态 `QUEUED → RUNNING → SUCCEEDED | FAILED`，终态不可回退；进度信息（阶段名 + chunk 进度）随状态更新。
3. **重试策略（BUG-01）**：仅对**可重试错误**（RATE_LIMIT、SERVER_ERROR、TIMEOUT、NETWORK）退避重试，指数退避 1s→4s→16s（±20% 抖动），最多 3 次；429 优先读 `Retry-After` 头；AUTH_ERROR、CONTRACT_ERROR、BAD_REQUEST 等**确定性错误不重试**（沿用 EXC-008 契约失败语义）。
4. **错误分类补全（DEBT-06）**：400→BAD_REQUEST、401/403→AUTH_ERROR、404→MODEL_NOT_FOUND、408→TIMEOUT、429→RATE_LIMIT、其余 4xx→BAD_REQUEST、5xx→SERVER_ERROR（可重试）、网络异常/超时→NETWORK/TIMEOUT；UNKNOWN 仅兜底且必须携带 error_detail。
5. **error_detail 脱敏透传**：响应体摘要截断 ≤200 字符；删除 `Bearer ` 后内容、`sk-`/`sk-sp-` 开头 token、邮箱、手机号；落 runs/chunks 的错误字段并在前端运行记录可见。
6. **失败留痕完整**：重试全部耗尽后 run 标记 FAILED 并记录：最终错误分类、重试次数、每次重试的错误摘要（时间戳+分类）。
7. **评估基建**：评估脚本（eval_judge/eval_qa_support）启动时校验输入报告含全部预期品类（5 个），缺失即报错退出（fail-closed）；每轮评估记录实际调用次数与 usage（若 API 返回 usage 字段），单轮调用次数超上限（默认 1500 次）即中断留档。

## 4. 变更后的业务流程

```
旧：点击开始分析 → [HTTP 阻塞 2~5 分钟] → 结果页/错误页
新：点击开始分析 → 立即返回 run_id（QUEUED）→ 前端跳转/停留在工作台
      → 后台任务执行（RUNNING，阶段：Map→Reduce→落库）
      → 前端沿用既有 HTMX 轮询（2s）展示：状态 + 阶段 + 进度条 + 已用时
      → 终态：SUCCEEDED → 展示结果入口；FAILED → 展示错误分类 + 脱敏详情 + 重试次数
```

产品语义、分析结果、报告内容**零变化**；仅执行方式与失败可观测性变化。

## 5. 异常与安全边界

| 场景 | 处理 | 关联 |
|---|---|---|
| 后台任务进程崩溃/重启 | run 停留 RUNNING 无心跳 → 启动时扫描超时 RUNNING 标记 FAILED（原因 PROCESS_INTERRUPTED），可手动重跑 | 新增，边界 |
| 重试上限耗尽 | FAILED + 完整重试留痕（§3.6） | BUG-01 |
| 恶意超长错误响应 | error_detail 截断 200 字符 + 脱敏规则（§3.5） | DEBT-06 |
| 并发提交多个分析 | 维持现状并发策略不变（进程内 asyncio），本轮不改并发模型 | — |
| 前端轮询接口被并发放大 | 轮询频率维持 2s 不变；进度接口只读轻查询 | — |

**安全边界不变**：本地回环绑定、写操作令牌、日志脱敏、Jinja2 autoescape 全部维持；error_detail 脱敏规则是对既有脱敏的扩展而非放松。

## 6. 兼容要求

1. **API 兼容**：`POST /api/v1/analyses/theme` 等提交接口**请求签名不变**；响应从"最终结果"变为"run_id + 状态"，属**破坏性小变更**——前端为唯一调用方，同版本内同步改造；不对外承诺 API 稳定性（本地产品）。
2. **数据库**：runs/chunks 表状态与错误字段**复用既有列**（DEV-23 已有 error_kind/failed_stage），仅补 error_detail 一列（SQLite 在线 ALTER，无数据迁移）。历史运行记录不变。
3. **前端**：HTMX 轮询机制复用（`analysis/index.html` L58-L67 已有 2s 轮询），仅扩展展示字段。
4. **AI 链路**：提示词、模型、评估口径零变化；EVAL 基线不受影响。
5. **既有测试**：594 个用例必须全绿；新增用例只增不改既有断言（API 响应结构变化涉及的既有断言除外——改动处逐条记录）。

## 7. 评估要求（指标、基线、目标、验证方式）

本轮无 AI 效果指标变化（提示词零变更），评估以**可靠性与性能**为主：

| 指标 | 现状基线 | 本轮目标 | 验证方式 |
|---|---|---|---|
| 提交接口响应时间 | = 整个分析时长（2~5 分钟） | **< 1 秒返回** | 计时自动化测试 + 手动验证 |
| 限流/瞬时错误自动恢复 | 0（直接失败） | 注入 2 次失败后第 3 次成功的场景下，分析**最终成功**且用户无需干预 | 网关 mock 注入测试（单测/集成） |
| 失败可观测 | 只有错误种类 | 运行记录含错误分类 + 脱敏详情 + 重试次数 | 单测断言 + 手动核对 |
| 回归 | 594 passed | 全绿（随新增增长） | `uv run pytest` 与 `uv run python -m pytest` 双命令 |
| PERF 数据采集 | 无 | Pipeline 阶段耗时点埋点留 JSON（不设优化目标） | 跑 1 次真实分析产出耗时画像 |

**成本**：本轮零模型调用增量（开发用 mock/fixture）；评估基建改动不触发评估重跑。无费用风险。

## 8. 验收标准（GWT）

### 8.1 UX-01

1. Given 用户提交分析，When 接口处理，Then **1 秒内返回** run_id 与 QUEUED/RUNNING 状态。
2. Given 分析后台执行中，When 用户刷新/离开再回到工作台，Then 能看到该 run 的 RUNNING 状态、当前阶段与进度（已完成块数/总块数）。
3. Given 分析成功，Then 页面展示 SUCCEEDED 与结果入口，结果内容与旧版完全一致。
4. Given 分析失败，Then 页面展示 FAILED + 错误分类 + 脱敏 error_detail + 重试次数。
5. **边界**：Given 服务重启时有 RUNNING 中的 run，When 服务恢复，Then 该 run 被标记 FAILED（PROCESS_INTERRUPTED）且不阻塞新任务。
6. **失败**：Given 后台任务抛出未捕获异常，Then run 仍落 FAILED 终态（不得永久停留 RUNNING）。

### 8.2 BUG-01

1. Given 模型调用返回 429（RATE_LIMIT）连续 2 次、第 3 次成功，When 分析执行，Then 最终 SUCCEEDED，重试留痕含 2 次失败记录。
2. Given 可重试错误连续 4 次（1 次初始 + 3 重试全失败），Then run FAILED，留痕含全部尝试记录。
3. Given AUTH_ERROR / CONTRACT_ERROR / BAD_REQUEST，Then **不重试**，立即失败并留痕。
4. **边界**：Given 429 响应带 `Retry-After: 5`，Then 首次等待 ≥5 秒后重试。
5. **失败**：Given 网络超时（TIMEOUT），Then 按可重试处理，超时时间不计入退避等待。

### 8.3 DEBT-06

1. Given HTTP 400/404/408/5xx/网络异常，Then 分类分别为 BAD_REQUEST/MODEL_NOT_FOUND/TIMEOUT/SERVER_ERROR/NETWORK（UNKNOWN 仅兜底）。
2. Given 任意失败，Then ModelCallResult 携带 error_detail（≤200 字符、已脱敏）并落入运行记录。
3. Given error_detail 含 `sk-`/`sk-sp-` token 或 Authorization 头内容，Then 输出中被替换为 `***`。
4. **失败**：Given error_detail 解析异常，Then 保留状态码 + 异常类型名，不输出原始堆栈全文。

### 8.4 评估基建

1. Given 评估脚本输入报告缺品类，Then 报错终止（列出缺失品类），不产出部分结果。
2. Given 单轮评估调用次数达到上限，Then 中断并保存 checkpoint + 已计调用数。
3. 既有 22 个 eval_qa_support 单测全部保持通过。

## 9. TDD 测试设计（先红后绿）

| 测试 | 内容 | 阶段 |
|---|---|---|
| test_api_submit_returns_immediately | 提交接口 <1s 返回 run_id + QUEUED（mock 慢执行） | 先红 |
| test_run_state_machine | QUEUED→RUNNING→SUCCEEDED/FAILED 转换与终态不可回退 | 先红 |
| test_progress_endpoint | 进度接口返回阶段 + 块进度 | 先红 |
| test_stale_running_recovery | 启动扫描超时 RUNNING → FAILED(PROCESS_INTERRUPTED) | 先红 |
| test_backoff_retry_success | 2 失败 1 成功 → SUCCEEDED + 留痕 2 条 | 先红 |
| test_backoff_retry_exhausted | 4 次失败 → FAILED + 全留痕 | 先红 |
| test_deterministic_errors_no_retry | AUTH/CONTRACT/BAD_REQUEST 零重试 | 先红 |
| test_retry_after_header | 429 + Retry-After 退避等待生效（fake clock） | 先红 |
| test_error_classification_full | 400/404/408/5xx/网络异常映射全覆盖 | 先红 |
| test_error_detail_redaction | sk-/sk-sp-/Authorization 脱敏 + 截断 | 先红 |
| test_eval_input_validation | 缺品类报告 fail-closed | 先红 |
| test_eval_call_budget | 超上限中断留档 | 先红 |

时间相关测试一律用假时钟（fake clock/monkeypatch），不做 sleep 真等。

## 10. 尚待产品负责人确认的关键问题

| # | 问题 | 默认建议 |
|---|---|---|
| K1 | API 响应结构变更（同步结果 → run_id+状态）是否接受？前端为唯一调用方 | 接受（本地产品无对外 API 承诺），历史请求语义不变 |
| K2 | 重试上限 3 次 / 退避 1s→4s→16s 是否合适（最坏延长约 21s + 3 次调用时长） | 按此执行，可配置常量 |
| K3 | 超时 RUNNING 判定阈值（建议 10 分钟无更新即判 PROCESS_INTERRUPTED） | 10 分钟 |
| K4 | 评估基建的调用上限默认 1500 次/轮是否合适 | 1500（覆盖现有全量口径余量） |

## 11. 技术方案（块3）

### 11.1 现状与可复用能力（只读调研结论）

| 能力 | 现状 | 复用 |
|---|---|---|
| 前端进度轮询 | HTMX 每 2s `hx-get="/analyses/{run_id}/progress"` 已存在（analysis/index.html L58-L67） | **全复用**，仅扩字段 |
| 半套重试 | `model_real.call_structured` 已有 max_retries=1 + 可重试判定 | **改造**为指数退避 |
| 错误分类骨架 | `model_contract.classify_http_status` 仅 401/403/429 | **扩展**映射表 |
| run 状态/失败留痕 | runs/chunks 已有 error_kind/failed_stage/status | **复用** + 补 error_detail 一列 |
| 进度接口 | 已有 progress 端点雏形 | **复用** |
| FastAPI 后台任务 | 技术栈既定（进程内 asyncio，架构 §19） | 用 FastAPI BackgroundTasks，**不引入** Celery/Redis 等新依赖 |

### 11.2 设计要点

1. **执行后台化（UX-01）**：`routes_analyses` 提交处理器改为：创建 run（QUEUED）→ `BackgroundTasks.add_task(service.execute_run, run_id)` → 立即返回 JSON。`execute_run` 现有实现**几乎不动**（天然适合整段后台化），仅在开始时置 RUNNING 并按阶段更新 progress 字段。
2. **状态与进度**：runs 表复用 status 列（枚举值扩展 QUEUED/RUNNING/SUCCEEDED/FAILED/PROCESS_INTERRUPTED；历史值映射保持）；进度 = 当前阶段名（Map/Reduce/落库）+ done_chunks/total_chunks，写在 runs 的既有 JSON 字段或新轻量列（实现时取最小改动方案，二选一，不引入迁移脚本）。
3. **退避重试（BUG-01）**：`model_real` 内 `_call_once` 外包一层重试循环：`delays = [1, 4, 16]`（±20% jitter），仅 `error_kind in RETRYABLE = {RATE_LIMIT, SERVER_ERROR, TIMEOUT, NETWORK}`；429 读 `Retry-After` 取 max(退避, header)。重试记录列表进 ModelCallResult.retry_log。
4. **错误透明（DEBT-06）**：`classify_http_status` 扩表（§3.4）；`ModelCallResult` 增加 `error_detail`（脱敏函数独立纯函数，便于测试）；`analysis_pipeline` L257-L270 把 error_detail 带出而非只带 error_kind.value。
5. **启动恢复**：app 启动钩子扫描 `status=RUNNING 且 updated_at 超过阈值（K3）` 的 run 标记 FAILED(PROCESS_INTERRUPTED)。
6. **PERF 埋点（顺手）**：Pipeline 各阶段记 wall_ms 到结果 JSON（不动业务逻辑）。

### 11.3 预计修改范围（最小集，零 `src/**` 架构改动）

| 文件 | 改动 | 估计行数 |
|---|---|---|
| `src/liveinsight/api/routes_analyses.py` | 提交改 BackgroundTasks + 返回结构 | ~30 |
| `src/liveinsight/application/analysis.py` | 状态置位 + 进度更新 + 启动恢复 | ~40 |
| `src/liveinsight/application/analysis_pipeline.py` | error_detail 带出 + 阶段耗时 | ~20 |
| `src/liveinsight/adapters/model_real.py` | 退避重试循环 + retry_log + error_detail | ~60 |
| `src/liveinsight/domain/model_contract.py` | 分类表扩展 + RETRYABLE 集合 + 脱敏函数 | ~40 |
| `src/liveinsight/web/templates/analysis/` | 进度展示字段扩展 + 失败详情展示 | ~50 |
| `scripts/eval_judge.py`、`scripts/eval_qa_support.py` | 输入品类校验 + usage/调用计数 | ~40 |
| `tests/`（新增 12+ 用例） | §9 先红后绿 | ~300 |
| 数据库 | runs 表补 error_detail 列（SQLite ALTER，单行代码） | ~5 |

### 11.4 影响分析

| 维度 | 影响 |
|---|---|
| 现有功能 | 分析/问答结果内容零变化；提交 API 响应结构变更（§6，前端同步改） |
| 接口 | 提交响应结构变化；进度接口字段扩展（加字段不删字段） |
| 数据 | runs 补 1 列；历史数据不动 |
| 权限/安全 | 无变化；脱敏规则扩展（更严不更松） |
| 依赖 | **零新依赖**（BackgroundTasks/jitter 用标准库） |
| AI 链路 | 提示词/模型/评估口径零变化 |
| 性能 | 提交 <1s；重试最坏 +21s+3 次调用；轮询不变 |

### 11.5 分阶段任务清单（依赖顺序）

| # | 任务 | 验收 | 测试方式 |
|---|---|---|---|
| T1 | DEBT-06：分类表扩展 + 脱敏函数 + error_detail 透传 | §8.3 | test_error_classification_full / test_error_detail_redaction（先红后绿） |
| T2 | BUG-01：退避重试 + RETRYABLE 判定 + Retry-After + retry_log | §8.2 | test_backoff_* / test_deterministic_errors_no_retry / test_retry_after_header |
| T3 | UX-01 后端：提交后台化 + 状态机 + 进度 + 启动恢复 | §8.1 | test_api_submit_returns_immediately / test_run_state_machine / test_progress_endpoint / test_stale_running_recovery |
| T4 | UX-01 前端：进度/失败详情展示扩展 | §8.1.2/8.1.4 | 手动走查 + 浏览器验证 |
| T5 | 评估基建：输入校验 + usage/预算 | §8.4 | test_eval_input_validation / test_eval_call_budget |
| T6 | PERF 埋点 + 双命令全量回归 + 文档收口（progress/decision-log/README 边界） | §7 | 双命令 594+ 全绿；跑 1 次 mock 分析产耗时 JSON |

T1→T2 依赖（重试要基于新分类）；T3 独立于 T1/T2 可并行；T4 依赖 T3；T5/T6 独立收尾。

### 11.6 开发前基线与回滚

- **基线保存**：当前 git HEAD（e0bb9ba）含 DEV-26 全部收口；测试基线 **594 passed**（双命令）；AI 基线：qa v4 active（EVAL-007 100%/90%）、theme v3 active（EVAL-004 89%）、EVAL-005 当前基线 15.24%（v4 大样本）/30.86%（v3 大样本）——本轮零提示词变更，AI 基线不动。
- **回滚**：全部改动走 git 提交（每任务一提交），回滚 = `git revert` 对应提交；数据库仅加列（SQLite ALTER ADD COLUMN），回滚代码后旧代码忽略该列，无需数据回滚；无配置开关、无迁移脚本。
- **风险预案**：T3 是最大风险点（执行方式变更）——先做 T1/T2（零 UI 影响）积累绿色基线，T3 单独提交，回归失败可单独 revert 不影响 T1/T2。
