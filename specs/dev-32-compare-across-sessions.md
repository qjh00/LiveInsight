# DEV-32 同房间多场对比（FR-CMP-001）

| 项 | 内容 |
|---|---|
| 状态 | 草案待评审（待产品负责人确认后进入 TDD 实现） |
| 需求编号 | REQ-32-01 |
| 对应 PRD | [FR-CMP-001 同房间多场对比](file:///e:/AI/AI-Portfolio/LiveInsight/docs/03-PRD.md#L636)（P1） |
| 对应用户故事 | US-016 纵向复盘：直播运营想对比同房间多场，看问题是否改善 |
| 触发条件 | [07-development-plan.md P1-03](file:///e:/AI/AI-Portfolio/LiveInsight/docs/07-development-plan.md#L949) 进入条件「用户明确提出对比需求」已成立 |
| 上一功能 | DEV-31 多轮追问（T8 收口待确认，见风险） |
| 遵循规范 | SpecDD（规格驱动开发）+ TDD（测试驱动开发，先红后绿）+ PDCA |

---

## §0 背景与目标

**现状**：项目已具备单场主题分析、报告导出（HTML/Markdown）、单轮/多轮问答、Web + 终端 + 飞书三渠道入口。`sessions` 表已物理存储 `room_id`（[db/models.py L20](file:///e:/AI/AI-Portfolio/LiveInsight/src/liveinsight/adapters/db/models.py#L20)），但没有按房间分组/查询的能力，也不存在任何跨场次对比能力（全仓 grep `compare|对比|多场` 仅命中 PRD 计划条目，无实现）。

**目标**：实现「同房间 2–5 场」的主题对比，输出**共同主题 / 新增问题 / 消失问题 / 变化主题**，并标注**每个场次各自的覆盖范围**；所有对比结论的证据仍可回溯到对应场次快照中的原始评论。

**与核心产品价值的关系**：不改变「证据可核查的播后复盘助手」定位，不换目标用户。对比是单场分析的**纵向延伸**（看改善趋势），不是新业务线。证据零信任校验（zero-trust validation，默认怀疑、必须验证才放行）原则延续到跨场次引用。

**为什么不触发完整迭代重来**：这是已批准架构内的增量 P1，不动架构风格（仍是模块化单体 + 端口适配器，ports and adapters，核心定义接口、外部实现可替换的六边形架构）、不动目标用户、不重写现有链路，因此走「简化增量 Spec + 一次确认闸门」，不重启 10 阶段全流程。

---

## §一 适用范围（改 / 不改）

| 模块 | 改/不改 | 说明 |
|---|---|---|
| `sessions` 表 | 不改 | 已有 `room_id` 列，直接复用 |
| `runs / snapshots / conclusions / citations / reports` 表 | **不改结构** | 保持现有 NOT NULL / 外键约束不变，避免回归；对比数据放新表 |
| 新增 `compare_runs / compare_run_inputs / compare_conclusions / compare_citations` 表 | 新增 | 迁移 `0005_compare_tables` |
| `SessionRepository` | 改 | 新增 `find_by_room_id(room_id)` |
| `RunRepository` | 改 | 新增 `find_latest_succeeded_theme_by_session(session_id)` |
| `AnalysisPipeline` | 不改 | 对比用独立 `CompareAppService`，不碰单场管线 |
| `EvidenceService` | 扩展 | 新增多快照证据校验纯函数 |
| `ModelGateway` / `PromptLoader` | 不改（复用） | 对比走同一契约 |
| 新增 `compare_merge` 提示词 | 新增 | 不动现有 v4/v7 提示词，不切换其 active 指针 |
| API | 新增 `routes_compare.py`；`routes_sessions.py` 加 `room_id` 过滤 |
| Web | 新增对比页 + 模板（复用 htmx 轮询模式） |
| IM（终端/飞书） | `im_commands.py` 加 `/compare`；`task_service.py` 扩展对比任务 |
| 报告 | 新增对比报告数据组装 + HTML/MD 渲染（复用原子写 + sha256 模式） |
| 安全中间件 | 不改（自动覆盖） | POST `/compare` 天然受令牌保护；GET 放行 |
| 渠道白名单 | 不改（自动覆盖） | IM `/compare` 走现有 fail-closed 白名单 |

---

## §二 输入输出

### 输入（三入口语义一致）

| 字段 | 类型 | 约束 | 说明 |
|---|---|---|---|
| `session_ids` | `list[str]` | 2–5 个；去重；支持别名或真实 `ses_` ID | 对比的场次 |
| `compare_question` | `str \| None` | ≤200 字；仅 Web/API 支持 | 可选聚焦问题，默认「对比这些场次的主题变化」；IM 本期固定主题对比，不接自由问题（自由问题走 `/ask`） |
| `request_id` | `str \| None` | 显式传入时严格幂等 | 未传自动生成带时间戳唯一键 |

### 输入校验（确定性，由程序实现，不交给模型）

1. `2 ≤ len(session_ids) ≤ 5`，否则拒绝。
2. 所有 `session_id` 可解析（别名 → 真实 ID）；任一不存在 → 拒绝并指出哪个。
3. 所有场次 `room_id` **相同且非空**；任一为空或不一致 → 拒绝（「同房间」硬约束，空 room 不算同房间）。
4. 同一 `session_id` 不重复出现，否则拒绝。
5. 每个场次存在**最新一条 succeeded 状态的 `theme_analysis` run**（取最近 succeeded，最新非 succeeded 则回溯）；任一缺失 → 拒绝，列出缺失场次，提示先 `/analyze`。
6. 每场快照非空（`total_in_range > 0` 且存在 conclusion）；否则该场「无可比内容」→ 整体拒绝（不强行下结论）。

### 输出

- `compare_run_id`、`status`、`room_id`
- `inputs[]`：每场 `session_id / name / theme_run_id / snapshot_id / coverage`（各自覆盖声明原样带出）
- `result.summary`：整体对比一句话
- `result.items[]`：每条含 `category`（`common` 共同 / `appeared` 新增 / `disappeared` 消失 / `changed` 变化）、`label`、`summary`、`evidence_status`、`citations[]`（`source_session_id / selection_key / status / reason / comment_excerpt`）
- `stage_ms`：各阶段耗时埋点（与现有惯例一致）
- 报告：`compare` succeeded 后可导出 HTML / Markdown

---

## §三 业务规则（BR-32-xx）

- **BR-32-01 同房间**：`room_id` 一致且非空才允许对比。
- **BR-32-02 数量**：2–5 场。
- **BR-32-03 前置分析**：每场必须已有 succeeded 主题分析；对比**不触发、不重跑**单场分析。
- **BR-32-04 证据零信任**：对比结论的每条证据引用必须是 `(source_session_id, selection_key)` 二元组，且能在该场次快照中解析到原文；解析失败 → 该引用标记 `invalid` 且不展示原文；一条结论所有引用均 invalid → 标记「证据不足」但保留结论（沿用现有哲学，不删除模型意图）。
- **BR-32-05 覆盖披露**：对比结果必须展示**每个输入场次各自**的覆盖声明（来自其快照 `coverage_json`：评论数、分块数、采样策略、空档数），不得只给合计数。
- **BR-32-06 不可比拒绝（fail-closed）**：任一场缺分析 / 快照空 / room 不一致 / 数量越界 / 重复场次 / 别名解析失败 → **整体拒绝**，不创建半成品 `compare_run`，对应 PRD GWT 第 2 条「不强行下结论」。
- **BR-32-07 幂等**：同 `request_id` 永远对应同一个 `compare_run`；未传 `request_id` 自动生成带时间戳唯一键，允许对同组场次重跑。
- **BR-32-08 状态机**：复用 `RunStatus` 语义 `queued → running → {succeeded / empty / failed / interrupted}`；应用启动时遗留 `running` 自动标记 `interrupted`，不自动重跑（与现有 runs 启动钩子一致）。
- **BR-32-09 观测**：`compare_runs` 记录 `model_id`、`prompt_id / prompt_version / prompt_sha256`、各阶段 `stage_ms`、`error_kind / error_stage / error_detail_masked`，口径与 `runs` 表一致。
- **BR-32-10 提示词治理**：新增 `prompt_id = compare_merge`，从 v1 起；通过 `PromptRegistry` 加载并校验 SHA-256；模板变量走白名单；不内联在业务代码；运行记录 prompt 指纹；变更走注册表指针（不动业务代码）。
- **BR-32-11 不重算、可复现**：对比只读各场次**已落库**的 conclusions，不重新调主题分析、不重新冻结快照；`compare_run_inputs` 记录当时使用的 `theme_run_id / snapshot_id`，后续场次重分析不影响历史对比结果。
- **BR-32-12 IM 回发**：`/compare` 先回执任务号，后台执行完成后以**纯文本**回发对比摘要（共同/新增/消失/变化 各类前若干条 + 覆盖提示 + Web/报告查看引导）；回发失败记 reply 账，支持幂等重发不重跑（复用 `task_service.mark_reply`）。
- **BR-32-13 报告导出**：`compare` succeeded 后可导出 HTML/MD；报告**只消费 DB 持久化结果、不调模型**；原子写 + sha256；内容含每场覆盖声明与可核查证据。
- **BR-32-14 令牌**：Web/API 写操作 `POST /compare` 受令牌中间件保护；GET 放行。
- **BR-32-15 日志脱敏**：不记问题原文、评论文本、昵称、凭证（沿用现有纪律）。

---

## §四 异常与安全边界

| 场景 | 处理 | HTTP / 行为 |
|---|---|---|
| 场次数量越界 / room 不一致 / 缺分析 / 快照空 / 重复 / 别名失败 / 问题超长 | 整体拒绝 | 400 + 具体原因（fail-closed，不建半成品） |
| `compare_run` 不存在 | — | 404 |
| 非令牌写请求 | 中间件拦截 | 403 |
| IM 非白名单用户 | 现有白名单拦截 | 拒绝并引导填 `open_id` |
| 模型可重试错误（限流/超时/服务端/网络） | 指数退避最多 3 次，429 取 Retry-After | 沿用现有网关 |
| 模型契约错误 / 鉴权错误 | 不重试，整体 failed | 不展示部分结果 |
| 模型引用不属于任何输入场次的 `selection_key` | 标记 invalid 丢弃 | 不展示原文 |
| 模型编造不存在的 `source_session_id` | 该引用拒绝 | invalid |
| 应用重启遗留 running | 标记 interrupted | 不自动重跑 |
| 并发同组重复提交 | `request_id` 幂等 | 不重复调模型 |

安全边界由**确定性程序**实现（BR-32-01/02/04/06/14），提示词不承担安全职责。

---

## §五 验收标准（Given-When-Then）

| 编号 | 场景 | 预期 |
|---|---|---|
| A-32-01-01（PRD GWT1） | 两场同房间且各有 succeeded 主题分析，提交对比 | 输出共同/新增/消失主题，且标注各自覆盖范围 |
| A-32-01-02（PRD GWT2） | 两场数据范围不可比（某场缺分析），提交对比 | 返回 400 并明确提示不可比原因，不产生结论 |
| A-32-01-03 | 选中场次 room_id 不一致，提交 | 400 拒绝 |
| A-32-01-04 | 选中 1 场或 6 场，提交 | 400 拒绝 |
| A-32-01-05 | 某场无 succeeded 分析，提交 | 400 并列出该场，提示先分析 |
| A-32-01-06 | 对比结论引用了某场快照不存在的 key | 该引用标记 invalid，原文不展示 |
| A-32-01-07 | 同 request_id 重复提交 | 返回同一 compare_run，不重复调模型 |
| A-32-01-08 | compare 成功后导出 html/md | 文件生成 + sha256 入库，内容含每场覆盖与证据 |
| A-32-01-09 | IM `/compare` 合法场次 | 回执任务号，完成后回发纯文本摘要，记 reply 账 |
| A-32-01-10 | 非令牌 POST `/compare` | 403 |
| A-32-01-11 | compare 运行中应用重启 | 遗留 running 标记 interrupted，不自动重跑 |
| A-32-01-12 | 对比结论所有证据引用均 invalid | 该结论标记「证据不足」但保留 |

---

## §六 TDD 测试设计（先红后绿，验证失败再写实现）

| 用例编号 | 模块 | 场景 | 预期 | 优先级 |
|---|---|---|---|---|
| UT-32-10 | `domain/compare.py` | 场次数量 1/6 | 拒绝 | 高 |
| UT-32-11 | `domain/compare.py` | room_id 不一致 / 为空 | 拒绝 | 高 |
| UT-32-12 | `domain/compare.py` | 重复 session_id | 拒绝 | 高 |
| UT-32-13 | `domain/compare.py` | 幂等键计算确定性 | 同输入同键 | 高 |
| UT-32-20 | `evidence_service` | 引用的 key 不属于该场快照 | invalid | 高 |
| UT-32-21 | `evidence_service` | 一条结论全部引用 invalid | 证据不足但保留 | 高 |
| UT-32-22 | `evidence_service` | source_session 不在输入内 | invalid | 高 |
| UT-32-30 | `compare` service | fake model 正常输出 | 持久化结论+引用成功 | 高 |
| UT-32-31 | `compare` service | fake model 契约错误 | failed，不部分落库 | 高 |
| UT-32-32 | `compare` service | 可重试错误最终成功 | attempts 回填真实次数 | 中 |
| UT-32-33 | `compare` service | 某场缺分析 | 400 类拒绝，不建 run | 高 |
| UT-32-34 | `compare` service | 幂等：同 request_id 重复提交 | 返回同一 run | 高 |
| UT-32-40 | API | POST /compare 合法 → 202 | 返回 compare_run_id | 高 |
| UT-32-41 | API | 非法输入 → 400 | 具体原因 | 高 |
| UT-32-42 | API | 非令牌 POST → 403 | 中间件拦截 | 高 |
| UT-32-43 | API | GET /compare/{id} progress htmx | 状态/进度片段 | 中 |
| UT-32-50 | IM | `/compare` 解析 + 回执 | 任务号回执 | 高 |
| UT-32-51 | IM | `/compare` 缺分析场次 | 提示先 /analyze | 高 |
| UT-32-52 | IM | 完成后回发 + reply 记账 | 纯文本摘要 + mark_reply | 中 |
| UT-32-60 | 报告 | 导出 html/md | 文件 + sha256 + 幂等 | 高 |
| UT-32-61 | 报告 | 内容含每场覆盖 + 证据 | 渲染断言 | 中 |
| UT-32-70 | Web | 选场次→提交→轮询→展示 | e2e 流程 | 中 |
| UT-32-99 | 全量回归 | 现有 642+ 用例 | 全部通过 | 高（T12 执行） |

---

## §七 非目标（明确不做）

- 不自动触发缺失场的主题分析（产品负责人已确认：必须先有单场分析）。
- 不做跨房间对比。
- 不做实时对比。
- 不做趋势图 / 时序折线图（属独立需求 FR-TREND-001）。
- 不做对比维度的多轮问答 / 追问（本期 compare 无追问）。
- 不重新分析评论、不重新冻结快照。
- 不修改 `runs / snapshots / conclusions / citations / reports` 表结构。
- 不切换现有提示词 active 指针（theme v4 / qa v7 保持不动）。

---

## §八 待确认事项

**已由产品负责人确认**：
1. 前置条件：每场必须先完成主题分析。
2. 场次数量上限：2–5 场。
3. 入口范围：Web + REST API + 飞书/终端命令（三入口）。
4. 报告导出：本期一并做 HTML + Markdown。

**遗留**：无。如实现中发现新的范围分歧，回到本规格增补并重新确认。

---

## §九 影响范围与风险

**影响模块**：`domain`（规则 + 契约）、`adapters/db`（迁移 + 仓储）、`application`（compare 服务、报告、证据校验扩展、IM 命令、task_service）、`api`（新路由 + sessions 过滤）、`web`（新页面 + 模板）、`prompts`（新提示词 + 注册表）、`tests`、`docs`。

**主要风险与对策**：
1. **DEV-31 未收口**：`progress.md` 显示 DEV-31 T8 收口待确认，可能与本功能改同一批文件（`task_service.py`、`im_commands.py`、`web` 模板）。对策：实现前先核对 DEV-31 是否已合入主干，必要时先完成其收口或显式错开文件。
2. **后台 v7 评估占用模型 API**：真实冒烟 / AI Evals 需安排在评估结束后或夜间折扣时段，且**先报批预算**再执行（用户硬约束）。开发与单测全程用假模型，不产生 API 开销。
3. **`compare_merge` 提示词质量未知**：先小批量 golden eval，不达标则迭代 v2（仅改注册表指针，业务代码零改动），未达标不宣称完成。
4. **IM 文本过长**：限制回发条数，引导用户看 Web 页 / 下载报告。
5. **多快照证据校验 N+1 查询**：批量解析各场次快照，避免逐引用查库。

**回滚**：所有改动为增量（新表、新文件、新路由、新提示词），删除即可回滚，不影响现有单场分析 / 问答 / 报告链路。
