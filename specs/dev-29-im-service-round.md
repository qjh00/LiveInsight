# DEV-29 Spec：服务化封装与 IM 接入轮（S1~S6，增量规格）

> **状态**：S1（REQ-29-01）范围与验收已获产品负责人确认（2026-12-10 D01 方案答复：整体方案确认，进入 S1）。
> S3~S6 各步细化规格在开工前另行补充评审，不在本文件预先锁定。
> 编号：DEV-29（`docs/07-development-plan.md`）。来源：课程《Agent 系统服务化封装与 IM 接入》D02~D06 指令 + PRD FR-FS-001 / BR-011 / SEC-008 + `docs/05-architecture.md` §17.3 迁移矩阵。
> 本规格取代"先确认方案"轮产出的口头设计，作为 S1 实施与验收的唯一依据。

## 0. 背景与目标

LiveInsight 已是可运行的播后复盘证据助手（FastAPI 服务 + 664 测试全绿）。本轮目标：把已有业务能力封装成**可提交、可查询的任务服务**，再接入飞书 IM（即时通信，Instant Messaging，指飞书/企微/钉钉这类聊天软件）；先保持单进程（一个程序持续运行）和最少依赖（仅新增 `lark-oapi` 飞书官方 SDK）。

产品负责人已确认三项决策（2026-12-10）：

1. 整体方案（三层分工 + 单进程 + 复用 `run_id` 作任务号）确认；
2. IM 业务触发形态 = **命令式引用场次**（`/analyze <场次ID> + 时间范围 + 处理要求`，不支持聊天粘贴评论自动导入）；
3. 命令集 = `/help /sessions /analyze /ask /task` **五个命令**（含 `/ask` 单轮问答）。

### 0.1 本轮范围

| 需求编号 | 步骤 | 事项 | 主要改动点 | 验收方式 |
| --- | --- | --- | --- | --- |
| **REQ-29-01** | S1（D02） | 任务服务封装：`channel_tasks` 表 + TaskService（提交/查询/事件去重/回复位置）+ `POST /api/v1/tasks`、`GET /api/v1/tasks/{task_id}` | `models.py`、迁移 `0002`、`channel_task_repository.py`、`task_service.py`、`routes_tasks.py`、`app.py` 装配 | 先红后绿测试 + 终端 curl 实测一次分析 |
| **REQ-29-02** | S2 | 飞书平台准备（人工）：自建应用、机器人能力、单聊收发权限、`im.message.receive_v1` 事件、凭证入 `.env`、白名单确定（收口 OPEN-006 最后一项） | 无代码；`platforms/` 操作指南 F01~F06 | 凭证与白名单落位（产品负责人提供） |
| **REQ-29-03** | S3（D03） | 飞书渠道接入三步：①连接程序 ②原样回复 ③接入真实业务（五命令） | `adapters/channel/lark_channel.py`、`application/im_gateway.py`、命令解析 | 三步依次留证（连接→回声→业务结果回会话） |
| **REQ-29-04** | S4（D04） | 渠道插件边界：终端渠道入口 + 渠道显式注册 + 配置选择入口 | `adapters/channel/terminal_channel.py`、渠道注册表 | 双入口一致性测试；关一方另一方可用 |
| **REQ-29-05** | S5（D05） | 运行观测：每任务四条记录（收到消息/开始分析/分析完成/回复发出或失败）+ 受控回复失败测试 | 任务级日志（复用脱敏日志） | 一次正常 + 一次受控失败留证 |
| **REQ-29-06** | S6（D06） | 收口：README/deployment/progress/decision-log、验收记录、扩展判断（新增 IM/新增业务/多人/长期在线改哪里） | 文档 | 交接走查可复现 |

## 一、适用范围

仅服务化封装（任务服务 + 任务 API）与消息接入（渠道适配器 + Gateway 公共层）两层。**不改**业务能力层（AnalysisAppService / QAAppService / AnalysisPipeline / ModelGateway / PromptRegistry / 证据校验 / 报告渲染）、既有 API 行为、数据模型既有表、安全边界本体（写令牌 / CSRF / 脱敏）。

## 二、输入 / 输出（REQ-29-01）

| 项 | 输入 | 输出 |
| --- | --- | --- |
| 提交任务 | `POST /api/v1/tasks`，body：`{kind: "theme"\|"qa", session_id, from_at?, to_at?, question?(qa 必填), request_id?, channel?: {platform, event_id, chat_id, user_id, org_id?}}` | 202 `{task_id, run_type, status, deduplicated}`；task_id 复用 `run_id` |
| 查询任务 | `GET /api/v1/tasks/{task_id}` | 200 `{task_id, run_type, status, started_at, finished_at, duration_ms, error?, range: {total_in_range, analyzed_count}, result?: {items: [{conclusion_id, type, title, summary, evidence_status, citations: [{selection_key, status}]}]}, reply?: {status, error_masked}}`；未知 task_id → 404 `TASK_NOT_FOUND` |
| 事件去重 | `channel.platform + channel.event_id`（平台给每条消息事件的唯一编号） | 同 `(platform, event_id)` 重复提交 → 返回原 `task_id` 且 `deduplicated=true`，只执行一次 |
| 回复位置 | `channel.chat_id`（会话标识）+ `user_id`（发送者） | 落 `channel_tasks`，供 S3/S5 结果回发与失败重发 |

## 三、业务规则

1. **任务号 = run_id**：不建第二套任务库；`channel_tasks` 只记录"渠道事件 ↔ 任务 ↔ 回复位置"的关联与去重，不复制结果（对齐 §17.6 割裂点#2 收敛方向，ADR-05 唯一写者）。
2. **幂等双轨**：
   - `channel` 提供且未显式传 `request_id` 时，取 `request_id = chan:{platform}:{event_id}`（确定性幂等键），业务层 `uq_runs_request_id` 保证同事件永远同一 run；
   - 提交前先查 `channel_tasks (platform, event_id)` 命中即短路返回 `deduplicated=true`；并发写撞 `UNIQUE` 约束（数据库唯一索引冲突）时回读既有记录，不产生重复任务。
   - 无 `channel` 的本地调用沿用既有 `request_id` / 同场互斥语义，行为不变。
3. **执行分发**：`execute_task(task_id, question=None)` 按 `run_type` 分发到 `AnalysisAppService.execute_run` / `QAAppService.execute_run`，外包 `safe_execute`（未捕获异常落 FAILED，不永久停留 running）；`qa` 任务执行必须携带 `question`，缺失即拒绝。
4. **查询结果只读持久化结果**：`result.items` 全部来自 `conclusions`/`citations` 表，不调模型、不二次生成；QA 与 theme 共用同一 items 结构（type 字段区分），避免双轨口径。
5. **重启可查**：任务与 `channel_tasks` 均持久化；启动恢复沿用 `recover_stale_runs`（超时 queued/running → interrupted，不自动重跑）。
6. **回复状态账本**：`mark_reply(task_id, ok, error_masked=None)` 更新 `reply_status ∈ {pending, replied, failed}`；分析完成但回复失败时结果保留，重发不重复分析（S5 验收依据）。
7. **输入校验 fail-closed（早拦）**：`kind` 非 theme/qa → Pydantic 拦 422；`session_id` 空 → 400 `INVALID_SESSION_ID`；场次不存在 → 404 `SESSION_NOT_FOUND`；qa 问题空/超长（复用 `validate_question`，上限 200 字符）→ 400 `QA_QUESTION_INVALID`；`channel` 提供时 `platform/event_id/chat_id/user_id` 必填。
8. **模型策略**：开发与冒烟一律 qwen3.8-flash（决策 模型策略-1）；测试环境强制 `LIVEINSIGHT_FORCE_FAKE=1` 走假模型（离线 fixture，不外发数据）。

## 四、异常与安全边界

1. **身份不信任消息正文**：`channel.user_id` 必须由渠道适配器从平台凭证/事件头提取（S3 实现），HTTP 端点的 `channel` 字段仅供本机/网关调用，端点本身受写令牌（X-Session-Token）中间件保护；GET 查询自动放行（只读）。
2. **错误信封**：全部走全局异常处理器 `{code, message, stage, run_id?, next_action}`，不泄露堆栈；错误详情沿用 `redact_detail` 脱敏（密钥/敏感信息替换为 ***）。
3. **日志纪律**：任务日志只记 task_id / 状态 / 阶段 / 耗时 / 错误分类，不记评论原文、昵称、密钥、令牌。
4. **不破坏既有安全回归**：写令牌、CSRF、注入防御、PromptRegistry SHA-256 校验全部保持全绿。
5. **凭证管理（S2 起）**：App ID / App Secret 仅存 `.env`（gitignore），`.env.example` 只留空值字段名；提示词与代码不含凭证。

## 五、验收标准（真实测试证据，缺一不可）

| 编号 | 验收标准 | 证据 |
| --- | --- | --- |
| A-29-01-1 | 提交 theme/qa 任务返回 202 + task_id + queued；`channel_tasks` 落库（含回复位置） | 先红后绿测试输出 |
| A-29-01-2 | 同 `(platform, event_id)` 重复提交返回同一 task_id、`deduplicated=true`、只执行一次 | 幂等测试输出 |
| A-29-01-3 | 查询返回状态/错误/结果 items（含证据引用）；未知 task_id → 404 `TASK_NOT_FOUND` | 查询测试输出 |
| A-29-01-4 | 错误语义：空 session_id → 400；不存在场次 → 404；非法 qa 问题 → 400；信封完整无堆栈 | 错误路径测试输出 |
| A-29-01-5 | 写端点无令牌 → 403；GET 查询免令牌（只读放行） | 安全测试输出 |
| A-29-01-6 | 迁移 0002：`channel_tasks` 表 + `(platform, event_id)` 唯一索引创建；既有 13 表不受影响 | 迁移测试输出 |
| A-29-01-7 | 全量回归等效全绿（`uv run pytest` = `uv run python -m pytest`，串行执行），既有断言零改动 | 测试输出 |
| A-29-01-8 | 终端按操作说明 curl 提交 → 任务号 → 查询到真实模型（qwen3.8-flash）分析结果（先报预算获批后执行），并明确标注真实/模拟 | 手动走查记录 |

## 六、TDD 测试设计（REQ-29-01，先红后绿）

| 用例 | 层级 | 场景 | 期望 |
| --- | --- | --- | --- |
| test_submit_theme_records_channel_task | unit | 带 channel 提交 theme | 返回 task_id；channel_tasks 落库（event/chat/user/run_id、reply=pending） |
| test_duplicate_event_deduplicated | unit | 同 platform+event_id 二次提交 | 同 task_id、deduplicated=true、runs 仅一条 |
| test_execute_dispatches_by_run_type | unit | execute_task 分发 theme / qa | 分别调用对应 app service；qa 缺 question → 拒绝 |
| test_get_task_items_and_reply | unit | run+conclusion+citation 落库后查询；mark_reply 后再查 | items 含 title/summary/evidence；reply 状态更新 |
| test_post_tasks_theme_202 | integration | demo 场次提交 theme（带令牌） | 202 + task_id + queued |
| test_post_tasks_qa_then_get | integration | 提交 qa 并查询 | 202；GET 200 状态一致 |
| test_post_tasks_invalid_inputs | integration | 空 session_id / 不存在场次 / 非法问题 | 400/404/400 + 对应 code |
| test_post_tasks_channel_event_idempotent | integration | 同 channel 事件 POST 两次 | 第二次同 task_id + deduplicated=true |
| test_post_tasks_requires_token | integration | 无 X-Session-Token 提交 | 403 |
| test_channel_tasks_table_and_unique_index | integration | 迁移后查表与索引 | 表存在 + (platform,event_id) 唯一索引存在 |
| （增补）test_call_structured_accepts_protocol_shape | contract | 三网关签名对齐 ModelGateway 协议（真实冒烟暴露回归） | Fake/Http/Real 均接受协议关键字形态 |
| （增补）test_map_chunk_preserves_exception_detail | contract | 块级异常保留异常类型+脱敏信息（真实冒烟暴露回归） | error_detail 含 TypeError，不得裸吞成 UNKNOWN |
| （增补）test_pipeline_failure_marks_classified_error | integration | 管线失败 → 分类错误落库（失败处理器自身缺陷回归） | MAP_CHUNK_FAILED + 真实原因保留 |
| （手动）curl 走查 | manual | 终端提交→查询 | A-29-01-8 |

## 七、非目标（本轮不做）

聊天粘贴评论自动导入、群聊/卡片/流式回复、多用户权限体系、多轮问答、第二真实 IM、后台任务队列/多 worker、长期在线托管部署、真实直播采集。以上均为 P2 候选，按 PRD 既定触发条件另行立项。

## 八、待产品负责人确认

1. S2 飞书权限范围与白名单（OPEN-006 最后一项）：仅私聊收发（`im.message.receive_v1` 事件）+ 白名单用户列表——需产品负责人提供。
2. S3~S6 细化规格与验收（随各步开工前提交评审）。
3. S1 冒烟预算（A-29-01-8 真实模型单次分析，qwen3.8-flash，估算 ≤0.1 元）：**已批准并执行完毕（2026-12-10，见 decision-log DEV-29-4/5）**。

## 九、S1 实施发现（2026-12-10 冒烟暴露，随轮记录）

1. **已修复**：RealModelGateway.call_structured 签名偏离协议（缺 `chunk_count`/`prompt_version`）→ 真实调用必抛 TypeError，被块级裸 `except` 吞成 UNKNOWN 黑盒；假模型签名更宽故 679 项测试拦不住。修复：签名对齐协议 + 裸 except 保留异常类型与脱敏信息 + 新增签名契约与异常细节回归测试（decision-log DEV-29-4）。
2. **归 S5 处置（观测缺口，历史遗留）**：runs 表 `model_id`/`prompt_id`/`prompt_version` 从未被写入（运行记录无法持久化区分真实/模拟模型），run_chunks `attempts` 落库值与实际不符。按迁移矩阵归入 REQ-29-05 运行观测（AM-20 run_log）一并处置，S5 验收含"运行记录可查模型与提示词版本"。
3. **已修复（S3 真机复验发现，2026-12-10）**：**证据键管线错位**——`analysis.py`/`qa.py` 提交入口生成的 `selection_key`（c000001 式快照短键）只写快照、未回填进传给 AnalysisPipeline 的评论字典，`prompt_assembler.py` 回退 `comment_id` 仍挂 "selection_key" 标签 → 真模型如实引用 `comment_id` → evidence_service 比对快照短键全判 invalid → 永远"证据不足"；假模型夹具写死 c000001 键，故 737 项测试拦不住。修复：两处 `c["selection_key"] = sk` 回填；回归 `tests/integration/test_selection_key_wiring.py`（EchoPipeline 忠实回声所见之键）4 项先红后绿。主题链路修复后真机复验通过（DB 引用 22/30 条全 valid、键 c000001 式）；**/ask 问答链路修复后复验待补做**（等产品负责人补发 `/ask` 后以 DB citations 状态核对）。

## 十、S4 细化规格：渠道插件边界（REQ-29-04，2026-12-10 提交评审）

> 目标：把"飞书专属装配"收敛为**渠道插件边界**——终端渠道入口 + 渠道显式注册 + 配置选择入口；
> 验收（规格 §0.1）：双入口一致性测试；关一方另一方可用。

### 10.1 范围与不改

| 改 / 不改 | 项 |
| --- | --- |
| **新增** | `adapters/channel/terminal_channel.py`（终端渠道适配器）、`adapters/channel/registry.py`（渠道显式注册表） |
| **改** | `app.py` `_start_im_channel` → 按配置遍历注册表启动渠道；`config.py` 新增 `IM_CHANNELS` 配置；`adapters/channel/__init__.py` 导出 |
| **不改** | `im_gateway.py`（白名单/去重/命令路由/echo 行为本体）、`im_commands.py`、`lark_channel.py` 本体、业务能力层、既有 API |

### 10.2 三件事的输入输出

| 事项 | 输入 | 输出 |
| --- | --- | --- |
| 终端渠道入口 | 终端 stdin 逐行文本（每行=一条消息） | stdout 回复（立即回执 + 后台结果回发同一输出流）；`ChannelMessage(platform="terminal", event_id="term:{递增序号}", chat_id="terminal", user_id="terminal")` |
| 渠道显式注册 | `registry.py` 中 `CHANNEL_REGISTRY: dict[str, ChannelStarter]`（仅 `lark`/`terminal` 两个显式条目） | 未注册的名字 → 启动日志告警并跳过（fail-closed，不隐式自动发现） |
| 配置选择入口 | `.env` / 环境变量 `IM_CHANNELS`（逗号分隔，如 `lark,terminal`、`terminal`、`none`） | 只启动列出的渠道；未列出的渠道**完全不装配**（凭证不读、线程不起） |

### 10.3 业务规则

1. **渠道统一接口（Protocol）**：`start() / stop()`；适配器内部自管平台细节（飞书长连接线程 vs 终端 stdin 循环线程），网关与命令层零改动——两渠道共用同一个 `IMGateway` + `CommandRouter` 实例装配路径（这是"双入口一致性"的结构保证）。
2. **默认值兼容**：`IM_CHANNELS` 未配置时默认 `lark`（保持现状：有凭证即启动、缺凭证 fail-closed 降级只影响 IM 不影响 Web）；`IM_CHANNELS=none` 表示不启动任何 IM 渠道。
3. **终端渠道纪律**：不采集、不外发、不落额外数据；回复打印走脱敏后的 `format_task_result`（与飞书同一格式化函数，保证一致性测试成立）；Ctrl+C / EOF 干净退出；后台任务结果回发打印同一输出流。
4. **白名单语义不变**：`IMGateway` 白名单 fail-closed 对两渠道一致（终端固定 `user_id="terminal"`，默认放行策略随 `IM_ALLOWED_USERS` 现语义，见 10.5 待确认 #2）。
5. **可观测**：渠道启动/停止/跳过各一条脱敏日志（渠道名 + 原因），不记消息正文。

### 10.4 验收标准（真实测试证据）

| 编号 | 验收标准 | 证据 |
| --- | --- | --- |
| A-29-04-1 | 终端输入 `/help`、`/sessions`、非命令文本 → 输出与飞书渠道同文案（同一 CommandRouter/IMGateway 路径） | 双入口一致性测试输出 |
| A-29-04-2 | `IM_CHANNELS=terminal` → 飞书渠道不装配（不读凭证、不起线程）；`IM_CHANNELS=lark` → 终端不装配；`none` → 两者都不起 | 配置开关测试输出 |
| A-29-04-3 | 注册表未注册渠道名 → 告警跳过不崩溃（fail-closed） | 测试输出 |
| A-29-04-4 | 终端渠道提交 `/analyze <别名>` 走完整任务链路（假模型口径），结果回发到终端输出 | 集成测试输出 |
| A-29-04-5 | 全量回归双命令串行等效全绿，既有断言零改动 | 测试输出 |

### 10.5 TDD 测试设计（先红后绿）

| 用例 | 层级 | 场景 | 期望 |
| --- | --- | --- | --- |
| test_terminal_normalizes_message_fields | unit | 终端一行文本进网关 | ChannelMessage 五字段固定口径（platform/event_id/chat_id/user_id/text） |
| test_terminal_parity_with_lark_gateway | unit | 同一命令分别走两渠道 → 同一 gateway | 回复文本逐字一致（双入口一致性） |
| test_registry_unknown_channel_warns_and_skips | unit | `IM_CHANNELS=lark,foo` | foo 告警跳过，lark 正常，不抛异常 |
| test_channels_config_selection | integration | `IM_CHANNELS=terminal` / `lark` / `none` | 对应渠道起停互不影响（关一方另一方可用） |
| test_terminal_analyze_alias_end_to_end | integration | 终端 `/analyze <别名>`（假模型） | 任务成功 + 结果打印到终端输出 + mark_reply 记账 |
| test_terminal_eof_clean_exit | unit | stdin EOF/中断 | 干净退出不挂死 |

### 10.6 待产品负责人确认

1. **`IM_CHANNELS` 默认值**：推荐默认 `lark`（现状兼容）；备选默认空（更显式但破坏现行为）。
2. **终端渠道白名单**：推荐终端固定 `user_id="terminal"` 且**不进 IM 白名单过滤**（本地调试入口，本机即信任边界内；Web 写令牌照常把守）；备选纳入白名单（需在 `LARK_ALLOWED_USERS` 加 terminal，配置含义变糊）。
3. **终端入口形态**：推荐进程内 stdin 循环线程（随服务启动，`IM_CHANNELS=terminal` 即可用）；备选独立 CLI 命令（`python -m liveinsight.terminal`，另起进程走 HTTP API，一致性弱）。

> **S4 评审结论（2026-12-10）**：三项全部按推荐确认，已实施并通过（32 项新增先红后绿，全量 787 passed ×2，A-29-04-1~5 全达成）。

## 十一、S5 细化规格：运行观测（REQ-29-05，2026-12-10 提交评审）

> 目标：每个任务有可查的运行流水，且运行记录能回答"当时用的哪个模型、哪版提示词"；
> 验收（规格 §0.1）：每任务四条记录（收到消息/开始分析/分析完成/回复发出或失败）+ 受控回复失败测试；
> 附带处置 DEV-29-5 观测缺口（runs 观测字段从未写入、run_chunks.attempts 不实）。

### 11.1 范围与不改

| 改 / 不改 | 项 |
| --- | --- |
| **改** | `application/task_service.py`（四条任务流水日志 + 观测字段写入点）、`application/analysis.py` / `application/qa.py`（Run 创建/执行处补 model_id/prompt_id/prompt_version）、run_chunks 状态更新传真实 attempts（`analysis.py` 编排处；`run_chunk_repository.upsert_status` 已支持传入） |
| **不改** | 日志脱敏机制本体（自动生效）、IM 网关/命令层行为、业务分析口径、既有 API 响应结构 |

### 11.2 任务四条流水记录

- **载体**：脱敏日志（logger `liveinsight.task`，复用 `data/logs/` 轮转文件），**不建新表**；字段 `task_id / event / run_type / status / duration_ms / error_kind`，不记评论原文、昵称、密钥、消息正文（日志纪律不变，脱敏机制自动生效）。
- **四条事件**（每个任务恰好四条，顺序固定）：

| 事件 | 记录时机 | 记录点 |
| --- | --- | --- |
| `task_submitted`（收到消息/提交受理） | 提交成功返回任务号时（IM 与 HTTP 统一；去重命中附 `deduplicated=true`） | `TaskService.submit_*` |
| `task_started`（开始分析） | 执行开始 | `TaskService.execute_task` |
| `task_finished`（分析完成） | 执行结束（含终态 status/error_kind） | `TaskService.execute_task` 收尾 |
| `task_replied` / `task_reply_failed`（回复发出或失败） | 回发结果后 | `TaskService.mark_reply` |

- **覆盖口径**：所有任务（IM 渠道与 HTTP 直提）都记四条；HTTP 直提无渠道回复位置时，回复条记 `task_reply_skipped`——保证"每任务四条、条条有着落"。

### 11.3 观测缺口修复（DEV-29-5 处置）

1. **runs.model_id / prompt_id / prompt_version**：执行开始时写入（提交时未知）——`model_id` 取自模型网关调用结果（真实=模型名如 `qwen3.8-flash`；假模型=`fake`（实现取值，原规格写 fake-model 作废），**运行记录由此可区分真实/模拟**，补 S1 冒烟的口径缺口）；`prompt_id`/`prompt_version`/`prompt_sha256` 取自 PromptRegistry 当次加载的 active 版本（theme：theme_map+theme_merge、qa：qa_map+qa_reduce 两套各记）。写入通过既有 `SqlRunRepository.update_status` patch 通道，不改表结构。
2. **run_chunks.attempts**：块完成/失败回写 `upsert_status` 时传**真实重试次数**（编排层块结果已携带），不再恒 0/不更新。

### 11.4 验收标准（真实测试证据）

| 编号 | 验收标准 | 证据 |
| --- | --- | --- |
| A-29-05-1 | 一次正常任务四条流水齐全且顺序正确（submitted→started→finished→replied） | 测试断言 + 真机日志截取 |
| A-29-05-2 | 受控回复失败：注入发送异常 → `task_reply_failed` + `reply_status=failed` + 结果保留可重发不重复分析 | 测试输出 + 日志截取 |
| A-29-05-3 | 运行记录可查模型 ID 与提示词版本：runs 行三字段非空，假模型=`fake-model`、真实=模型名（DB 查询证据） | 测试输出 + 真机 DB 核对 |
| A-29-05-4 | run_chunks.attempts 与实际重试次数一致（含退避重试场景） | 测试输出 |
| A-29-05-5 | 全量回归双命令串行等效全绿，既有断言零改动 | 测试输出 |

### 11.5 TDD 测试设计（先红后绿）

| 用例 | 层级 | 场景 | 期望 |
| --- | --- | --- | --- |
| test_task_four_events_in_order | unit | 提交→执行→回复 | 四条日志齐全、顺序正确、字段含 task_id/status |
| test_task_events_never_log_message_body | unit | 任务流水带 question | 日志不含问题原文/评论原文 |
| test_reply_failed_emits_failed_event | unit | send_text 注入异常 | `task_reply_failed` + reply_status=failed |
| test_http_task_reply_skipped | unit | 无 channel 提交（HTTP 直提） | 第四条为 `task_reply_skipped` |
| test_run_records_model_and_prompt_version | integration | 假模型跑 theme + qa | runs 三字段非空，model_id=fake-model，prompt 版本=注册表 active |
| test_run_records_real_model_id | unit | 真实配置构造（不外发） | model_id=配置模型名 |
| test_run_chunks_attempts_real_value | integration | 块重试场景 | attempts=真实次数（含失败块） |
| （手动）真机流水留证 | manual | 一次正常 + 一次受控失败 | 日志截取（口径见 11.6 #2） |

### 11.6 待产品负责人确认

1. **四条记录载体**：推荐脱敏日志文件（规格原意"复用脱敏日志"、零新表）；备选新建任务事件表（可 SQL 查询但增表增写入点）。
2. **真机留证口径**：推荐 **FORCE_FAKE + 终端渠道真机敲命令**（真实服务进程、假模型口径，零成本，明确标注）；备选真实模型再跑一次（花钱，约几分钱）。
3. **HTTP 直提任务第四条**：推荐 `task_reply_skipped`（保持每任务四条）；备选 HTTP 任务只记三条（口径分叉）。

> **S5 评审结论（2026-12-10）**：三项全部按推荐确认，已实施并通过（9 项新增先红后绿，全量 796 passed ×2，A-29-05-1~5 全达成 + 两例真机留证）。

## 十二、S6 收口：轮验收记录与扩展判断（REQ-29-06）

### 12.1 轮验收记录（DEV-29 全轮，2026-12-10）

| 验收项 | 状态 | 证据 |
| --- | --- | --- |
| A-29-01-1~7（任务服务/幂等/查询/错误/安全/迁移/回归） | ✅ | S1 先红后绿 10 项 + 全量回归（decision-log DEV-29-3） |
| A-29-01-8（真实模型冒烟，预算获批） | ✅ | succeeded 30572ms（decision-log DEV-29-4/5） |
| A-29-03 三步（连接/原样回复/五命令业务） | ✅ | 真机 action=connect / echoed / command ×5；主题+问答链路复验通过 |
| 证据键管线缺陷（S3 发现） | ✅ 已修复 | EchoPipeline 回归 4 项先红后绿；真机 DB 引用全 valid（decision-log DEV-29-6） |
| A-29-04-1~5（渠道插件边界） | ✅ | 32 项先红后绿；双入口一致性逐字断言；787 passed ×2 |
| A-29-05-1~5（运行观测） | ✅ | 9 项先红后绿；796 passed ×2；真机两例（正常四条流水 + 受控回复失败） |

真机证据索引（假模型口径已标注）：正常例 `run_04a703cf752e`（task_submitted→started→finished→replied，`model_id=fake`、prompt theme_map/theme_merge v4 + SHA、attempts=1、reply=replied）；受控失败例同任务重提（幂等跳过执行）注入输出流损坏 → `task_reply_failed error_kind=send:OSError`、reply_status=failed、结果保留。

### 12.2 扩展判断（将来改哪里，交接走查用）

| 场景 | 改动点 | 不用动 |
| --- | --- | --- |
| **新增 IM 渠道**（企微/钉钉等） | 新写一个渠道适配器（`normalize` 平台消息→ChannelMessage + `send_text`），`registry.CHANNEL_REGISTRY` 登记一行，`IM_CHANNELS` 加渠道名 | 网关、命令层、任务服务、业务层全部零改动 |
| **新增业务命令** | `im_commands.py` 新增 command handler + `TaskService` 增任务 kind（如需 API 再加 `routes_tasks`） | 渠道适配器、渠道注册表 |
| **多人/权限**（PRD P2） | `IMGateway` 白名单 → 身份体系；`channel_tasks.user_id` 已留位 | 任务去重与回复位置机制 |
| **长期在线托管** | 进程守护（系统服务）、密钥管理升级；日志轮转/任务恢复（`recover_stale_runs`）/飞书长连接已具备 | 业务层 |

### 12.3 收口清单

- [x] README：渠道接入/五命令/别名/IM_CHANNELS 章节 + 测试基线数字更新
- [x] docs/deployment.md：IM 渠道接入（十一）+ 扩展指引（十二）+ 干净环境预期数字更新
- [x] docs/progress.md：DEV-29 S1~S6 状态、进度基线 796
- [x] docs/decision-log.md：DEV-29-7/8/9
- [x] 本规格：S4/S5 评审结论、观测用词修正、轮验收记录
- [x] 服务重启恢复飞书待命（写令牌随启动横幅轮换）
