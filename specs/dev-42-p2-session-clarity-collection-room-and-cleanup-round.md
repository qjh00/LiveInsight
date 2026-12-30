# SpecDD：DEV-42 P2 轮——场次概念说明、真实采集直播间地址与开发库测试数据清理

> **规格驱动开发（Specification-Driven Development，SPEC DD：先形成可评审规格，确认后再写测试与业务代码）文档。**
> 适用任务：DEV-42「P2 三件事：新建场次概念说明与流程引导（反馈 4）、真实采集页面填写直播间地址（反馈 5）、开发库测试数据清理」。
> 对应需求：产品负责人 2026-12-20 反馈与 `specs/dev-41-session-data-ux-and-evidence-round.md` §1.4 / §12 中延期的 P2 项；关联既有需求 FR-SES-001、FR-COL-001、FR-COL-002、FR-IMP-001、FR-DATA-001、FR-CMP-001、SEC-004、SEC-007。
> **状态：已实现并通过自动化回归、Fake 隔离走查、T7 白名单清理执行与清理后性能最终复测（2026-12-20）。** 增量技术方案见 [dev-42-p2-technical-design.md](file:///E:/AI/AI-Portfolio/LiveInsight/specs/dev-42-p2-technical-design.md)。本文是增量 PRD / Spec，不重写产品 PRD；未涉及的既有需求（`docs/03-PRD.md`、`docs/04-UX-design.md`、`specs/dev-37-*.md`、`specs/dev-41-*.md` 及其余既有规格）保持有效。
> **本轮流程：完整迭代流程**（涉及场次管理/数据与评论模板、采集启动接口与采集应用服务、一次性运维清理脚本、测试与文档同步）。
> **本轮约束：零模型调用、零提示词切换、零数据库 schema（数据库表结构）迁移、不修改分析/问答/对比领域算法。** 如实现需要新增字段级只读配置或提示文案，优先复用现有 `sessions.room_id` 与现有接口；接口只允许向后兼容的可选输入，不破坏旧调用方。

---

## 0. 当前问题、用户场景与本轮目标

### 0.1 已发现问题（证据 = 代码现状 + 产品负责人反馈 + 当前库只读观察）

| # | 问题 | 证据（文件/位置） | 影响 | 原编号 | 优先级 |
|---|---|---|---|---|---|
| B-42-01 | **新建场次概念不清**：新建表单没有解释“场次是什么、和上传/真实采集什么关系”，字段“房间 ID（选填）”只提示用于多场对比；用户建完场次后不知道下一步要进「数据与评论」放数据 | `sessions/manage.html` L153-L176（新建表单）、L124（房间展示）；`sessions/data_home.html` L374-L379（空库提示只在无任何场次时出现，当前场次无数据没有引导） | 理解成本高、误以为建场会自动采集或生成评论；建完场次停在场次管理页不知道下一步 | 反馈 4 | P2 |
| B-42-02 | **真实采集页面没有填写直播间地址的地方，地址来源不透明**：/data 真实采集卡只读展示全局配置 `LIVEINSIGHT_COLLECTOR_ROOM_URL`；`_collector_panel.html` 仅在“合规开启且全局地址非空”时才出现“开始真实采集”，地址为空时只提示改 `.env`；场次已有 `room_id` 也不会展示在采集卡里 | `sessions/data_home.html` L200-L212；`sessions/_collector_panel.html` L20-L31；`config.py` L89-L90；`application/collection.py` L114-L119（`room_id 参数 > Session.room_id > session_id`）；`routes_collection.py` L66-L86（start 不接收页面输入） | 用户不知道采集地址从哪来、无法按场次填写；场次已有房间也可能被全局配置遮蔽；无地址时回退 `session_id` 当作 URL，属于无效目标 | 反馈 5 | P2 |
| B-42-03 | **采集器模式不透明、平台错配**：真实采集卡显示的是全局 `collector_platform`，不是当前场次平台；`CollectorPool` 的 `provider=auto` 在“合规开启但全局地址为空”时仍回退 FakeCollector，页面却统一写“真实采集”，Fake 产出还写入 `source_type=live_comment`（界面显示“实时采集”）；当前场次平台为 `custom` 时池不支持该平台，启动会失败 | `adapters/collector/pool.py` L71-L88、L153-L163；`config.py` L92、L99-L103；`application/collection.py` L147、L161；`domain/session_rules.py` L22；`routes_pages.py` `_collector_for_session` 无模式字段 | 用户以为在真实采集，实际可能是演示采集器；自定义平台用户点击采集得到不友好错误 | 反馈 5 延展 | P2 |
| U-42-04 | **地址保存与再次进入缺失**：`PATCH /api/v1/sessions/{sid}` 已支持 `room_id`，但页面无编辑入口；采集卡看不到已保存的场次地址 | `routes_sessions.py` `SessionUpdate.room_id`；`manage.html` 仅有重命名，没有地址/平台编辑；`data_home.html` 采集信息未展示 `session.room_id` | 每次采集都要改全局 `.env` 并重启，无法一场一直播间 | 反馈 5 | P2 |
| D-42-05 | **开发库混有测试数据，缺少安全清理工具**：当前开发库（2026-12-20 只读统计）共 29 个场次，其中存在 `room_bug_qa_004`、`room_qa_demo`、`https://live.bilibili.com/test`、`https://live.bilibili.com/22637261` 等明显测试/演示房间，影响筛选、对比房间下拉与演示观感。现有 `DataManagementService` 支持单场 preview/execute 级联删除与审计，但缺少“显式白名单 + 强制备份 + dry-run 清单 + 复核报告”的批量清理工具；且不能由程序擅自判断哪些是测试数据 | `application/data_management.py` L128-L176、L402-L534；`api/routes_data.py`；`data/liveinsight.db` 只读统计 | 演示/对比被测试数据干扰；手工写 SQL 清理风险高 | 反馈（P2 清单） | P2 |

> 说明：B-42-02 的回答——**当前真实采集地址只来自服务启动时的全局环境变量 `LIVEINSIGHT_COLLECTOR_ROOM_URL`**（`config.py`）；场次虽保存 `room_id`，但页面既看不到也没有编辑入口，且全局地址为空时页面根本不显示开始按钮。本轮把地址来源搬到「当前场次」上，并保留全局配置作为兜底。

### 0.2 用户场景

1. **第一次建场**：用户打开 `/`「场次管理」→ 在新建表单看到“场次是数据容器、新建不会自动采集/生成评论”的说明 → 填写名称、平台、房间 ID/直播间地址（选填）→ 创建成功 → 页面提示“新场次已创建”，给出「去数据与评论」入口；进入 `/data` 后若当前场次无数据，看到“上传评论文件或开启真实采集”的引导。
2. **按场次填写采集地址**：运营在 `/data` 当前场次看到“真实采集”卡片：显示当前场次平台、采集器模式（真实 Playwright / 演示 Fake）、目标直播间地址输入框（预填当前场次已保存地址；未保存时提示全局默认）→ 填入 B站直播间地址或纯数字房间号 → 点击「保存地址」或直接「开始采集」→ 地址规范化并保存到该场次 → 开始采集后卡片显示采集中、目标地址与模式 → 停止后地址仍在，下次进入自动回显。
3. **地址写错/不支持平台**：用户填了 `javascript:...`、内网地址、其他域名或当前场次是 `custom` 平台 → 页面/接口给出明确中文错误，不启动采集、不修改已保存地址；`custom` 平台用户被引导去上传评论文件。
4. **开发库数据治理**：产品负责人运行候选清单命令（只读）→ 查看每个场次的名称/房间/评论数/批次数/运行数并勾选白名单 → 写入清单 → 先 dry-run 确认将删数量 → 工具自动备份数据库到 `backup/` 后仅删除白名单场次 → 输出复核报告，其他场次逐表计数不变。

### 0.3 本轮目标（P2 全部必达，零模型费用）

1. **R-42-01 场次概念与流程引导**：在 `/` 新建表单、`/data` 无数据状态、创建成功回执处，用固定中文文案讲清“场次=数据容器、新建不产生数据、建完去 /data 上传或采集”；`room_id` 字段文案解释其“对比分组 + 采集默认地址”的双重用途。
2. **R-42-02 采集地址可视化与保存**：`/data` 真实采集卡显示当前场次平台、采集器模式、采集目标地址；当合规开关开启时提供地址输入框与「保存地址」；地址复用 `sessions.room_id` 持久化（零 schema 变更），不破坏多场对比按房间分组。
3. **R-42-03 采集启动使用场次地址**：采集启动优先级「本次页面输入 > 场次已保存地址 > 全局 `LIVEINSIGHT_COLLECTOR_ROOM_URL`」；纯数字房间号按场次平台规范化为官方直播 URL；域名/协议/长度白名单校验，失败给中文错误且不启动、不落库；真实采集器模式下无地址不再把 `session_id` 当 URL。
4. **R-42-04 采集器模式与平台诚实展示**：明确区分“真实采集器（Playwright）”与“演示采集器（Fake）”；`custom` 等不支持的平台不提供真实采集启动并给出上传引导；不改采集算法与批次数据模型。
5. **R-42-05 开发库测试数据清理**：新增一次性运维脚本 `scripts/cleanup_test_sessions.py`（候选只读清单 + 显式白名单清单 + 强制备份 + 复用 `DataManagementService` 单场级联删除/审计 + 复核报告）；**本规格阶段不执行删除**，实现后先产出候选清单交产品负责人确认，确认后再执行；页面不新增删除入口。
6. **R-42-06 测试与文档同步**：新行为按 TDD 先写红灯测试；更新受影响既有测试（不删弱断言）；同步 `docs/04-UX-design.md`、`docs/指引手册.md`、`docs/progress.md`、`docs/decision-log.md`、`specs/dev-41-*.md` 修订说明。

### 0.4 本轮非目标（明确不做）

| 非目标 | 原因 / 去向 |
|---|---|
| 场次列表批次计数 N+1 查询专项优化、`/analysis` 主来源统计性能优化 | P3，下一轮；本轮仅在改动页面时避免新增明显查询 |
| 页面内删除场次 UI、批量删除 API、自动识别/自动清理测试数据 | 本轮只做白名单运维脚本；删除入口与自动判定风险高，需产品负责人逐项确认 |
| 数据库 schema/迁移（新增 `live_room_url` 等列） | 本轮复用 `sessions.room_id`，零 schema 变更 |
| 修改真实采集器协议、Playwright 反爬/登录流程、绕过访问控制/验证码/频率限制 | 合规红线；本轮只做地址输入、校验、保存、传递与模式展示 |
| 把 FakeCollector 产出改成“模拟”来源类型、改造批次/评论数据模型 | 涉及历史数据口径与大量测试，本轮仅做清晰模式警示；如需要另开一轮评估 |
| 场次平台在线编辑、别名编辑、重命名之外的新场次元数据编辑 UI | 平台在新建时选择；本轮不新增平台切换（避免历史批次与采集器错配）；地址编辑仅服务真实采集 |
| 开发库备份/日志目录自动清理、数据库 VACUUM 等运维动作 | 保留声明继续有效（SEC-007）；本轮清理只删白名单场次的 DB 业务记录与所属报告文件 |
| 新建场次向导多步弹窗、新手指引步骤、视频教程 | 成本高；本轮采用就地文案 + 结果回执 + 空数据引导即可解决反馈 4 |
| 视频导入入口、上传两段式预览、新文件格式 | 维持 DEV-37 边界 |
| 提示词、模型、Judge、评估口径、付费模型调用 | 零模型调用；如需真实模型走查先报预算 |
| 分享页、报告导出内容格式、飞书/终端命令回复格式 | 不改 |
| 生产部署、提交推送 | 不执行 |

---

## 1. 需求编号、范围与信息架构变化

### 1.1 功能变更总表

| 需求编号 | 事项 | 类型 | 优先级 | 涉及变更物 |
|---|---|---|---|---|
| R-42-01 | 场次概念说明、建场成功回执与无数据引导 | 体验优化（信息解释） | P2 | `sessions/manage.html`、`sessions/data_home.html`、`api/routes_pages.py` |
| R-42-02 | 当前场次直播间地址展示、输入与保存 | 新功能（轻量） | P2 | `sessions/data_home.html`、`sessions/_collector_panel.html`、`api/routes_collection.py`、`api/routes_pages.py` |
| R-42-03 | 采集启动地址解析、规范化、白名单校验与持久化 | 功能 + 安全边界 | P2 | 新增纯函数模块（建议 `domain/collection_target.py`）、`application/collection.py`、`api/routes_collection.py` |
| R-42-04 | 采集器模式/平台展示、`custom` 平台拦截与引导 | 体验 + 诚实标注 | P2 | `sessions/_collector_panel.html`、`routes_pages.py`、`api/routes_collection.py` |
| R-42-05 | 开发库测试数据清理运维脚本（白名单 + 备份 + 审计 + 报告） | 运维工具 + 数据治理 | P2 | 新增 `scripts/cleanup_test_sessions.py`、测试、`backup/` 清单与备份 |
| R-42-06 | 文档与测试同步 | 工程纪律 | P2 | `tests/**`、`docs/04-UX-design.md`、`docs/指引手册.md`、`docs/progress.md`、`docs/decision-log.md`、`specs/dev-41-*.md` |

### 1.2 信息架构（IA，信息架构：页面模块怎么分组、怎么跳）

**顶栏与二级页签不变**：顶栏固定三项「场次与数据 / 分析工作台 / 多场对比」；二级页签仍只有「场次管理 `/`」「数据与评论 `/data`」。

本轮不新增页面；仅在两页增加说明/表单/引导，不改变页面归属：

| 位置 | 新增/调整内容 |
|---|---|
| `/` 场次管理 · 新建场次区上方 | “场次是什么 / 建完场次下一步做什么”说明卡（固定文案，见 §2.1） |
| `/` 场次管理 · 新建表单字段 | 「房间 ID / 直播间地址（选填）」文案与提示更新，解释双重用途 |
| `/` 场次管理 · 新建成功回执 | 新建成功跳转 `/?session_id={sid}&created=1` 时显示“新场次已创建”横幅与「去数据与评论」按钮（不自动生成数据） |
| `/data` 数据与评论 · 当前场次无数据 | 显示零数据引导卡（可同时看到下方上传/采集卡） |
| `/data` 数据与评论 · 真实采集卡 | 当前场次平台、采集器模式徽标、目标地址输入与「保存地址」、采集开始表单携带 `room_url`、采集中显示实际目标地址与模式 |
| 无变化 | 上传、评论概览、实时雷达、批次历史、最近评论、全局概览、分析工作台、多场对比的结果/算法 |

### 1.3 接口变化表（向后兼容，仅可选项）

| 接口 | 变化 | 兼容要求 |
|---|---|---|
| `GET /` | 新增可选查询参数 `created=1`（仅用于显示新建成功回执） | 无 `created` 参数时行为与 DEV-41 一致；不写库 |
| `GET /data` | 上下文增加当前场次平台/已保存地址/采集器模式等只读展示字段 | 页面路径、参数（`session_id`、`uploaded`）与 404/空态行为不变 |
| `PATCH /api/v1/sessions/{sid}` | **不新增字段**，复用现有 `room_id` 保存地址 | 现有校验与重命名/别名逻辑不变；前端「保存地址」调用它 |
| `POST /api/v1/collections/{session_id}/start` | 允许可选输入 `room_url`（表单字段 `application/x-www-form-urlencoded` 或查询参数）；不传时按优先级回退 | 旧调用方不传 `room_url` 仍可工作（真实采集器需有场次/全局地址，否则返回明确错误；Fake 演示模式保持旧兼容）；响应仍保留 `collector_id`、`batch_id`、`session_id` 三个字段，不删除不改名 |
| `GET /sessions/{sid}/collector`（HTML 片段） | 上下文增加平台/地址/模式；采集中增加目标地址展示 | 路由、HTMX 目标、HTML 结构兼容；不输出令牌/密钥 |
| `/api/v1/**` 其他接口 | **零改动** | 不新增删除接口；不修改分析/问答/对比/导入/分享契约 |
| 数据库 | **零 schema 变更** | 复用 `sessions.room_id`；清理脚本只删白名单场次数据，不改表结构 |

---

## 2. 变更后的功能、页面、输入输出与业务规则

### 2.1 场次概念说明与流程引导（R-42-01）

#### 2.1.1 文案与位置（固定中文，实施时按此落地，允许微调标点不改变语义）

1. **`/` 新建场次表单上方说明卡**（常驻，不使用弹窗）：
   - 标题：`场次是什么？`
   - 正文：
     - `一个场次 = 一场直播的数据容器：评论、导入/采集批次、主题分析、问答和多场对比都归到某个场次名下。`
     - `新建场次只创建空场次，不会自动采集评论，也不会自动生成数据。`
     - `建好场次后，点该行「管理数据」进入「数据与评论」：上传评论文件（CSV / XLSX / JSON），或在合规开关开启后开启真实采集。`
2. **`房间 ID / 直播间地址（选填）` 字段提示**：
   - 标签：`房间 ID / 直播间地址（选填）`
   - 占位符：`B站房间号或直播地址，如 22637261 或 https://live.bilibili.com/22637261`
   - 字段下提示：`同一房间的场次才能做多场对比；这里填写的地址也会作为「数据与评论」真实采集的默认直播间地址。`
3. **新建成功回执**：
   - 创建成功后浏览器跳到 `/?session_id={新 sid}&created=1`（保留 DEV-41 “停留在场次管理并选中新场次”的行为）。
   - 当 `created=1` 且当前场次存在时，在二级页签下方显示提示条：
     `新场次已创建：这是一个空场次。下一步请到「数据与评论」上传评论文件或开启真实采集。`
     右侧按钮：`去数据与评论` → `/data?session_id={sid}`；`知道了` 为普通链接 `/?session_id={sid}`（去掉 `created` 参数）。
   - 不因创建场次自动写入评论、批次或运行记录。
4. **`/data` 当前场次零数据引导**：
   - 条件：当前场次存在，且 `total_comments == 0` 且 `batch_count == 0` 且无任何运行记录（或至少 `total_comments == 0` 且 `batch_count == 0`，以评论/批次为准，不用额外重查询）。
   - 位置：当前场次信息下方、评论概览上方；文案：
     `当前场次还没有数据。场次只是数据容器，评论需要通过下方「上传评论文件」或「真实采集」进入本场次。`
   - 有数据后不显示该引导，避免长期占屏。

#### 2.1.2 输入输出与规则

- 新建场次仍使用现有 `POST /api/v1/sessions`：字段 `name`、`platform`、`room_id`（选填）、`alias`（选填）；返回 `session_id`；JS 跳转到 `/?session_id=<sid>&created=1`。
- `created` 只接受 `"1"` 视为真；其他值忽略且不显示回执横幅；该参数不参与筛选、不写库、不改变当前场次解析（仍以 `session_id` 为准）。
- `/` 筛选/重置链接仍按 DEV-41 规则，不强制携带 `created`。

### 2.2 当前场次直播间地址：展示、输入与保存（R-42-02）

#### 2.2.1 真实采集卡展示结构（`/data`）

真实采集卡自上而下：

1. **合规开关状态**（沿用）：已开启 / 未开启（未开启继续显示 `LIVEINSIGHT_ALLOW_REAL_COLLECTION=true` 提示）。
2. **当前场次信息（只读）**：
   - `当前场次平台：{{ session.platform_label }}`（不再错用全局 `collector_platform`）
   - `采集器模式：` 徽标：
     - 池模式为真实（Playwright）→ `真实采集器（Playwright）`
     - 池模式为演示（Fake）→ `演示采集器（Fake）` + 提示 `当前为本地演示采集器：不会访问真实直播间，产出仅用于演示/测试。`
     - 模式来源：`app.state.collection_app` 使用的 `CollectorPool.provider`（只读属性），不从模板猜测。
   - `目标直播间地址：` 显示当前有效来源说明：
     - 当前场次已保存地址非空 → 展示该地址，并标注 `来源：当前场次`
     - 当前场次为空、全局 `LIVEINSIGHT_COLLECTOR_ROOM_URL` 非空 → 展示全局地址，并标注 `来源：全局配置（LIVEINSIGHT_COLLECTOR_ROOM_URL）`
     - 均为空 → `未设置`
3. **地址编辑表单（仅合规开关开启时展示可提交控件）**：
   - `<input type="text" id="collector-room-url" name="room_url" maxlength="500" value="{{ 当前场次已保存地址或空 }}" placeholder="B站/抖音/快手直播间地址或纯数字房间号">`
     - 预填值只来自场次已保存的 `session.room_id`（避免误把全局默认写进场次）；若为空且全局默认非空，在输入框下方提示 `留空时将使用全局默认地址：{{ 全局地址 }}`。
   - 按钮：
     - 「保存地址」（`type="button"`，JS 调用 `PATCH /api/v1/sessions/{sid}` 提交 `{"room_id": <规范化目标>}`；成功后刷新当前页并保持当前场次；失败在表单下方就地显示中文错误）。
     - 「开始采集」：直接提交表单到 `POST /api/v1/collections/{sid}/start`（HTMX 表单，携带 `room_url` 字段）。当输入框有值且与已保存地址不同，服务端在启动前先规范化、校验、保存到 `sessions.room_id`，再启动采集。
   - 若当前场次平台不在真实采集支持列表（`bilibili` / `douyin` / `kuaishou`）：不渲染“开始采集”提交按钮（或禁用并说明），显示：
     `当前场次平台为「{{ session.platform_label }}」，真实采集暂不支持该平台；请使用上方「上传评论文件」导入评论。`
     地址输入框仍可作为房间标识保存（便于对比分组），但点击「保存地址」后只保存不启动。
4. **采集中状态**（沿用并补充）：
   - 现有采集器 id、状态、评论产出、空档、停止按钮、`最新评论见下方「最近评论」`。
   - 新增展示：`目标地址：{{ active_collector.room_url }}` 与 `模式：{{ 真实采集器 / 演示采集器 }}`。
5. **合规开关关闭时**：
   - 保持“真实采集功能未启用”提示；只读展示当前场次平台、采集器模式与已保存/全局目标地址；**不渲染地址输入与保存/开始按钮**（避免误解可在未开通时操作采集）。

#### 2.2.2 地址字段的双重用途说明

- `sessions.room_id` 同时承担：
  1. **多场对比分组键**：`/compare` 的房间里只保留“同一 `room_id` 至少 2 场已完成主题分析”的房间；
  2. **真实采集默认地址**：当前场次启动采集时地址优先来源。
- 保存地址属于修改场次元数据，保存前页面在地址输入框下方固定提示：
  `该地址会保存为当前场次房间标识，同时用于多场对比分组与真实采集默认地址。`
- 保存成功后，场次管理列表、分析工作台选项、对比页房间下拉按现有读取逻辑自然反映新 `room_id`；不需要清缓存或重建索引。

#### 2.2.3 保存接口行为

- 「保存地址」调用现有 `PATCH /api/v1/sessions/{sid}`，请求体 `{"room_id": "<规范化后的地址>"}`：
  - 空输入：不提交请求，前端提示 `请先填写直播间地址或房间号`。
  - 非法输入：前端可先按同一规则探测，最终以服务端校验为准；服务端返回 400 时显示 `data.message`（见 §2.3.3）。
  - 成功（200）：刷新页面，地址输入框回显保存值，场次列表/对比分组随之为新值。
- 不新增“清空地址”按钮（非目标）；如后续需要清空，另开需求评估对对比分组的影响。
- `PATCH` 现有 `room_id` 白名单校验允许任意字符串；本轮新增的地址合法性校验在采集/保存地址链路中执行（由辅助纯函数统一），不改变 `PATCH /api/v1/sessions` 对旧测试与其它调用方的既有宽松行为；但「保存地址」前端提交前按同一纯函数拒绝明显非法地址（错误提示一致）。

### 2.3 采集启动地址解析、规范化与校验（R-42-03）

#### 2.3.1 纯函数模块（建议 `src/liveinsight/domain/collection_target.py`）

职责（零框架依赖、可单测）：

1. `supports_real_collection(platform: str) -> bool`：仅 `bilibili`、`douyin`、`kuaishou` 返回 True；`custom` 及其他返回 False。
2. `normalize_room_target(platform: str, raw: str) -> str`：
   - 入参先 `strip()`；空 → 抛 `CollectionTargetError("ROOM_URL_REQUIRED", "请填写直播间地址或房间号")`。
   - 纯数字（正则 `^\d{1,20}$`）：
     - `bilibili` → `https://live.bilibili.com/{数字}`
     - `douyin` → `https://live.douyin.com/{数字}`
     - `kuaishou` → `https://live.kuaishou.com/u/{数字}`
     - 平台不支持 → 抛 `COLLECTOR_PLATFORM_UNSUPPORTED`
   - 完整 URL：必须为 `https://`（不接受 `http://`、`javascript:`、`file:`、`data:` 等其它协议），长度 ≤ 500；使用标准库解析：
     - 必须含 hostname；禁止用户名/密码（`userinfo` → 非法）；
     - hostname 转小写后必须在平台官方直播域名白名单：
       - `bilibili`: `live.bilibili.com`
       - `douyin`: `live.douyin.com`
       - `kuaishou`: `live.kuaishou.com`
     - 禁止内网/回环/链路本地地址与非常规端口（仅允许 443 缺省端口；显式 `:443` 可规范化去掉）；路径不应为空（`/` 允许）；拒绝空白字符、控制字符与 `..` 之外的异常编码由解析器处理。
     - 规范化输出：`https://{host}{path}`（去掉 query/fragment 或保留？**默认规范化保留 path，丢弃 query/fragment 以外的跟踪参数**，以避免把带 token/跟踪参数写入 DB；见 §5 Q5）。
   - 其它字符串（非数字非 URL）→ 抛 `CollectionTargetError("COLLECTOR_ROOM_URL_INVALID", "<中文原因>")`。
3. `resolve_room_target(platform: str, explicit_raw: str | None, session_room_id: str | None, global_default: str | None) -> tuple[str | None, str]`：
   - 优先级：`explicit_raw`（非空）→ `session_room_id`（非空）→ `global_default`（非空）→ `(None, "missing")`。
   - 返回 `(规范化的 URL 或 None, 来源标识："explicit" | "session" | "global" | "missing")`。
   - 只要最终有值就必须经过 `normalize_room_target(platform, value)` 校验并返回规范化结果；若优先级高的来源非法，直接抛错，**不回退**到低优先级来源（避免“我填了错的却悄悄用了全局地址”）。
   - 全局默认来自设置值，同样受白名单校验；若全局默认不合法（例如旧环境变量填了非白名单域名），真实采集模式下按错误提示处理，不静默导航。
4. `CollectionTargetError`：含 `code`（稳定字符串：`ROOM_URL_REQUIRED` / `COLLECTOR_ROOM_URL_INVALID` / `COLLECTOR_PLATFORM_UNSUPPORTED`）、`message`（中文可展示）、`field`（`room_url`）。

#### 2.3.2 采集应用服务规则（`CollectionAppService.start_collection`）

- 新增可选参数 `room_url: str | None = None`，保留原 `room_id` 参数兼容（旧调用/测试可继续传 `room_id`；`room_url` 与 `room_id` 都提供时以 `room_url` 为准，或统一合并为 `explicit`）。
- 规则：
  1. 合规开关关闭 → 抛 `PermissionError`（路由 403 `COLLECTION_DISABLED`，不变）。
  2. 场次不存在 → `ValueError("SESSION_NOT_FOUND: ...")`（路由 404，不变）。
  3. 若 `session.platform` 不支持真实采集：
     - 当池模式为真实采集器（Playwright）或调用方显式提供了 `room_url` → 抛 `CollectionTargetError("COLLECTOR_PLATFORM_UNSUPPORTED", ...)`，路由 400，不启动、不落库；
     - 当池模式为演示（Fake）且双方都没给地址（旧测试/演示场景）→ 保持旧兼容：允许启动（仅演示，不访问真实地址）。
  4. 解析地址优先级 `explicit > session.room_id > global env`；得出有效地址 `effective_url`：
     - **真实采集器（Playwright）**：`effective_url` 为空 → `ROOM_URL_REQUIRED` 400；不再回退 `session_id` 当作 URL。
     - **演示采集器（Fake）**：`effective_url` 为空 → 兼容旧行为（用于本地演示/测试）；非空时仍按纯函数校验（若显式填了非法地址仍拒绝，避免误以为保存成功）。
  5. 校验通过且地址来源为 `explicit`：若与 `session.room_id` 不同，则在启动前通过仓储更新 `session.room_id = effective_url`；更新失败不应阻断采集？——本轮要求：保存失败则返回 500/提示，不静默忽略（与旧代码 `try/except: pass` 不同，因为现在保存是核心需求）；`session.platform`、`started_at` 补写沿用现有逻辑。
  6. `CollectionState.room_id`、`ImportBatch.file_name`（`collect_{effective_url}`）使用规范化后的有效地址；不把原始输入写入日志/文件名导致注入。
  7. `stop_collection`、状态查询、空档逻辑不变；`CollectionState` 增加 `mode`（`"playwright"` / `"fake"`）只读展示用（可由池模式取得）。

#### 2.3.3 采集启动接口（`POST /api/v1/collections/{session_id}/start`）

- 输入：
  - 旧调用：无 body / 空表单，行为按 §2.3.2。
  - 新调用：可选 `room_url`，支持 `application/x-www-form-urlencoded` 表单字段（HTMX 表单）以及查询参数 `?room_url=...`（便于 curl/脚本）；两者同时存在时表单字段优先（或统一取非空者，规格要求确定性：表单字段 > 查询参数）。
- 输出成功 201：`{"collector_id": "...", "batch_id": "...", "session_id": "..."}`（**字段不变**；如需调试信息只写入服务端日志且不含敏感信息）。
- 错误映射（保持统一错误结构 `code / message / stage / next_action`）：
  - 合规关闭：403 `COLLECTION_DISABLED`（不变）
  - 场次不存在：404 `SESSION_NOT_FOUND`（不变）
  - 并发超限：沿用现有错误状态（不改）
  - 平台不支持：400 `COLLECTOR_PLATFORM_UNSUPPORTED`，message 例：`当前场次平台不支持真实采集，请改用上传评论文件`
  - 地址缺失（真实模式）：400 `ROOM_URL_REQUIRED`，message 例：`请填写当前场次的直播间地址或房间号后再开始采集`
  - 地址非法：400 `COLLECTOR_ROOM_URL_INVALID`，message 例：`直播间地址仅支持 B站/抖音/快手官方直播域名（https）或纯数字房间号`
  - 消息中不回显完整原始输入（防止日志/页面注入），最多摘要输入长度或域名。
- 地址保存失败（DB 异常）：返回 500 统一错误或 409？规格：返回 500 `COLLECTION_START_FAILED`，不启动采集；已有批次/状态清理逻辑沿用。

### 2.4 采集器模式与平台展示（R-42-04）

- 模式来源：`request.app.state.collection_app` 暴露只读 `collector_mode()`（返回 `"playwright"` / `"fake"`，来自 `CollectorPool.provider`）或由路由从 `collection_app._pool.provider` 读取（实现时二选一，禁止在模板硬编码）。
- 真实采集卡标题与按钮文案：
  - `playwright` 模式：标题仍「真实采集」，按钮「开始采集」/「开始真实采集」；模式徽标「真实采集器（Playwright）」。
  - `fake` 模式：标题「真实采集（演示模式）」，按钮「开始演示采集」；模式徽标「演示采集器（Fake）」+ 警示文案。保留既有路由路径与批次流程，不伪装成真实平台采集。
- 场次平台展示使用 `session.platform_label`；当前 `collector_platform` 全局配置不再作为页面主展示（仅作为文档/排障提示可选保留在 `<details>` 或移除；建议页面只显示场次平台，避免错配）。
- `custom` 平台：`/data` 采集卡不显示开始按钮，显示上传引导；直接调用 API 仍被 400 拦截。
- `/data` 页面首次渲染和 `/sessions/{sid}/collector` 片段渲染必须使用同一套上下文构造（避免首屏有输入框、刷新片段丢失信息）。

### 2.5 开发库测试数据清理脚本（R-42-05）

> 本轮不新增任何页面删除按钮与 `/api/v1/**` 删除接口；清理是一次性本地运维动作，必须由产品负责人确认白名单后执行。页面不暴露此脚本。

#### 2.5.1 脚本位置与用法（建议）

新增 `scripts/cleanup_test_sessions.py`（标准库 + 项目内模块），支持：

```text
# 1) 只读候选清单（不改库）
python scripts/cleanup_test_sessions.py --list-candidates --output backup/cleanup-test-data/candidates.md

# 2) 生成白名单清单模板（由产品负责人勾选填写）
python scripts/cleanup_test_sessions.py --list-candidates --write-manifest backup/cleanup-test-data/manifest.template.json

# 3) 预演（默认模式，不删库；校验白名单并输出将删数量）
python scripts/cleanup_test_sessions.py --manifest backup/cleanup-test-data/manifest.json

# 4) 执行（必须显式 --execute；自动备份 + 级联删除 + 审计 + 复核报告）
python scripts/cleanup_test_sessions.py --manifest backup/cleanup-test-data/manifest.json --execute
```

- `--list-candidates`：只读遍历全部场次，输出 Markdown/表格：`session_id`、名称、平台、`room_id`、创建日期、评论数、批次数、运行数、主题分析成功数、疑似标签（仅提示不自动删）：
  - `房间像 URL`、`房间/名称含 test/qa/demo/bug/示例`、`无评论`、`有成功分析`；
  - 明确声明：疑似标签仅供人工判断，工具绝不自动把“疑似”加入白名单。
- `manifest.json` 结构（由产品负责人确认）：
  ```json
  {
    "confirmed_by": "产品负责人姓名/标识",
    "confirmed_at": "2026-12-20",
    "reason": "清理开发库测试/演示数据",
    "sessions": [
      {"session_id": "ses_xxx", "reason": "QA 演示测试场"}
    ]
  }
  ```
  - 仅接受显式列出的 `session_id`；不允许 `"all": true`、通配符、`--scope all` 等范围删除（`DataManagementService` 的 `scope="all"` 不暴露给本脚本）。
  - 任何 `session_id` 不存在 → 预演失败并列出，不执行任何删除。
  - 清单为空/缺字段/重复 id → 拒绝执行（非零退出）。
- 强制备份（`--execute` 前必须先完成）：
  - 通过 SQLite 在线备份 API 将当前 `data/liveinsight.db` 备份到 `backup/cleanup-test-data/<YYYYMMDD-HHMMSS>/liveinsight.db`，禁止写 C 盘或工作区外；
  - 计算并记录原库与备份库 SHA-256、备份时间、场次总数；若备份失败/校验不一致 → 中止，不删除。
- 执行删除：
  - 复用 `DataManagementService.preview_delete(scope="session", session_id=...)` 先汇总每个白名单场次的将删计数与报告文件；
  - 再逐场调用 `DataManagementService.execute_delete(scope="session", session_id=..., confirm=True)`（单事务级联、写审计表、删报告文件）；
  - 只删除白名单内场次；不执行 VACUUM，不清理备份目录与运行日志；不修改 `deletion_audits`；
  - 某场删除失败：记录错误，停止后续删除或继续？**规格默认：继续处理剩余白名单场次并在报告中标注失败项**（避免一个坏场阻断清理；任何失败使退出码非 0），最终由报告列出成功/失败清单。可实现前再确认。
- 复核报告（写入 `backup/cleanup-test-data/<timestamp>/cleanup_report.json` 与 `.md`）：
  - 删除前后场次总数、各表总行数对比、白名单删除结果（成功/失败/审计 delete_id）、非白名单场次逐表行数前后是否完全一致、孤儿检查（comments/runs/snapshots/compare_run_inputs 无指向已删场的残留）、备份文件路径与 SHA-256；
  - 不含评论文本、密钥、令牌等敏感内容。
- 退出码：0 全部成功；1 参数/校验错误；2 部分失败；3 备份失败。

#### 2.5.2 本轮是否执行清理

- **规格阶段：不执行任何删除。**
- **实现阶段结束后**（另行确认）：先由脚本产出当前开发库候选清单与预览，交产品负责人逐项确认白名单；收到明确确认后才运行 `--execute`，结果记录到 `docs/progress.md`，备份文件保留在 `backup/`。

---

## 3. 异常与边界场景

| 编号 | 场景 | 预期行为 | 状态/提示 |
|---|---|---|---|
| EX-42-01 | 合规开关关闭 | `/data` 采集卡不显示地址输入与开始按钮；只读展示模式与地址来源；POST start 仍 403 | 现有 `真实采集功能未启用` |
| EX-42-02 | 真实模式无地址（页面空、场次空、全局空） | 页面提示填写地址；API 400 `ROOM_URL_REQUIRED`；不启动、不写库 | `请填写当前场次的直播间地址或房间号后再开始采集` |
| EX-42-03 | 地址非法（javascript:/file:/http:///内网IP/非官方域名/超长/中文/空格） | 拒绝，不保存、不启动；页面就地错误 | `直播间地址仅支持 ... 官方直播域名（https）或纯数字房间号` |
| EX-42-04 | 合法数字房间号 | 按场次平台规范化为官方 URL 后保存并启动 | 成功，输入框回显规范化地址 |
| EX-42-05 | 场次平台 `custom` | 页面不显示开始按钮并显示上传引导；API 400 `COLLECTOR_PLATFORM_UNSUPPORTED` | `当前场次平台不支持真实采集，请改用上传评论文件` |
| EX-42-06 | 旧客户端 POST start 不带 `room_url`，场次已有 `room_id` | 使用场次地址（真实模式校验后启动；Fake 同旧行为） | 201（字段不变） |
| EX-42-07 | 全局默认地址不合法 | 真实模式使用全局兜底时返回 `COLLECTOR_ROOM_URL_INVALID`，不导航到非法地址；页面提示检查 `.env` | 中文错误 |
| EX-42-08 | 保存地址时网络失败/令牌失效 | 保存按钮就地显示“保存失败：网络异常/令牌失效...”；不改变当前展示地址 | 前端错误文案 |
| EX-42-09 | 新建场次后用户没去 /data | 场次保持空，列表显示 0 评论 0 批次；不会自动生成任何记录 | 无异常 |
| EX-42-10 | `created=1` 与不存在 `session_id` 同用 | 按现有规则 404 场次不存在 HTML，不回显回执 | 404 |
| EX-42-11 | 清理清单不存在/空/含未知 id/含重复 id | 脚本拒绝执行并退出 1，不备份不删库 | 明确 stderr 说明 |
| EX-42-12 | 清理执行时备份失败或校验失败 | 中止，不删除任何场次，退出 3 | 备份失败原因 |
| EX-42-13 | 清理白名单包含有分析/对比/分享的场次 | 复用 `DataManagementService` 级联删除并清理孤儿 compare 链；审计留痕；报告中列明删除计数 | 成功；不可恢复，只能从备份还原 |
| EX-42-14 | 清理脚本中途某场失败 | 按 §2.5.1 处理并记录；未成功场次保持原样；退出码非 0 | 报告列明成功/失败 |
| EX-42-15 | 采集器为 Fake 演示模式 | 页面明确标注“演示采集器（Fake）/演示模式”，按钮文案不与真实混淆；不冒充真实平台采集 | 页面徽标+警示 |
| EX-42-16 | 采集启动前地址保存 DB 失败 | 返回 500，不启动采集，不产生半个批次/状态 | 统一错误结构 |

---

## 4. 兼容性与历史数据要求

1. **历史场次**：已有 29 个场次（含测试数据）的 `room_id`、`platform` 原样保留；不迁移、不改写；保存新地址只影响被编辑的场次。
2. **历史采集批次与评论**：`import_batches`、`comments`、`recording_gaps` 等来源与字段不变；本轮不追溯修改 Fake 采集产生的 `live_comment` 历史记录（作为已知口径在文档说明）。
3. **分析/问答/对比**：快照、结论、引用、对比输入与结果不变；仅场次 `room_id` 被用户编辑后，后续 `/compare` 房间分组与筛选按新值生效（历史对比运行记录保留其 `room_id`）。
4. **旧链接**：`/sessions/{sid}` 302 `/?session_id=`、`/?uploaded=` 302 `/data`、`/?run_id=` 302 `/analysis` 全部保持；`created=1` 为附加可选参数，不影响旧跳转。
5. **旧调用方**：
   - `POST /api/v1/collections/{sid}/start` 不传 `room_url` 仍可用；
   - Fake（演示）模式为兼容旧测试/演示，允许无地址启动；真实（Playwright）模式下地址缺失返回明确 400（这是有意的行为修正，对应旧测试需按规格更新预期并在 `docs/progress.md` 记录，不得删除有效断言）。
   - `PATCH /api/v1/sessions/{sid}` 请求/响应模型不变；
   - `/api/v1/**` 其他契约与错误结构不变。
6. **数据库 schema**：零变更（不新增列/表/索引/迁移）；清理脚本不执行 VACUUM，不删除 `deletion_audits`。
7. **环境变量**：`LIVEINSIGHT_ALLOW_REAL_COLLECTION` 继续作为总开关；`LIVEINSIGHT_COLLECTOR_ROOM_URL` 保留为全局兜底（文档说明其不再是唯一地址来源）；`LIVEINSIGHT_COLLECTOR_PROVIDER` 语义保持（`auto` 旧规则不变，见 §5 Q4）。
8. **文档兼容**：`specs/dev-41-*.md` 中“新建场次说明/真实采集地址填写/测试数据清理为下一轮”的表述由本轮补修订说明指向本规格；其余 DEV-41 结论继续有效。

---

## 5. 尚待产品负责人确认的关键问题

| 编号 | 问题 | 备选 | 建议 / 当前默认 |
|---|---|---|---|
| Q1 | 新建场次引导采用什么形式 | A) 就地说明卡 + 字段提示 + 空数据引导（推荐）<br>B) 首次访问弹窗/多步向导 | 建议 A：零 JS 依赖、可测试、不改流程 |
| Q2 | 新建成功后停在哪 | A) 停在 `/?session_id=<新>&created=1` 并显示“新场次已创建”回执与「去数据与评论」按钮（推荐）<br>B) 自动跳到 `/data?session_id=<新>` | 建议 A：保留 DEV-41 “停留场次管理并选中新场次”的已确认行为，同时给出下一步 |
| Q3 | 直播间地址保存位置与规范化 | A) 规范化后保存到 `sessions.room_id`（复用现有字段，零 schema）（推荐）<br>B) 只在本次采集使用不保存<br>C) 新增专用列（需 schema 迁移） | 建议 A；需注意 `room_id` 同时是对比分组键，页面已有提示 |
| Q4 | 采集器模式 `provider=auto` 的语义 | A) 保持现有池规则（`auto` 只有在“合规开启 + 全局地址非空，或显式 provider=playwright”时用真实 Playwright；否则 Fake 演示），页面明确显示模式与警示（推荐，风险最低、不改池与旧单测语义）<br>B) 改为“合规开启即 Playwright，地址来自场次输入”（需改池解析与旧测试，部署行为变化） | 建议 A；如你希望不开全局地址也能直接按场次地址真实采集，则选 B 并接受池行为变更 |
| Q5 | 地址校验白名单 | A) 仅 https + 官方直播域名：`live.bilibili.com` / `live.douyin.com` / `live.kuaishou.com` + 纯数字房间号；拒绝 http/内网/其他域名（推荐）<br>B) 允许任意 http(s) 域名（有 SSRF 风险） | 建议 A；如有其它官方域名（如快手 `v.kuaishou.com`）请在评审时补充 |
| Q6 | 平台不支持真实采集时 | A) `custom`/其他平台禁用开始按钮并引导上传文件，API 返回 400（推荐）<br>B) 允许映射到全局 `collector_platform` 继续采集 | 建议 A：避免平台错配 |
| Q7 | 「保存地址」提交方式 | A) 复用 `PATCH /api/v1/sessions/{sid}` 保存；「开始采集」由 start 接口接收可选 `room_url`（表单/查询参数，响应不变）（推荐）<br>B) 不改 start 接口：前端先 PATCH 保存，再 POST start（两次请求） | 两者都兼容旧接口；建议 A 一步完成且可被命令行/测试直接使用 |
| Q8 | 清理脚本执行策略 | A) 脚本默认 dry-run + 显式 manifest 白名单 + 强制备份 + 复用 `DataManagementService` 单场删除与审计；实现后先产出候选清单，等你确认再执行（推荐）<br>B) 现在直接清理你口头指定的场次 | 建议 A；本轮规格阶段不删任何数据 |
| Q9 | 清理脚本遇到某场失败 | A) 继续处理剩余白名单项并在报告标注失败，退出码非 0（推荐）<br>B) 遇错立即中止，保留剩余场次未删 | 建议 A 但保留人工查看报告后重试 |
| Q10 | 是否需要在采集卡保留显示全局 `collector_platform` | A) 不显示全局平台，只显示当前场次平台（推荐）<br>B) 同时显示作为排障信息 | 建议 A：避免“场次是 B站、页面写抖音”的错配困惑 |

**大白话说明**：这一轮的 P2 就是三件你上次问的小事。第一件是“新建场次到底是啥”——我在页面上用大白话写清楚：场次就是个空盒子，建了不会自动有评论，建完得去「数据与评论」上传文件或开采集，建完还会给你一个“去数据与评论”的按钮。第二件是“真实采集的直播间地址哪儿来的、能不能填”——现在确实只从启动配置（`.env` 里的全局变量）来，页面上没地方填；我准备把它改成每场次都能在采集卡片里填地址，填完存在这个场次上，下次还看得到，纯数字房间号会自动补成官网地址，乱填的地址会被拦住，并且页面会明确告诉你现在用的是真采集器还是演示用的假采集器。第三件是“清掉开发库里那些测试场次”——我不做页面删除按钮，而是做一个先列清单、必须先备份、只删你点名白名单里场次的小脚本，默认只预演不真删，等你勾选确认才执行。上面 Q1–Q10 是具体做法的小选择，我每条都给了推荐，你确认或改动后，我再按 SPEC DD+TDD 写测试和代码。本轮规格阶段不会改任何业务代码，也不会删任何数据。

---

## 6. AI 效果、性能与成本评估要求

### 6.1 AI 效果

| 项 | 结论 |
|---|---|
| 是否涉及模型/提示词/评估口径 | **否**。本轮只改场次引导、采集地址校验/传递、展示文案与一次性清理脚本；不改 `prompts/**`、`registry.yaml`、模型网关、Judge/黄金集 |
| 旧版本基线 | 不适用（无 AI 行为变化）；DEV-39/DEV-40/DEV-41 的质量基线记录保持有效，不重新测量 |
| 目标与验证 | 无 AI 质量目标；所有规则由确定性单测/集成测试 + Fake 模式真机走查验证；**零付费模型调用** |

### 6.2 性能与成本

| 项 | 要求 |
|---|---|
| 旧版本基线 | 采用 DEV-41 最终真实库测量记录：`/` 36.4 ms / 31 条 SQL、`/analysis` 33.7 ms / 33 条、`/compare?room_id=room_real_live` 11.6 ms / 3 条、`/data?session_id=…` 9.7 ms / 6 条（见 `backup/dev-41-perf/final.txt`）。本轮改动前如代码/数据有变化，先按同一方法（`backup/dev-41-perf/measure_perf.py` 或等价脚本，5 次取中位数 + SQLAlchemy `before_cursor_execute` 计数）测本轮基线并保存到 `backup/dev-42-perf/baseline.txt`；不得编造数值 |
| 页面性能目标 | 新增展示/表单不得增加数据库查询次数：`/data` 的场次平台、保存地址、采集器模式均来自已加载对象与内存状态；`/` 仅增加静态文案与可选 `created` 判断。`/` 与 `/data` 中位数相对本轮基线增幅 ≤30%（且无新增 SQL）；若基线本身较低导致相对波动，需如实记录实测与绝对耗时，未达标不得宣称通过 |
| 采集启动性能 | 启动仍为原有线程/进程模型；新增 URL 校验为纯字符串/标准库解析（O(1)），不新增外部网络请求（不做 URL 探测/不访问平台验证直播间是否在线） |
| 清理脚本 | 仅本地运行；删除复用现有单事务级联逻辑；备份为本地 SQLite 复制；不涉及外部服务与模型费用；无并发线上请求 |
| 成本 | 本轮零模型 tokens、零外部服务费用；唯一成本为本地开发、测试与备份磁盘占用（备份文件保留在 `backup/`，由产品负责人后续决定清理） |

### 6.3 测量与验收记录要求

- 实现阶段先补本轮性能基线（如复用 DEV-41 最终文件需注明测量时间与脚本），完成后复测并写入 `docs/progress.md`；
- 记录真实命令、真实结果；未运行项明确标注「未运行」；不删除或弱化既有测试。

---

## 7. TDD 测试设计与验收标准（Given-When-Then）

### 7.1 测试文件规划

| 文件 | 类型 | 覆盖 |
|---|---|---|
| `tests/unit/test_collection_target.py`（新建） | 单元（纯函数） | 平台支持判断、数字房间号规范化、URL 白名单/协议/端口/长度/内网/非法字符、来源优先级与不回退、错误码与中文提示 |
| `tests/integration/test_web_p2_session_guidance.py`（新建） | 集成（页面） | 新建场次说明文案、`created=1` 回执与链接、空数据引导、无数据时创建无副作用、移动端/模板无 `\|safe` |
| `tests/integration/test_web_p2_collection_room.py`（新建） | 集成（页面 + API） | 采集卡平台/模式/地址展示、保存地址 PATCH、开始采集表单携带 `room_url`、规范化落库、非法/缺失/平台不支持错误、模式文案、Fake/Playwright 分支（Fake 不实际启动浏览器；Playwright 仅校验到启动前错误路径或注入假 collector） |
| `tests/unit/test_cleanup_test_sessions_script.py`（新建） | 单元 + 临时 SQLite 集成 | 候选清单只读、manifest 校验（空/未知/重复/通配拒绝）、备份 SHA-256、仅删白名单、级联子表与 compare 孤儿、审计记录、报告与退出码、非白名单前后表计数一致 |
| `tests/integration/test_collection_api.py`、`test_collection_pool.py` 等受影响既有测试 | 更新 | 按本规格确认后的行为修正预期（不删弱断言）；无地址 Fake 兼容/真实模式报错、平台不支持报错 |
| `tests/integration/test_web_session_data_split.py` / `test_web_data_and_workbench.py` 等 | 更新/补充 | 原有页面拆分/数据页断言保持；新增文案与字段不破坏既有断言 |

> 先写新测试并确认红灯（失败），再实现并验证绿灯；在 `docs/progress.md` 记录红灯与绿灯真实输出。测试全部使用 FakeModelGateway（`LIVEINSIGHT_FORCE_FAKE=1`），不启动真实 Playwright 浏览器、不访问平台、不调用真实模型。

### 7.2 验收标准（Given-When-Then 清单）

#### A. 场次概念与流程引导（R-42-01）

- **A-42-01**：Given 打开 `/`，When 查看新建场次区域，Then 页面包含「场次是什么？」说明、空场次不自动采集/生成数据的说明、建完去「数据与评论」的说明（服务端 HTML 直接包含，非仅 JS 注入）。
- **A-42-02**：Given `/` 新建表单，When 查看房间字段，Then 标签为「房间 ID / 直播间地址（选填）」，提示同时说明“多场对比分组”和“真实采集默认地址”两个用途。
- **A-42-03**：Given 通过页面/API 创建场次 `S`，When 跳转，Then 落在 `/?session_id=S&created=1`，显示「新场次已创建」回执与 `href="/data?session_id=S"` 的「去数据与评论」链接；数据库中新场次 comments=0、import_batches=0、runs=0。
- **A-42-04**：Given 直接访问 `/?session_id=S`（无 `created`）或 `created=0`，Then 不显示新建回执横幅。
- **A-42-05**：Given 某场次无评论且无批次，When 打开 `/data?session_id=S`，Then 显示「当前场次还没有数据…上传评论文件或真实采集」引导；Given 该场次已有 1 条评论/批次，Then 不显示该引导。
- **A-42-06**：Given 空库 `GET /` 与 `GET /data`，Then 原有空态与链接保持可用，不因新增文案报错；页面无 `\|safe` 注入面。

#### B. 采集地址展示、保存与启动（R-42-02 / R-42-03 / R-42-04）

- **A-42-07**：Given 合规关闭，When 打开 `/data?session_id=S` 与请求 `/sessions/S/collector`，Then 不渲染地址输入、保存、开始按钮，仍显示未启用提示，并只读显示当前场次平台/模式/已保存地址（如有）。
- **A-42-08**：Given 合规开启且场次 `S` 已保存 `room_id=https://live.bilibili.com/22637261`，When 打开 `/data?session_id=S`，Then 采集卡显示当前场次平台（B站）、采集器模式徽标（真实或演示）、目标地址「来源：当前场次」及地址输入框预填该地址。
- **A-42-09**：Given 场次未保存地址、全局配置 `LIVEINSIGHT_COLLECTOR_ROOM_URL=https://live.bilibili.com/22637261`，Then 采集卡显示全局地址与「来源：全局配置」，输入框为空并提示留空使用全局默认。
- **A-42-10**：Given 合规开启、真实/演示模式均可，When 在页面输入合法 B站地址并点击「保存地址」，Then 发出 `PATCH /api/v1/sessions/S`（token 头），成功刷新后输入框/列表/接口回显新 `room_id`，且仍选中当前场次 `S`。
- **A-42-11**：Given 页面输入纯数字 `22637261` 且场次平台 `bilibili`，When 保存或开始采集，Then 规范化保存为 `https://live.bilibili.com/22637261`；抖音/快手平台分别规范化为 `https://live.douyin.com/{id}`、`https://live.kuaishou.com/u/{id}`。
- **A-42-12**：Given 场次 `S` 无已保存地址，When 通过页面开始采集并提交表单 `room_url=https://live.bilibili.com/123`，Then `POST /api/v1/collections/S/start` 使用该地址启动，成功后 `sessions.room_id` 等于该规范化地址，`_collector_for_session` 状态包含目标地址，批次 `file_name` 为 `collect_https://live.bilibili.com/123`。
- **A-42-13**：Given 场次已保存地址 A，When 页面输入地址 B 并开始采集，Then 使用 B 启动并覆盖保存为 B（页面输入 > 场次已保存）。
- **A-42-14**：Given 场次无地址且页面输入为空、全局地址为 G，When 以真实/演示模式启动，Then 有效地址为 G（规范化后），不把 `session_id` 当作地址。
- **A-42-15**：Given 真实采集器（Playwright）模式、场次/输入/全局均无地址，When `POST /start`，Then 返回 400 `ROOM_URL_REQUIRED`，不创建批次/采集实例/不更新 `started_at`。
- **A-42-16**：Given 演示（Fake）模式且无地址（旧兼容场景），When `POST /start` 不传 `room_url`，Then 保持旧行为可启动（仅演示）；页面文案明确标识演示模式。
- **A-42-17**：Given 输入 `javascript:alert(1)`、`file:///etc/passwd`、`http://live.bilibili.com/1`、`https://evil.example.com/1`、`https://127.0.0.1/1`、`https://live.bilibili.com:8443/1`、超 500 字符、`   `，When 保存或启动，Then 返回/显示 `COLLECTOR_ROOM_URL_INVALID` 中文提示，不启动采集，不修改场次 `room_id`。
- **A-42-18**：Given 场次平台 `custom`，When 打开 `/data`，Then 不显示开始采集按钮、显示上传引导；When 调用 `POST /start`（含/不含 `room_url` 或显式地址），Then 返回 400 `COLLECTOR_PLATFORM_UNSUPPORTED`（真实/显式地址场景），不启动。
- **A-42-19**：Given 合规关闭，When `POST /start` 带 `room_url`，Then 仍为 403 `COLLECTION_DISABLED`；Given 无令牌，Then 仍 403；Given 未知场次，Then 仍 404 `SESSION_NOT_FOUND`。
- **A-42-20**：Given 一次成功启动，When 查看响应 JSON，Then 仍包含 `collector_id`、`batch_id`、`session_id` 三个键且值正确（不要求新增响应字段；旧客户端可继续解析）。
- **A-42-21**：Given `POST /start?room_url=数字` 与表单字段同时存在，Then 采用确定性优先级（表单 > 查询）；Given 旧客户端不带 body/参数且场次有合法 `room_id`，Then 正常启动。
- **A-42-22**：Given 采集器池为 FAKE，Then `/data` 与 `/sessions/S/collector` 均显示「演示采集器（Fake）」及不访问真实直播间的提示，按钮不使用“真实采集”字样；Given PLAYWRIGHT，Then 显示「真实采集器（Playwright）」。
- **A-42-23**：Given 全局配置 `LIVEINSIGHT_COLLECTOR_ROOM_URL=https://other.example.com/x`，When 真实模式以其为兜底，Then 不导航、返回/提示非法地址；页面输入非法值时优先报错且不回退到全局。
- **A-42-24**：Given 保存地址后，When 访问 `/` 场次列表与 `/compare` 房间下拉，Then 新 `room_id` 生效（同一新房间有 ≥2 场已分析时出现在对比页）；原分析/问答/对比结果数据不变。

#### C. 开发库测试数据清理脚本（R-42-05）

- **A-42-25**：Given 任意测试库，When 运行 `--list-candidates`，Then 输出包含全部场次的 sid/名称/平台/room_id/评论数/批次/运行数/疑似标签；命令前后 DB 文件内容哈希一致（只读）。
- **A-42-26**：Given manifest 为空、缺 `sessions`、含未知 sid、含重复 sid、含 `"all": true` 或通配，When 运行（含 `--execute`），Then 拒绝执行、退出码 1、不生成备份/不删除任何数据。
- **A-42-27**：Given manifest 含 2 个合法场次，When 不带 `--execute` 运行，Then 输出每个场次的 preview 计数与报告文件列表，DB 内容哈希不变，退出码 0。
- **A-42-28**：Given manifest 含 2 个合法场次，When `--execute` 运行，Then 在 `backup/cleanup-test-data/<timestamp>/liveinsight.db` 生成备份且 SHA-256 记录在报告；仅这 2 个场次及其 comments/batches/rejections/runs/chunks/snapshots/conclusions/citations/reports/compare 关联被删除；非白名单场次各表行数前后完全一致。
- **A-42-29**：Given 清理执行成功，Then `deletion_audits` 中对每个删除场次存在 `scope=session`、`status=completed` 的审计记录；报告中包含前后场次总数、各表计数、成功/失败与孤儿检查结果，且不含评论文本/令牌。
- **A-42-30**：Given 备份阶段失败（模拟备份路径不可写），When `--execute`，Then 中止且不删除任何场次，退出码 3。
- **A-42-31**：Given 某白名单场次执行删除失败（模拟 repo/服务异常），Then 其余场次按规格处理、报告标注失败、退出码非 0、未成功场次数据保持完整。
- **A-42-32**：Given 清理脚本与页面/API 隔离，Then 不存在新增删除页面按钮或 `/api/v1/**` 删除端点；`/api/v1/data/delete?scope=all` 行为不被脚本调用。

#### D. 回归、性能与工程纪律（R-42-06）

- **A-42-33**：Given 实现对完成，When 运行新增单测/集成测试，Then 先红后绿均有真实输出记录；全量测试通过且总数不低于上一轮 1643（新增测试计入后应更高），不删除/跳过有效测试。
- **A-42-34**：Given Fake 隔离环境真机走查，Then 覆盖：建场说明与回执可见、/data 空数据引导可见、采集卡输入地址并保存成功、非法地址提示可见、演示模式徽标可见（不启动真实浏览器采集）；截图保存到 `backup/`。
- **A-42-35**：Given 性能基线已记录，Then 改动后复测 `/`、`/data`（含采集合规开启与关闭两种状态若可行）SQL 次数不增加、耗时变化如实记录；未达标明确标注。
- **A-42-36**：Given 全仓库检查，Then 零模型调用、`prompts/**` 与 `registry.yaml` 未改动、数据库 schema/迁移未改动、分析/问答/对比/导入领域算法未改动、无密钥/真实隐私数据写入源码或报告。

### 7.3 验收清单汇总（实施后逐项勾选）

| # | 验收项 | 结果 |
|---|---|---|
| 1 | `/` 新建场次说明、字段提示、`created=1` 回执与链接（A-42-01～04） | 已完成（`test_web_p2_session_guidance.py` 全绿） |
| 2 | `/data` 零数据引导与空库兼容（A-42-05～06） | 已完成（`test_web_p2_session_guidance.py` / `test_web_p2_collection_room.py` 全绿） |
| 3 | 采集卡平台/模式/地址展示、保存地址、规范化落库（A-42-07～14） | 已完成（`test_web_p2_collection_room.py` 全绿） |
| 4 | 真实/Fake 模式、缺失/非法/平台不支持错误与旧调用兼容（A-42-15～23） | 已完成（`test_web_p2_collection_room.py` / `test_collection_target.py` 全绿） |
| 5 | 地址修改后对比分组等现有功能口径（A-42-24） | 已完成（PATCH 持久化与 `/compare` 房间分组用例） |
| 6 | 清理脚本候选/dry-run/白名单/备份/删除/审计/报告/失败路径（A-42-25～32） | 已完成（`test_cleanup_test_sessions_script.py` 15 passed；真实库仅生成只读候选清单） |
| 7 | 全量回归、Fake 走查、性能与零模型/零 schema/零提示词检查（A-42-33～36） | 已完成：开发阶段全量 **1784 passed / 2 warnings in 745.48s**；独立 QA 发现并修复 `PATCH platform` 越范围落库（白名单移除 `platform`，补 1 条回归用例）后，最终全量 **1785 passed / 2 warnings in 440.97s**（0 失败）；Fake 走查 **10/10 PASS**；SQL 次数无退化；清理后性能复测全部低于基线；T5 脚本先于测试编写的偏差已如实记录（详见 `docs/progress.md` DEV-42 独立 QA 小节） |
| 8 | 文档同步与产品负责人确认的清理清单执行记录（实现阶段完成后） | 已完成（2026-12-20）：产品负责人对话确认推荐 24 场，`manifest.json` + dry-run + `--execute` 退出 0；备份与报告见 `backup/cleanup-test-data/20261220-041635/`；24/24 completed、非白名单 5 场不变、新增孤儿 0；清理后保留 5 场，最终性能复测全部页面低于原始基线（详见 `docs/progress.md` DEV-42） |

---

## 8. 影响范围、依赖、风险与回滚

### 8.1 预计改动文件清单（实现阶段）

| 文件 | 改动类型 | 说明 |
|---|---|---|
| `src/liveinsight/domain/collection_target.py` | 新建（建议） | 地址平台支持/规范化/白名单/来源优先级纯函数与错误类型 |
| `src/liveinsight/application/collection.py` | 修改 | `start_collection` 接收可选 `room_url`、校验与优先级、保存场次地址失败不静默、`CollectionState` 记录模式/地址；兼容旧参数 |
| `src/liveinsight/adapters/collector/pool.py` | 只读/小改（按 Q4 确认） | 暴露只读模式标识（已有 `provider` 属性）；若 Q4 选 B 才改解析规则 |
| `src/liveinsight/api/routes_collection.py` | 修改 | start 读取可选 `room_url`（表单/查询）、映射 `CollectionTargetError` 为 400 统一错误；其余端点不变 |
| `src/liveinsight/api/routes_pages.py` | 修改 | `/` 支持 `created=1`；`/data` 上下文增加模式/地址来源/零数据标记；`/sessions/{sid}/collector` 上下文使用真实 session 与模式/地址；`_collector_for_session` 增加 room_url/mode |
| `src/liveinsight/web/templates/sessions/manage.html` | 修改 | 新建场次说明卡、字段文案/提示、`created=1` 成功回执与下一步链接 |
| `src/liveinsight/web/templates/sessions/data_home.html` | 修改 | 零数据引导、真实采集卡平台/模式/地址信息、地址输入与保存脚本、开始采集表单带 `room_url`、平台不支持提示 |
| `src/liveinsight/web/templates/sessions/_collector_panel.html` | 修改 | 采集中显示目标地址/模式；初始与活动状态统一从新上下文渲染；不再依赖全局 `collector_room_url` 才显示表单（改为合规开启且平台支持即可，输入为空时由服务端给必需提示） |
| `scripts/cleanup_test_sessions.py` | 新建 | 运维清理脚本（候选清单/dry-run/白名单/强制备份/调用 `DataManagementService`/报告/退出码） |
| `tests/**` | 新建/修改 | §7.1；新增 4 个测试文件，更新受影响采集/页面测试 |
| `docs/04-UX-design.md`、`docs/指引手册.md`、`docs/progress.md`、`docs/decision-log.md`、`specs/dev-41-*.md` | 更新/补记 | 与实际行为一致；记录本轮基线、走查、清理执行结果（如已获确认执行） |
| `backup/ui-dev42-20261220/`、`backup/dev-42-perf/`、`backup/cleanup-test-data/` | 备份与验收 | 改动前模板/路由备份、性能基线/复测、清理 manifest/备份/报告 |

**明确不改**：`prompts/**`、`registry.yaml`、`migrations/**`、`models.py` schema、`/api/v1/**` 其他契约、分析/问答/对比/导入领域算法、`TaskService` 输出、分享页与报告导出模板、`DataManagementService` 既有 `scope=all` 行为。

### 8.2 依赖事项

| 依赖 | 状态 | 说明 |
|---|---|---|
| `sessions.room_id` 字段与 `PATCH /api/v1/sessions/{sid}` | 已就绪 | 保存地址直接复用；`SessionUpdate.room_id` 已有 |
| `CollectionAppService.start_collection(session_id, room_id=None)` 与 `CollectionState.room_id` | 已就绪 | 已有按次传地址通道；本轮增加校验/优先级/模式/持久化失败处理 |
| `CollectorPool.provider` / `PlaywrightCollector._resolve_room_url` | 已就绪 | `provider` 只读暴露模式；Playwright 已支持数字/URL；不改协议 |
| `DataManagementService.preview_delete` / `execute_delete(scope="session")` / `deletion_audits` | 已就绪 | 清理脚本直接复用；无需改删除核心 |
| 现有 `/`、`/data`、collector 片段上下文与模板 | 已就绪 | 在 DEV-41 拆分结果上增量修改 |
| 产品负责人确认 §5 Q1–Q10 | 待确认 | 影响文案细节、Q4 池行为、地址校验域名/保存方式、清理清单执行策略 |

### 8.3 风险与对策

| 风险 | 概率 | 影响 | 对策 |
|---|---|---|---|
| 保存地址改写 `sessions.room_id` 影响多场对比房间分组 | 中 | 中 | 页面保存前固定提示用途；测试覆盖保存后 `/compare` 房间变化与既有分析结果不变；文档说明；允许回滚通过再次修改地址 |
| 用户误以为页面输入地址就会被真实采集，但池仍是 Fake | 中 | 高 | 页面明确展示「演示采集器（Fake）/真实采集器（Playwright）」与警示；Fake 按钮文案改「开始演示采集」；不改数据来源口径但杜绝误导；Q4 由产品负责人决定是否升级 auto |
| URL 校验过严挡住真实直播间地址 | 中 | 中 | 白名单与规范化集中纯函数、单测完整；在 Q5 确认官方域名清单，必要时只改白名单表 |
| URL 校验过松导致 SSRF/跳到内网 | 低 | 高 | 仅 https + 官方域名精确匹配 + 禁止 userinfo/非常规端口/内网字面量；不发送预探测请求 |
| 采集启动接口新增 `room_url` 破坏旧调用 | 低 | 中 | 参数可选、响应三字段不变；旧测试回归；表单字段与查询参数优先级固定并测试 |
| 清理脚本误删非白名单数据 | 低 | 高 | 仅显式白名单、禁止 all/通配、先 dry-run、强制备份+哈希校验、复用事务级联与审计、前后计数复核；规格阶段不执行，执行前必须产品负责人确认清单 |
| 清理大场次耗时或报告文件删除失败 | 低 | 低 | 复用 `DataManagementService` 的 partial 状态与报告列表；脚本报告如实记录失败项 |
| 既有测试依赖无地址 Fake 启动 | 中 | 低 | 规格明确 Fake 无地址兼容（A-42-16），仅真实模式改为 400；更新测试只改真实模式预期，保留兼容用例 |

### 8.4 回滚方案

- 代码/模板改动前将 `routes_pages.py`、`routes_collection.py`、`application/collection.py`、`sessions/manage.html`、`sessions/data_home.html`、`sessions/_collector_panel.html` 备份到 `backup/ui-dev42-20261220/`；回滚覆盖这些文件即可恢复页面与采集行为；数据库场次/评论/批次/运行/对比/分享数据不受影响（用户已保存的新 `room_id` 会保留）。
- 清理脚本不修改 schema；删除不可逆，回滚需在停止应用后用 `backup/cleanup-test-data/<timestamp>/liveinsight.db` 还原数据库文件，并同步保留 `deletion_audits` 审计记录供核对；备份文件不自动删除。
- 新增纯函数模块、脚本与测试均为独立文件，回滚时可直接移除（脚本移除前保留备份与报告）。

---

## 附录 A：术语大白话解释

| 术语 | 大白话 |
|---|---|
| 场次（Session） | 一场直播对应的数据盒子，评论、批次、分析、对比都归它 |
| 房间 ID / `room_id` | 这个盒子的“房间标签”：同一房间的多场才能放一起对比，也可作为真实采集的默认直播间地址 |
| 直播间地址 | 采集器要打开的网页地址，如 B站 `https://live.bilibili.com/22637261`；也可以只填数字房间号，系统自动补成地址 |
| 规范化 | 把“22637261”和“https://live.bilibili.com/22637261”统一成同一种标准写法再保存和采集 |
| 白名单 | 只允许清单里明确列出来的东西通过；这里指只允许产品负责人点名的官方直播域名，以及只删除他点名的场次 |
| 采集器模式（Playwright / Fake） | Playwright = 真的打开浏览器去直播间采集；Fake = 本地假采集器，只造演示数据，不会访问真实平台 |
| `provider=auto` | 采集器默认自动选择规则：根据合规开关、全局地址等配置决定用真的还是假的采集器 |
| dry-run（预演） | 只把“将会发生什么”打印出来，不真正改数据 |
| manifest（清单文件） | 一份明确的 JSON 名单，写清楚要删哪些场次及原因，必须由产品负责人确认 |
| 级联删除 | 删场次时连同它名下的评论、批次、分析结果、分享等一起删干净，按叶子到根、一个事务要么全成要么全不成 |
| 审计记录（deletion_audits） | 删除操作的留痕本：谁、什么时候、删了多少条、结果如何 |
| 事务回滚 | 一组数据库操作要么全部生效，要么全部撤回，避免删一半 |
| SSRF | 让服务器去访问任意网址（包括内网）的安全风险；所以地址只允许官方直播域名且必须 https |
| 快照（snapshot） | 分析那一刻冻结的评论副本；本轮不改它 |
| SPEC DD / TDD | SPEC DD = 先写可评审规格，确认后再写测试和代码；TDD = 先写会失败的测试，再写代码让它通过 |
| GWT | 验收写法：给定什么前提、做了什么操作、应该看到什么结果 |
| 零模型调用 | 本轮不调用任何大模型，不产生模型费用 |
