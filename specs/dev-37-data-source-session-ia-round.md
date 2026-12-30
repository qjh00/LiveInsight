# SpecDD：DEV-37 数据源与场次信息架构（IA）重构轮

> **规格驱动开发（Specification-Driven Development，规格驱动开发）文档：先形成可评审规格，确认后再写测试与业务代码。**
> 适用任务：DEV-37「数据源与场次信息架构重构」。
> 对应需求：用户 2026-12-19 反馈（页面逻辑不对：先捋清数据来源；分析工作台场次可选、可重命名；问答历史折叠；多场对比顶栏缺入口）。
> **状态：待产品负责人评审。** 增量规格，未涉及的既有需求（`docs/03-PRD.md`、`docs/04-UX-design.md` 及其余既有规格）保持有效，不重写产品 PRD。
> **本轮流程：完整迭代流程**（涉及 5 个以上页面模板、路由迁移、交互新增、模块搬迁、安全边界与多项既有测试调整，属于结构性重构，不走场景快捷流程）。
> **本轮零模型调用、零提示词切换、零数据库 schema（数据库表结构）变更、零既有 API 契约破坏。**

> **修订说明（2026-12-20，DEV-41）**：本规格中“`/` 单页承载场次与数据全部模块、分析页可重命名”等设计已被 `specs/dev-41-session-data-ux-and-evidence-round.md` 增量修订——`/` 改为「场次管理」、数据模块迁至 `/data`「数据与评论」、统一筛选与证据原文展示、重命名仅保留在场次管理。未涉及的其他约定（顶栏三项、`/sessions/{sid}` 302、`/analysis` 与 `/compare` 路径、旧 run 书签 302、HTMX innerHTML 方案等）继续有效。

---

## 0. 本轮问题、用户场景与目标

### 0.1 已发现问题（证据充分度均为「代码直接可见 + 用户截图反馈」）

| # | 问题 | 证据（文件/位置） | 影响 | 优先级 |
|---|---|---|---|---|
| IA-37-01 | **首页即分析工作台，且场次写死**：`analysis_index` 的 `session_id` 默认值 `SessDemo`，无场次选择器 | `src/liveinsight/api/routes_analyses.py` L206；`analysis/index.html` L112-124 | 用户无法选择自己上传/采集的场次；默认场次不存在时页面秒变空壳 | P0 |
| IA-37-02 | **没有上传评论文件的界面入口**：导入只有 REST API 与独立的录屏导入页，用户不知道从哪里上传 CSV/XLSX/JSON | `routes_imports.py` 只有 `/api/v1/...`；`sessions/detail.html` 无上传表单 | 核心数据来源（上传文件）无法通过界面完成 | P0 |
| IA-37-03 | **场次详情页 8 个模块混杂**：数据来源（上传/采集/批次）与 AI 结果（热词、情绪洞察）、协作项（分享、行动项）堆在一页 | `routes_pages.py` L109-215；`sessions/detail.html` L172-354 | 页面逻辑混乱，用户不知道「先管数据、再做分析」的顺序 | P0 |
| IA-37-04 | **场次无法在界面上重命名**：后端 `PATCH /api/v1/sessions/{id}` 已支持 `name/alias`，前端零入口 | `routes_sessions.py` SessionUpdate；全模板无重命名表单 | 用户必须记 `ses_xxx` 复杂编号 | P1 |
| IA-37-05 | **问答历史全部展开**：`_qa_panel.html` 循环渲染所有轮次，每轮含问题、回答、全部引用，历史一长占满页面 | `analysis/_qa_panel.html` L16-22；`analysis/_qa_turn.html`；用户截图一 | 最新提问被历史挤到屏幕外，阅读效率低 | P1 |
| IA-37-06 | **多场对比页顶栏缺项且跳错场次**：导航只有「分析工作台 / 多场对比」两项，缺场次入口；「分析工作台」链接指向 `sessions[0]`（选中房间的第一场），不是用户当前想看的场次 | `compare/index.html` L91-97（L94 `href="{% if sessions %}/?session_id={{ sessions[0].session_id }}"`） | 用户点「多场对比」后原来的「场次详情」入口消失；点分析工作台跳到错误场次 | P0 |
| IA-37-07 | **视频导入页导航/跳转指向旧路由**：顶栏「分析工作台」与导入成功跳转均为 `/?session_id=`，返回链接为 `/sessions/{id}` | `sessions/video_import.html` L61-63、L70、L184 | 路由迁移后旧引用失效 | P2（随迁移一并修） |

### 0.2 用户场景

1. **上传数据场景**：用户有一份直播间评论 CSV（逗号分隔值表格文件）→ 打开首屏「场次与数据」→ 新建场次（起个好记的名字）→ 上传文件 → 看导入结果（接受/重复/拒绝多少条）与批次历史 → 看最近入库的评论。
2. **多场次切换场景**：用户有女装、美妆两个场次 → 在「场次与数据」列表点选或新建 → 进入「分析工作台」后还能用下拉框切换场次、顺手重命名 → 生成主题分析、提问、看关键词、看热词/情绪洞察、管理分享与行动项。
3. **多轮问答场景**：用户在同一场次连续追问 3 轮 → 页面默认只展开最新第 3 轮，第 1、2 轮折叠成摘要行，点击摘要可展开回看完整回答与引用。
4. **多场对比场景**：用户在「多场对比」勾选同房间 2 个场次 → 顶栏三项始终在，点「分析工作台」进入默认最近场次（不会跳错），点「场次与数据」回首页。

### 0.3 本轮目标（全部必达，零模型调用）

1. 首屏 `/` 改为「场次与数据」：场次列表 + 新建场次 + 重命名 + 上传评论文件 + 导入/采集批次历史 + 评论概览 + 最近评论 + 真实采集 + 实时雷达 + 全局采集概览。
2. 新增 `/analysis` 分析工作台：场次选择器 + 当前场次重命名 + 原分析功能 + 从详情页迁入的分享、行动项、热词/情绪洞察；移除 `SessDemo` 写死默认值。
3. 多轮问答历史折叠：默认仅最新一轮展开，旧轮折叠为摘要行（原生 `<details>` 实现），轮次/关联前文提示/多轮上下文/轮询行为全部保留。
4. 顶栏在 `/`、`/analysis`、`/compare`、`/s/{sid}/video-import` 统一为固定三项：**场次与数据 / 分析工作台 / 多场对比**；当前页高亮，链接不再跳错场次。
5. 旧路由兼容：`GET /sessions/{sid}` → 302 跳 `/?session_id={sid}`；旧书签 `/?session_id=X&run_id=Y` → 302 跳 `/analysis?session_id=X&run_id=Y`。
6. 同步更新受影响测试、`docs/04-UX-design.md`、`docs/指引手册.md`、`docs/progress.md`、`docs/decision-log.md`。

### 0.4 非目标（本轮明确不做，详见 §12）

视频导入入口放入首页（`/s/{sid}/video-import` 仍要求令牌请求头，浏览器直接点链接会 403，需要额外的令牌呈现方案，另行评估）；删除场次 UI；导入前预览两段式上传；支持新的文件格式；任何 AI 效果/提示词调整；对比导出幂等缓存修复；真实采集合规开关调整。

---

## 1. 需求编号与适用范围

### 1.1 功能变更总表

| 需求编号 | 事项 | 类型 | 涉及变更物 | 优先级 |
|---|---|---|---|---|
| R-37-01 | 顶栏统一三项入口与高亮规则 | 体验重构 | `analysis/index.html`、`sessions/detail.html`（改造为首页模板或重命名）、`compare/index.html`、`sessions/video_import.html` | P0 |
| R-37-02 | 首屏 `/` 改为「场次与数据」：场次列表、新建场次、重命名 | 新页面 + 交互 | `routes_pages.py`（新首页路由）、新模板 `sessions/data_home.html`（或改造 `detail.html`）、复用 `POST/GET/PATCH /api/v1/sessions` | P0 |
| R-37-03 | 上传评论文件 UI（CSV/XLSX/JSON）+ 导入结果反馈 + 批次历史增强 + 最近评论 | 新交互 | 首页模板、前端 JS fetch、复用 `POST /api/v1/sessions/{sid}/imports`；`routes_pages.py` 增加结果横幅与最近评论上下文 | P0 |
| R-37-04 | 真实采集、实时雷达、全局采集概览保留在数据页 | 模块归属 | 首页模板 include 现有 `_collector_panel.html`、`_radar_panel.html`、`_global_collectors.html` | P0 |
| R-37-05 | 分析工作台 `/analysis`：场次选择器、当前场次重命名、无场次空态、默认最近场次 | 路由迁移 + 交互 | `routes_analyses.py`（`analysis_index` 路径与上下文）、`analysis/index.html` | P0 |
| R-37-06 | 模块迁移：分享、行动项、热词 TOP、情绪洞察迁入分析工作台；从数据页移除 | 模块归属 | 抽公共上下文函数；`analysis/index.html` include `_share_panel` 宿主、`_action_items.html`；`routes_pages.py` 清理 | P0 |
| R-37-07 | 问答历史折叠（最新轮展开、旧轮可展开） | 体验优化 | `analysis/_qa_panel.html`、`analysis/_qa_turn.html`、`analysis/index.html` 样式 | P1 |
| R-37-08 | 多场对比页顶栏补全与跳转修正 | Bug 修复 | `compare/index.html` L91-97 | P0 |
| R-37-09 | 旧路由兼容与旧引用更新（`/sessions/{id}` 302、视频导入页链接、`run_id` 旧书签） | 兼容 | `routes_pages.py`、`routes_video_import` 模板 `video_import.html` | P1 |
| R-37-10 | 文档与测试同步（受影响的 4 个测试文件 + 新增测试 + 文案/文档） | 工程纪律 | `tests/**`、`docs/04-UX-design.md`、`docs/指引手册.md`、`docs/progress.md`、`docs/decision-log.md` | P0 |

### 1.2 信息架构（Information Architecture，信息架构）：页面与模块归属

| 模块 | 旧位置 | 新位置 | 说明 |
|---|---|---|---|
| 场次列表 / 新建 / 重命名 | 无界面（仅 API） | **`/` 场次与数据**（列表、新建、重命名）+ **`/analysis`**（选择器旁重命名） | 两处重命名共用 `PATCH /api/v1/sessions/{sid}` |
| 评论概览（总数/批次/来源分类） | `/sessions/{sid}` | **`/` 场次与数据** | 增加上传批次数与采集批次数 |
| 上传评论文件（CSV/XLSX/JSON） | 无界面 | **`/` 场次与数据** | 新增表单 + JS fetch 调用现有导入 API |
| 导入/采集批次历史 | `/sessions/{sid}` | **`/` 场次与数据** | 增加文件名、来源中文标签、失败原因 |
| 最近评论 | `/sessions/{sid}`（仅采集中显示于采集面板） | **`/` 场次与数据** | 独立卡片，最近 15 条，带来源类型标签 |
| 真实采集控制台 | `/sessions/{sid}` | **`/` 场次与数据** | 原 `_collector_panel.html` + `/sessions/{sid}/collector` 片段 |
| 实时雷达 | `/sessions/{sid}` | **`/` 场次与数据** | 原 `_radar_panel.html` + `/sessions/{sid}/radar` 片段 |
| 全局活跃采集概览 | `/sessions/{sid}` | **`/` 场次与数据** | 原 `/collections/overview-panel` 片段 |
| 生成主题分析 / 主题卡片 / 覆盖声明 | `/`（分析工作台） | **`/analysis` 分析工作台** | 功能不变，仅路径与场次来源变化 |
| 问答（多轮追问） | `/` | **`/analysis` 分析工作台** | 增加历史折叠（R-37-07） |
| 关键词与轻量趋势 | `/` | **`/analysis` 分析工作台** | 不变 |
| 热词 TOP | `/sessions/{sid}` | **`/analysis` 分析工作台** | 迁移；按当前场次读取 `SqlHotwordRepository` |
| 情绪洞察（AI 洞察） | `/sessions/{sid}` | **`/analysis` 分析工作台** | 迁移；按当前场次读取 `SqlSessionInsightRepository` |
| 分享 | `/sessions/{sid}` | **`/analysis` 分析工作台** | 迁移；片段 `/sessions/{sid}/share-panel` 不变 |
| 行动项 | `/sessions/{sid}` | **`/analysis` 分析工作台** | 迁移；片段 `/sessions/{sid}/action-items-panel` 与 API 不变 |
| 多场对比 | `/compare` | **`/compare`** | 功能不变；仅修顶栏（R-37-08） |
| 录屏评论提取（视频导入） | `/s/{sid}/video-import` | `/s/{sid}/video-import` | 页面独立；只更新顶栏、返回链接、成功跳转 |

### 1.3 路由表（页面与 HTMX 片段）

| 路径 | 方法 | 类型 | 顶栏高亮 | 行为 |
|---|---|---|---|---|
| `/` | GET | 页面 | 场次与数据 | 新首页；可选 `session_id`；`run_id` 存在时 302 到 `/analysis`（见 §3.1）；`uploaded` 用于展示批次结果横幅 |
| `/analysis` | GET | 页面 | 分析工作台 | 分析工作台；可选 `session_id`、`run_id` |
| `/compare` | GET | 页面 | 多场对比 | 现状不变，顶栏修正 |
| `/sessions/{session_id}` | GET | 重定向 | — | 302 → `/?session_id={session_id}`；场次不存在则 404 页面 |
| `/s/{session_id}/video-import` | GET/POST | 页面/接口 | 场次与数据 | 不变；更新顶栏与返回/成功跳转 |
| `/sessions/{id}/collector`、`/radar`、`/share-panel`、`/action-items-panel` | GET | HTMX 片段 | — | 保留不变（share/action 片段由分析工作台引用） |
| `/collections/overview-panel` | GET | HTMX 片段 | — | 保留不变（首页引用） |
| `/qa/ask`、`/qa/runs/{run_id}` | POST/GET | HTMX 片段 | — | 保留；渲染时按折叠规则传参（§3.5） |
| `/analyses/{run_id}/progress` | GET | HTMX 片段 | — | 保留不变 |
| `/api/v1/sessions`、`/api/v1/sessions/{id}`、`/api/v1/sessions/{id}/imports`、`/api/v1/imports/{batch_id}`、`/api/v1/analyses/*`、`/api/v1/qa/*`、`/api/v1/compare/*`、`/api/v1/action-items/*` 等 | — | REST API | — | **契约零改动** |

### 1.4 非目标清单（本轮不做）

| 非目标 | 原因 | 重启条件 |
|---|---|---|
| 在首页放录屏导入入口 | `/s/{sid}/video-import` GET 需要 `X-Session-Token` 请求头，浏览器链接无法自动携带，需要另行设计安全方式 | 单独任务评估令牌传递方式 |
| 删除场次 UI | 现有 DELETE 会因子记录返回 409，需要级联删除方案 | DEV-18 级联删除 |
| 上传前两步预览（preview → 确认导入） | 一步式上传已满足核心闭环，先验证使用频率 | 用户反馈需要预览 |
| 新增文件格式（如 TXT/Parquet） | 现有 CSV/XLSX/JSON 已覆盖 | 有真实样本后 |
| 场次列表分页/搜索 | 当前场次数十级，暂不需要 | 场次 > 200 |
| 导入文件 `force_source_type`、幂等跳过 UI | 后端已具备，本轮不做界面 | 用户反馈需要 |
| 对比导出幂等缓存修复 | 属 DEV-32 遗留，独立事项 | 单独修复 |
| 真实采集合规开关（`allow_real_collection`）调整 | 产品负责人专属决策 | 合规确认 |
| 提示词版本切换 / AI 效果优化 | 本轮零模型调用 | 无 |

---

## 2. 输入输出与页面规格

### 2.1 顶栏（所有主导航页面统一）

固定三项，顺序不可变，文案不可变：

```
LiveInsight [直播评论洞察]     场次与数据   分析工作台   多场对比
```

| 页面 | 场次与数据 href | 分析工作台 href | 多场对比 href | active |
|---|---|---|---|---|
| `/`（无场次） | `/` | `/analysis` | `/compare` | 场次与数据 |
| `/`（当前场次 sid） | `/?session_id={sid}` | `/analysis?session_id={sid}` | `/compare` | 场次与数据 |
| `/analysis`（当前场次 sid） | `/?session_id={sid}` | `/analysis?session_id={sid}` | `/compare` | 分析工作台 |
| `/compare` | `/` | `/analysis` | `/compare` | 多场对比 |
| `/s/{sid}/video-import` | `/?session_id={sid}` | `/analysis?session_id={sid}` | `/compare` | 场次与数据 |

规则：
- 任何页面不得出现「场次详情」文字作为顶栏入口（统一叫「场次与数据」）。
- 任何页面不得出现四项或两项导航；禁止 `href` 指向 `sessions[0]` 这种猜测场次。
- active 项用 `class="nav-tab active"`（沿用现有样式），其他项 `class="nav-tab"`。
- 分享只读页 `/s/share/{token}` 不参与主导航（保持独立只读页）。

### 2.2 `/` 场次与数据（新首页）

页面结构自上而下：

1. 顶栏（§2.1）。
2. 页面标题「场次与数据」+ 副标题「先管理数据来源（上传评论文件 / 真实采集），再去分析工作台做主题分析与问答」。
3. **批次结果横幅**（仅 `?uploaded={batch_id}` 且批次存在时显示）：
   - 成功批次：`导入完成：批次 {batch_id 后 10 位} · 来源 {来源中文} · 接受 {accepted_rows} 条 · 新增 {inserted?} · 重复 {dedup_rows} 条 · 拒绝 {rejected_rows} 条`（导入响应里的 `inserted_rows` 不落库在批次表，横幅展示批次表字段：`accepted_rows/dedup_rows/rejected_rows`，不虚构新增数）。
   - 失败批次：`导入失败：{error_summary 友好文案}`（原始 `error_code` 保留在括号内，不吞错）。
   - 批次号不存在：不显示横幅，不报错。
4. **场次列表 + 新建场次**（同一卡片区域，左右或上下排列，移动端堆叠）：
   - 场次列表：按 `updated_at` 倒序（沿用 `SqlSessionRepository.list`），每条展示：显示名 `name`、别名 `alias`（有则显示）、平台中文名、房间 `room_id`（有则显示）、`session_id`（小号等宽字，便于排查）、评论数、批次数、更新时间 `updated_at`（格式 `YYYY-MM-DD HH:MM`）。
   - 当前场次行高亮（`active` 样式）；点击「管理数据」或整行 → `/?session_id={sid}`。
   - 当前场次行提供「重命名」折叠入口（`<details>` 或按钮）：输入框默认当前 `name`（maxlength=120）+ 「保存」按钮；保存调用 `PATCH /api/v1/sessions/{sid}`，请求体 `{"name": "<新名称>"}`，带 `X-Session-Token` 与 `Content-Type: application/json`；成功后刷新当前页（保持 `session_id` 不变）；失败（400 校验失败 / 403 令牌 / 404 不存在）在表单下方就地显示错误文案。
   - 列表为空（无场次）：显示空状态「还没有场次。先在下方新建一个场次，再上传评论文件或开启真实采集。」；不显示当前场次区。
   - **新建场次表单**：字段「场次名称」（必填，1-120 字）、「平台」（下拉：抖音 douyin / 快手 kuaishou / B站 bilibili / 自定义 custom，默认抖音）、「房间 ID」（选填）、「好记别名」（选填，冲突 409）；提交调用 `POST /api/v1/sessions`（带令牌）；201 成功后跳转 `/?session_id={新 session_id}`；400/409 在表单下方就地显示错误文案。
5. **当前场次数据源区**（仅选中了场次时渲染；无场次时整块不渲染）：
   - 区块标题显示 `{name}（{alias 或 session_id}）`。
   - **评论概览**：评论总数、批次数、真实采集批次数、上传批次数。
   - **上传评论文件**卡片：见 §2.3。
   - **真实采集**卡片：沿用 `_collector_panel.html` 与 `/sessions/{sid}/collector` 轮询（现有行为与合规开关文案不变）；非采集中时静态展示合规状态，采集中每 1.5 秒刷新。
   - **实时雷达**卡片：沿用 `_radar_panel.html` 与 `/sessions/{sid}/radar`（合规开关关闭时显示现有提示）。
   - **导入/采集批次历史**卡片：见 §2.4。
   - **最近评论**卡片：见 §2.4。
   - **全局活跃采集概览**（页面顶部，沿用 `#global-overview` 2 秒轮询）：保留在页面顶部与「真实采集」区域上方均可，位置实现时与现详情页保持一致（放在场次数据源区上方），不放在无场次空态里（无场次时仍可显示全局概览，因为采集是全局的）。

空态（无任何场次）：页面只显示第 1-4 项（顶栏、标题、全局概览可选、场次列表空态 + 新建表单），HTTP 200。

### 2.3 上传评论文件（首页卡片内）

表单元素（`sessions/data_home.html`）：

- 标题「上传评论文件」。
- 说明文案：「支持 CSV / XLSX / JSON（逗号分隔值表格 / Excel / JSON 文本），单个文件不超过 10 MB、不超过 50,000 行；必需字段：room_id、content、recv_at。」
- `<form id="upload-form" enctype="multipart/form-data">`：
  - `<input type="file" id="upload-file" name="file" accept=".csv,.xlsx,.json">`
  - `<button type="submit" class="btn" id="upload-submit">上传并导入</button>`
  - `<span id="upload-loading" class="htmx-indicator">上传中...</span>`
- `<div id="upload-result" class="upload-result" role="status"></div>` 用于失败时就地提示。

前端提交规则（普通 JS，不依赖 htmx 处理 JSON）：

1. `submit` 事件 `preventDefault()`。
2. 未选择文件 → `#upload-result` 显示「请先选择要上传的评论文件。」，不发请求。
3. 读取 `<body>` 上的令牌（沿用 `hx-headers` 或新增 `data-token`），构造 `FormData`，`fetch('/api/v1/sessions/{sid}/imports', {method: 'POST', headers: {'X-Session-Token': token}, body: formData})`。
4. 成功（HTTP 201）→ `window.location.href = '/?session_id={sid}&uploaded=' + encodeURIComponent(res.batch_id)`（整页刷新，由服务端渲染结果横幅、批次历史、评论概览、最近评论）。
5. 失败：
   - 403 → `#upload-result` 显示「写操作令牌缺失或已失效（重启应用后令牌会变化），请刷新页面后重试。」
   - 404 → 「场次不存在，请刷新页面后重试。」
   - 其他非 2xx → 读取响应 JSON 的 `message`（无则用 `HTTP {status}`）显示，保留已选文件与页面状态，不刷新。
   - 网络异常 → 「上传失败：网络异常，请稍后重试。」
6. 提交期间禁用提交按钮并显示「上传中...」，请求结束后恢复。

后端保证：
- 文件格式、大小、行数、字段校验由现有 `ImportAppService.import_any` 全权负责，前端 `accept` 仅作体验优化，不作为安全边界。
- 解析失败仍创建 `failed` 批次（现有行为），页面通过 `uploaded={batch_id}` 横幅与批次历史同时呈现失败原因。
- 重复上传同一文件：由现有跨批去重（`dedup_rows`）处理，不新增幂等拦截。

### 2.4 批次历史与最近评论

**批次历史**（`SqlImportBatchRepository.list_by_session`，按 `imported_at` 倒序）：

| 列/元素 | 内容 |
|---|---|
| 批次号 | `batch_id` 后 10 位（等宽） |
| 文件名 | `file_name`（有则显示，无则 `-`） |
| 来源标签 | 中文映射：`live_comment`→实时采集、`csv_upload`→上传 CSV、`xlsx_upload`→上传 Excel、`json_upload`→上传 JSON、`mock`→演示数据、`unknown`→未知；未知值原样显示 |
| 状态标签 | `done`→完成、`failed`→失败、`processing`→处理中、其他原样 |
| 统计 | `accepted_rows` 接受 · `dedup_rows` 重复 · `rejected_rows` 拒绝 |
| 时间 | `imported_at` 格式化 `YYYY-MM-DD HH:MM` |
| 失败原因 | `status == 'failed'` 时展示 `error_summary`（限长 200 字，超出截断加省略号） |

超过 10 条时沿用现有「展开全部 / 收起」交互（`toggleBatches`）。无批次时显示空状态「还没有导入或采集批次」。

**最近评论**（`SqlCommentRepository.fetch_range(session_id, None, None, limit=5000)` 取最后 15 条并按时间倒序展示；实现可选：若后续为性能优化新增仓储方法 `list_recent(session_id, limit=15) ORDER BY occurred_at DESC`，允许作为实现细节）：

- 每条：来源标签（`comments.source_type` 中文映射，同上）、作者掩码 `author_name_masked`、内容 `content`、时间 `occurred_at` 格式化 `YYYY-MM-DD HH:MM:SS`。
- 无评论：空状态「该场次还没有评论。可上传评论文件，或开启真实采集。」
- 页面不提供评论编辑/删除。

### 2.5 `/analysis` 分析工作台

由原 `/` 页面迁移而来，页面结构与现有主体保持一致，新增/变更如下：

1. 顶栏（§2.1，active=分析工作台）。
2. 页面头部「分析工作台」：
   - **场次选择器**：`<select id="session-select" name="session_id" onchange="location.href='/analysis?session_id='+encodeURIComponent(this.value)">`，选项为全部场次，显示格式 `{name}（{alias 或 session_id 后 12 位}）`，当前场次 `selected`。
   - **当前场次重命名**：`<details>` 折叠表单，输入框默认当前 `name`，保存走 `PATCH /api/v1/sessions/{sid}`（同 §2.2），成功后 `location.href = '/analysis?session_id=' + encodeURIComponent(sid)`；失败就地显示错误。
   - 元信息标签：范围、参与评论数、分块数（沿用现有）。
3. 外发/本地提示（SEC-004，保留在分析工作台）：
   - 外部模型：`数据外发说明：评论文本将发送至 {model_external_name}（仅最小必要范围）` + 首次提交 `confirm` 确认（`egress_ack`）逻辑沿用。
   - 本地假模型：`本地假模型演示模式 · 数据不出本机`。
4. 运行控制：生成主题分析按钮（提交 `POST /api/v1/analyses/theme` 带令牌，请求体 `{session_id}`），成功后跳转 `/analysis?session_id={sid}&run_id={run_id}`；取消运行按钮沿用。
5. 运行进度、主题卡片、覆盖声明（沿用现有 `_progress.html`、`_themes.html`）。
6. 问答面板（`_qa_panel.html`，含折叠规则 §2.7）。
7. 关键词与轻量趋势面板（`_keywords_panel.html`，沿用）。
8. **热词 TOP + 情绪洞察（AI 洞察）**：从原详情页迁移；读取当前场次的 `hotwords` 与 `insight`（上下文构造逻辑与旧 `session_detail_page` 一致）；无数据时显示原空状态文案；错误时沿用「AI 分析暂时不可用，请稍后重试。」（不显示内部错误细节）。
9. **分享**卡片：从原详情页迁移；`#share-panel` 仍通过 `hx-get="/sessions/{sid}/share-panel"` 加载（片段路由需令牌，页面 `body hx-headers` 已带令牌）。
10. **行动项**卡片：从原详情页迁移；`#action-items-panel` 仍通过 `hx-get="/sessions/{sid}/action-items-panel"` 加载，初始上下文复用 `_action_items_panel_context`（首屏直接可用，不空白）。

场次解析规则见 §3.1。空态（系统无任何场次，且未传 `session_id`）：HTTP 200，显示「还没有场次。请先到「场次与数据」新建场次或上传评论文件。」+ 链接 `/?` 按钮；不渲染运行控制、问答、关键词、热词、分享、行动项等依赖场次的区块；保留顶栏、页面标题、外发/本地提示（SEC-004 口径不变）。

传入不存在的 `session_id`：返回 HTTP 404 的 HTML 页面（内容「场次不存在」+ 返回「场次与数据」链接 + 顶栏），不渲染任何场次数据，不返回 JSON 堆栈。

### 2.6 模块迁移的实现要求

- 将原 `session_detail_page` 中「热词 + 情绪洞察上下文」「行动项上下文」抽成可复用函数（例如放在 `routes_pages.py` 中导出，或新建轻量模块），数据页/分析页共用同一查询口径，禁止两处各写一份 SQL。
- 原 `GET /sessions/{session_id}` 不再渲染 `detail.html`，改为重定向；`detail.html` 不再作为数据页模板维护（内容拆分为新首页模板 `sessions/data_home.html`；旧文件删除或保留为备份由实现时决定，备份只允许放 `backup/`，仓库内不保留死模板）。
- 现有 HTMX 片段路由 `/sessions/{id}/collector`、`/radar`、`/share-panel`、`/action-items-panel` 全部保留原路径与返回结构；只允许为新增需求调整上下文，不破坏现有测试。

### 2.7 问答历史折叠

- 折叠容器：`analysis/_qa_panel.html` 遍历 `qa_panel.turns` 时设置 `turn_collapsed`：
  - 规则：**旧轮折叠、最新轮展开、未终态永不折叠**。
    - `is_last = loop.last`
    - `turn_collapsed = (not is_last) and (turn.status not in ('queued', 'running'))`
- `analysis/_qa_turn.html`：
  - 当 `turn_collapsed` 为真：外层用 `<details class="card qa-turn qa-turn-old" id="qa-run-{{ turn.run_id }}">`，先输出 `<summary class="qa-turn-summary">第 {{ turn.turn_no }} 轮 · {{ turn.question | truncate(40, true, '…') }} · {{ turn.status_label }}</summary>`，其后原样输出轮次头、问题、回答、证据引用（全部留在 DOM 内，可用浏览器页内查找定位，不丢失信息）。
  - 当 `turn_collapsed` 为假（最新轮、或片段单独渲染）：保持现有 `<div class="card qa-turn ...">` 结构与 `qa-poll` 轮询属性不变。
- 轮询片段 `GET /qa/runs/{run_id}` 渲染 `_qa_turn.html` 时不传 `turn_collapsed`（默认假）→ 始终展开，轮询属性与现有行为不变。
- 提交返回整面板（`POST /qa/ask`）：新轮为最新轮自动展开，旧轮折叠。
- 折叠状态不持久化到服务端（刷新页面回到默认：仅最新轮展开）；不使用 `localStorage`；不依赖外部 JS，仅用原生 `<details>`。
- 保留内容：轮次（第 N 轮）、关联前文/独立问答 chip、快照缺失提示、状态文案、问题、回答摘要、证据状态、引用数量与引用列表、错误信息；文案不得改写。
- 样式：`analysis/index.html` 增加 `.qa-turn-old` 与 `.qa-turn-summary` 样式（摘要可点击、光标手型、旧轮卡片间距略小），不改动既有主题配色规范（白底、浅灰背景、蓝色主色，无装饰符号）。

### 2.8 `/compare` 多场对比修复

- 顶栏替换为 §2.1 固定三项（active=多场对比）。
- 其余选择区、提交、进度轮询、结果、导出按钮全部保持不变。

### 2.9 旧路由与引用更新

1. `GET /sessions/{session_id}`：
   - 场次存在 → `RedirectResponse(url=f"/?session_id={session_id}", status_code=302)`。
   - 场次不存在 → 404 HTML 页面（同 §2.5 口径）。
2. `GET /?session_id={sid}&run_id={run_id}`（旧分析结果书签）→ 302 到 `/analysis?session_id={sid}&run_id={run_id}`（仅当 `run_id` 非空时）。
3. `analysis/index.html` 的 `submitAndRun` 跳转改为 `/analysis?session_id=...&run_id=...`。
4. `video_import.html`：
   - 顶栏三项（§2.1），active=场次与数据。
   - 「返回场次详情」改为「返回场次与数据」，href `/?session_id={{ session_id }}`。
   - 导入成功后的「前往分析工作台查看」按钮 `link.href = '/analysis?session_id=' + encodeURIComponent(sessionId)`。
5. 其他源代码中出现的 `/?session_id=` 一律复核：属于「去分析工作台」语义的改 `/analysis?session_id=`；属于「场次数据」语义的保留 `/`。

---

## 3. 业务规则（确定性，由程序保证）

### 3.1 场次解析与默认规则

1. `/` 与 `/analysis` 的 `session_id` 查询参数允许缺省或为空字符串。
2. 解析顺序：
   - 传了非空 `session_id`：查库；存在 → 使用该场次；不存在 → HTTP 404 HTML 页面（不静默替换成其他场次，避免「看到别人的数据」）。
   - 未传或空：取 `SqlSessionRepository.list(limit=1)` 的第一条（按 `updated_at` 倒序，即最近更新的场次）；无场次 → 空态。
3. 不自动创建场次（防止页面访问在真实库写入脏数据）。
4. 查询参数中的 `session_id` 只做等值查询与 URL 拼接，必须经 URL 编码；不得将其拼入 SQL 字符串（仓储使用参数化查询）。
5. `/` 上 `run_id` 非空：302 到 `/analysis?session_id={session_id}&run_id={run_id}`（`session_id` 为空时传空，由 `/analysis` 走默认规则）。

### 3.2 场次新建、重命名规则

1. 新建走现有 `POST /api/v1/sessions`，字段校验完全沿用 `domain/session_rules.py`：
   - `name`：去首尾空白后 1-120 字；非法 → 400（`SESSION_NAME_INVALID` 等现有错误码）。
   - `platform` 允许集合：`douyin` / `kuaishou` / `bilibili` / `custom`（下拉只给这四个选项）。
   - `alias` 唯一，冲突 → 409 `SESSION_ALIAS_TAKEN`；页面显示「别名已被占用，请换一个」。
2. 重命名只改 `name`（不提供 `alias` 修改入口，本轮不做）；调用 `PATCH /api/v1/sessions/{sid}`，请求体只含 `{"name": ...}`。
3. 重命名不得改变：`session_id`、评论/批次/运行/分享/行动项的关联关系、分享链接（分享令牌不变）、当前 URL 的 `session_id`。
4. 名称为空、纯空白或超过 120 字 → 服务端 400，前端就地提示，不刷新页面。
5. 名称可重复（现有规则未对 `name` 做唯一约束），不新增唯一约束。
6. 所有新建/重命名请求必须携带 `X-Session-Token`；缺失或不匹配由现有 `SecurityMiddleware` 返回 403，前端显示令牌提示文案。

### 3.3 上传与导入规则

1. 上传目标场次 = 当前页面选中的场次 `session_id`；隐藏字段与 JS 中的 `sid` 来自服务端渲染的当前场次，禁止从 `location.hash` 等客户端可篡改来源拼接目标。
2. 支持扩展名：`.csv` / `.xlsx` / `.json`（大小写不敏感，由后端分派器现规则决定）；其他扩展名由后端返回失败批次并在结果中显示原因。
3. 大小 ≤ 10 MB、总行数 ≤ 50,000（现有 `MAX_FILE_BYTES`、`MAX_ROWS` 常量，不修改）。
4. 成功响应（HTTP 201）可能包含 `status="failed"`（整文件解析失败仍落一批次）：页面按 `status` 区分「导入完成」与「导入失败」横幅。
5. 上传后页面必须同时反映：结果横幅、批次历史新增一行、评论概览计数更新、最近评论更新（通过整页刷新自然满足）。
6. 不在前端做行的解析与校验（避免与后端规则漂移）；前端只做「是否选文件」的必填拦截。
7. 文件名、错误信息展示时一律经模板转义或 `textContent` 写入，禁止 `innerHTML` 拼接。

### 3.4 模块归属单一事实源

1. 一个模块在界面上只出现在归属页面一次：分享/行动项/热词/情绪洞察只出现在 `/analysis`；上传/批次/真实采集/实时雷达/最近评论只出现在 `/`；对比只在 `/compare`。
2. `/sessions/{sid}` 不再渲染旧详情页，避免两处模板内容漂移。
3. 顶栏链接集中于一个 Jinja 片段（例如 `partials/_nav.html`），各页面 include 并传入 `active_nav` 与 `nav_session_id`，禁止每个模板各写一份三项导航（当前 4 个模板复制粘贴导致缺项）。

### 3.5 问答折叠规则

1. 折叠判定只在模板层完成：`turn_collapsed = (not is_last) and (turn.status not in ('queued', 'running'))`。
2. 任何轮次的问题、回答、引用、错误信息必须保留在响应 HTML 中（折叠用 `<details>`，不用条件删除）。
3. 未终态轮次必须展开且保留 `qa-poll` 轮询属性（`hx-get="/qa/runs/{run_id}"`、`hx-trigger="every 2s"`）。
4. 最新一轮终态后仍展开；刷新页面后旧轮重新折叠。
5. 模板继续禁用 `|safe`（XSS 边界不变）。

### 3.6 文案规范

1. 界面文案不使用表情符号或装饰符号；沿用现有主题（`partials/_theme.css`）。
2. 页面标题：`场次与数据 · LiveInsight`、`LiveInsight 分析工作台`、`LiveInsight · 同房间多场对比`（可在实现时统一为 `{页名} · LiveInsight`）。
3. 错误文案面向用户：说明发生了什么 + 下一步做什么；不展示堆栈、绝对路径、数据库语句。

---

## 4. 变更后的业务流程

### 4.1 主流程一：新建场次并上传评论文件

```
/ (场次与数据)
  → 新建场次表单（名称=女装专场，平台=抖音）
  → POST /api/v1/sessions（带令牌）
  → 201 → 跳转 /?session_id=ses_xxx
  → 选择 CSV 文件 → 点击「上传并导入」
  → JS fetch POST /api/v1/sessions/ses_xxx/imports（multipart，带令牌）
  → 201 {batch_id, status: done, accepted_rows...}
  → 跳转 /?session_id=ses_xxx&uploaded=imp_xxx
  → 页面顶部显示导入完成横幅；批次历史新增该批次；评论概览/最近评论已更新
```

### 4.2 主流程二：重命名场次并进入分析工作台

```
/ (当前场次 ses_xxx)
  → 点击「重命名」→ 输入「女装 12-19 专场」→ 保存
  → PATCH /api/v1/sessions/ses_xxx {name}（带令牌）
  → 200 → 刷新页面，标题/列表/顶栏链接均显示新名称，sid 不变
  → 点顶栏「分析工作台」→ /analysis?session_id=ses_xxx
  → 生成主题分析 → 主题卡片；问答追问；关键词；热词/情绪洞察；分享；行动项
```

### 4.3 主流程三：多轮问答折叠

```
/analysis?session_id=ses_xxx
  → 第 1 轮提问 → 面板返回：第 1 轮展开（轮询中）
  → 第 2 轮提问 → 面板返回：第 1 轮折叠为 <details> 摘要行，第 2 轮展开（轮询中）
  → 第 3 轮提问 → 第 1、2 轮折叠，第 3 轮展开
  → 刷新页面 → 默认仍只展开第 3 轮
  → 点击第 1 轮摘要行 → 展开查看完整问题/回答/引用
```

### 4.4 主流程四：多场对比导航

```
/compare（房间下拉 + 场次多选）
  → 顶栏始终可见：场次与数据 / 分析工作台(active=多场对比) / 多场对比
  → 点「分析工作台」→ /analysis（默认最近场次，或空态），不再跳 sessions[0]
  → 点「场次与数据」→ /
```

---

## 5. 异常与安全边界

| 编号 | 场景 | 处理 | HTTP / 行为 |
|---|---|---|---|
| B-37-01 | 访问 `/sessions/{sid}` 旧链接 | 存在则重定向；不存在返回 404 HTML | 302 → `/?session_id={sid}`；404 页面 |
| B-37-02 | `/` 或 `/analysis` 传入不存在的 `session_id` | 404 HTML 页面「场次不存在」+ 返回首页链接（不渲染任何场次数据） | 404 |
| B-37-03 | 数据库无任何场次 | 首页显示新建表单 + 空态；分析页显示空态 + 去首页链接 | 200 |
| B-37-04 | 重命名提交空名/超长 | 后端 400，前端就地提示，不刷新 | 400 |
| B-37-05 | 重命名/新建/上传未带令牌或令牌失效 | 中间件 403；前端显示「写操作令牌缺失或已失效…」 | 403 |
| B-37-06 | 新建场次别名冲突 | 409 `SESSION_ALIAS_TAKEN`，前端显示「别名已被占用，请换一个」 | 409 |
| B-37-07 | 上传未选择文件 | 前端拦截，提示「请先选择要上传的评论文件。」 | 不发请求 |
| B-37-08 | 上传不支持的格式（如 .txt） | 后端生成 failed 批次（现有行为），页面横幅 + 批次历史显示失败原因 | 201 + status=failed |
| B-37-09 | 上传文件超过 10 MB 或 50,000 行 | 后端解析失败批次（现有规则），页面显示失败原因 | 201 + status=failed |
| B-37-10 | 上传空文件 | 后端失败批次或 0 行（沿用现有解析器行为），页面如实显示，不伪装成功 | 201 + 视图如实展示 |
| B-37-11 | `?uploaded=` 指向不存在批次 | 忽略横幅，不报错 | 200 |
| B-37-12 | 问答轮询片段在旧轮上被调用 | 始终展开渲染（`turn_collapsed` 默认假），不返回折叠壳 | 200 |
| B-37-13 | 场次名/别名/文件名/评论/问题含 `<script>` 或 HTML | Jinja2 自动转义；JS 用 `textContent`；模板禁用 `|safe` | 转义输出，不执行 |
| B-37-14 | 跨场次串数据 | 页面所有区块只按解析出的当前 `session_id` 查询；片段路由仍按路径中的 `session_id` 取数；上传/重命名只作用于页面当前 sid | 无跨场数据 |
| B-37-15 | 分享片段/行动项片段被分析页加载 | 依赖页面 `body hx-headers` 携带令牌；未授权请求由现有 `require_boot_token` 拒绝 | 403 |
| B-37-16 | 外部模型外发提示缺失 | `/analysis` 始终渲染 SEC-004 提示与首次提交确认；本地模式显示「数据不出本机」 | 文案断言 |
| B-37-17 | 令牌/密钥泄露 | 不得把令牌写入 URL、日志、错误文案；页面仅内联 `X-Session-Token` 请求头（现有方式） | 无泄露 |

安全边界强调：
- **安全控制仍由服务端确定性代码实现**：写令牌（`SecurityMiddleware`）、场次/批次存在性校验、文件格式/大小/行数限制、HTML 转义，均为既有后端能力，本轮不弱化、不提供前端绕过入口。
- 本轮不新增任何接收用户输入并拼接到 SQL、文件路径、命令的入口；新建/重命名/上传全部复用既有参数化仓储与既有校验。

---

## 6. 与现有功能及历史数据的兼容要求

1. **数据库**：零 schema 变更、零迁移、零数据改写。
2. **API 契约**：`/api/v1/**` 请求/响应结构零改动（新建/重命名/上传/批次查询全部复用现有端点）。
3. **提示词**：`prompts/registry.yaml` 与所有提示词版本零改动。
4. **历史数据**：既有场次、评论、批次、运行、分享、行动项、问答线程全部可继续访问；分享链接有效性与令牌不变。
5. **HTMX 片段路由**：`/sessions/{id}/collector`、`/radar`、`/share-panel`、`/action-items-panel`、`/collections/overview-panel`、`/qa/ask`、`/qa/runs/{id}`、`/analyses/{run_id}/progress` 路径与响应结构保持兼容，避免书签与测试断裂。
6. **旧链接兼容**：`/sessions/{sid}` 302 到新首页；旧分析结果书签（带 `run_id`）302 到 `/analysis`。
7. **测试调整原则**：仅因路由迁移/模块搬迁更新访问路径，不删除断言、不降低断言强度；新增折叠、上传、导航、重命名相关断言。
8. **备份**：被替换的旧模板与临时验收脚本只写入工作区 `backup/`，不写 C 盘，不污染仓库。

---

## 7. 验收标准（GWT：Given/When/Then，给定-当-则）

### 7.1 R-37-01 顶栏统一（4 条）

| 编号 | 场景 | 预期 |
|---|---|---|
| A-37-01 | 依次打开 `/`、`/analysis`、`/compare`、`/s/{sid}/video-import` | 四页顶栏均且仅含三个导航项，文案顺序为「场次与数据 / 分析工作台 / 多场对比」 |
| A-37-02 | 同一场次下检查各页 active 项 | `/` 与视频导入页高亮场次与数据；`/analysis` 高亮分析工作台；`/compare` 高亮多场对比 |
| A-37-03 | 在 `/compare` 查看顶栏链接 | 场次与数据 href=`/`；分析工作台 href=`/analysis`（不含 `sessions[0]` 拼接）；多场对比 href=`/compare` |
| A-37-04 | 在分析页与首页检查顶栏分析工作台链接 | 携带当前 `session_id` 参数，点击后进入同一场次 |

### 7.2 R-37-02 场次管理（6 条）

| 编号 | 场景 | 预期 |
|---|---|---|
| A-37-05 | 空库打开 `/` | 200；显示空态文案与新建场次表单；不显示数据源区 |
| A-37-06 | 填写名称/平台提交新建 | 201 后跳转 `/?session_id={新 sid}`；列表出现该场次；评论数与批次数为 0 |
| A-37-07 | 新建时使用已占用别名 | 409；表单下方显示「别名已被占用，请换一个」；不跳转 |
| A-37-08 | 新建时名称为空白（绕过前端直接请求） | 400；界面提示错误，不创建场次 |
| A-37-09 | 对当前场次重命名 | PATCH 200；刷新后页面标题、场次列表、选择器显示新名称；`session_id`、URL 不变 |
| A-37-10 | 重命名名称为空白或 121 字 | 400；就地提示；不刷新；场次原名不变 |

### 7.3 R-37-03 上传与数据页（6 条）

| 编号 | 场景 | 预期 |
|---|---|---|
| A-37-11 | 首页选中场次后点击上传未选文件 | 提示「请先选择要上传的评论文件。」；无网络请求 |
| A-37-12 | 上传合法 CSV（2 条有效数据） | 跳转 `/?session_id={sid}&uploaded={batch_id}`；横幅显示完成与接受/重复/拒绝数量；评论概览总数 +2；批次历史新增 1 行；最近评论显示新内容 |
| A-37-13 | 重复上传同一 CSV | 第二次横幅显示接受与重复数量（重复行计入 `dedup_rows`）；评论总数不重复增长 |
| A-37-14 | 上传不支持格式（.txt 伪装或缺失必需列） | 横幅显示导入失败与原因；批次历史出现 failed 行并显示失败原因 |
| A-37-15 | 不带令牌直接 `POST /api/v1/sessions/{sid}/imports` | 403（既有安全边界不变） |
| A-37-16 | 无批次/无评论的场次 | 批次历史与最近评论各自显示空状态文案 |

### 7.4 R-37-04 数据页采集模块保留（2 条）

| 编号 | 场景 | 预期 |
|---|---|---|
| A-37-17 | 打开 `/` 选中场次 | 页面含真实采集卡片、实时雷达卡片、全局采集概览轮询容器，且不再含分享/行动项/热词/情绪洞察/问答/主题分析区块 |
| A-37-18 | 合规开关关闭时 | 实时雷达与真实采集展示现有未开启提示，不报 500 |

### 7.5 R-37-05 / R-37-06 分析工作台与模块迁移（6 条）

| 编号 | 场景 | 预期 |
|---|---|---|
| A-37-19 | 访问 `/analysis`（未传 session_id，库中有多个场次） | 默认选中 `updated_at` 最新的场次；页面元信息与问答/关键词/热词/分享/行动项全部属于该场次 |
| A-37-20 | 访问 `/analysis?session_id={sid}` | 选择器选中该场次，其他场次不在选项中被误选；页面显示「场次」对应 sid |
| A-37-21 | 在选择器切换场次 | 浏览器跳转 `/analysis?session_id={新 sid}`；页面各模块切换为新场次数据，无旧场次残留 |
| A-37-22 | 访问 `/analysis?session_id=not_exist` | 404 HTML 页面含「场次不存在」与返回「场次与数据」链接；无场次数据 |
| A-37-23 | 空库访问 `/analysis` | 200；空态提示去「场次与数据」；不渲染问答/主题/分享/行动项；外发/本地提示仍在 |
| A-37-24 | 在有热词/洞察/行动项的场次打开分析页 | 热词 TOP、情绪洞察、分享卡片、行动项卡片均渲染；分享/行动项片段请求带令牌返回 200；数据页 `/` 不再出现这些卡片 |

### 7.6 R-37-07 问答折叠（5 条）

| 编号 | 场景 | 预期 |
|---|---|---|
| A-37-25 | 同线程 3 轮问答完成后打开 `/analysis?session_id=` | 第 1、2 轮为 `<details>` 未展开状态，第 3 轮展开；三个轮次的问题/回答/引用文本均在 HTML 中存在 |
| A-37-26 | 第 1 轮进行中（queued/running）时查看面板 | 未终态轮次永不折叠，且带 `qa-poll` 与轮询地址 |
| A-37-27 | 提交第 2 轮后 | 返回面板中第 1 轮折叠、第 2 轮展开；轮次文案「第 1 轮」「第 2 轮」与关联前文 chip 保留 |
| A-37-28 | 直接访问 `/qa/runs/{run_id}` 片段 | 返回单卡片展开状态（无折叠壳），内容与轮次提示完整 |
| A-37-29 | 问题含 `<script>` 且处于折叠轮次 | 页面文本为转义实体；模板仍不含 `|safe` |

### 7.7 R-37-08 / R-37-09 对比与旧链接（4 条）

| 编号 | 场景 | 预期 |
|---|---|---|
| A-37-30 | 打开 `/compare` | 三导航项齐全；对比选场/提交/结果/导出流程仍可用（既有测试不回归） |
| A-37-31 | 访问 `/sessions/{sid}` | 302 重定向到 `/?session_id={sid}`；跟随重定向后 200 且为场次与数据页 |
| A-37-32 | 访问 `/sessions/not_exist` | 404 HTML 页面 |
| A-37-33 | 访问 `/?session_id={sid}&run_id={run_id}` | 302 到 `/analysis?session_id={sid}&run_id={run_id}`；分析页按 run_id 展示对应运行 |

### 7.8 视频导入页与全量回归（3 条）

| 编号 | 场景 | 预期 |
|---|---|---|
| A-37-34 | 打开 `/s/{sid}/video-import`（带令牌） | 顶栏三项、返回链接指向 `/?session_id={sid}`、成功跳转脚本指向 `/analysis?session_id=` |
| A-37-35 | 全量 pytest | 全部通过（基线不下降；受路由迁移影响的 4 个既有测试文件按 §8.2 更新后通过） |
| A-37-36 | 真机验收（qwen 真实模型可选） | 按指引手册新流程走通：新建 → 重命名 → 上传 → 查看批次/最近评论 → 分析工作台选场次 → 生成主题 → 多轮问答折叠 → 多场对比切换导航；记录到 `docs/progress.md` |

---

## 8. TDD 测试设计（先红后绿）

原则：先写测试 → 运行确认按预期失败（红）→ 写实现 → 运行通过（绿）→ 记录真实结果。禁止「测试文件已生成」代替「测试已通过」。测试全部使用 `tmp_path` 隔离数据库与 `FakeModelGateway`，不触发真实模型与真实采集。

### 8.1 新增测试文件与用例清单

建议新增两个集成测试文件（真实 `create_app` + `TestClient`）：

**`tests/integration/test_web_ia_navigation.py`**

| 用例编号 | 类型 | 场景 | 断言要点 | 先红原因 |
|---|---|---|---|---|
| IT-37-NAV-01 | 集成 | 四个页面顶栏 | `/`、`/analysis`、`/compare`、`/s/{sid}/video-import` 响应均含三个 `nav-tab` 文本，且顺序正确；`/compare` 不含 `sessions[0]` 语义链接（href 精确等于 `/analysis`） | 现状 `/compare` 仅两项、`/analysis` 不存在 |
| IT-37-NAV-02 | 集成 | active 高亮 | 各页仅一个 `nav-tab active`，文本符合 §2.1 表 | 现状不一致 |
| IT-37-NAV-03 | 集成 | 旧路由兼容 | `GET /sessions/{sid}` → 302 且 `Location` 含 `/?session_id={sid}`；`GET /?session_id={sid}&run_id={run_id}` → 302 到 `/analysis?...`；不存在的 sid → 404 | 现状 `/sessions/{sid}` 200 旧详情页 |
| IT-37-NAV-04 | 集成 | 视频导入页链接 | 返回链接 `/?session_id=`；跳转脚本含 `/analysis?session_id=` | 现状为旧路径 |
| IT-37-NAV-05 | 集成 | 首页不出现已迁走模块 | `/` 选中场次 HTML 不含 `id="action-items-panel"`、`id="share-panel"`、`id="qa-panel"`、`id="themes-area"`、热词区块 | 现状详情页含全部 |
| IT-37-NAV-06 | 集成 | 分析页含全部迁入模块 | `/analysis?session_id={sid}` 含 `id="qa-panel"`、`id="action-items-panel"`、`id="share-panel"`、热词/情绪区块、`id="keywords"` 或关键词面板标记 | 现状分析页无热词/分享/行动项 |

**`tests/integration/test_web_data_and_workbench.py`**

| 用例编号 | 类型 | 场景 | 断言要点 | 先红原因 |
|---|---|---|---|---|
| IT-37-HOME-01 | 集成 | 空库首页 | `/` 200；含空态文案、「新建场次」表单字段 `name`/`platform`/`room_id`/`alias`；无数据源区 | 现状 `/` 是分析页 |
| IT-37-HOME-02 | 集成 | 首页列表与默认选中 | 建 2 个场次（不同 updated_at）→ `/` 默认选中最近更新者；列表含两者名称；页面含 `session_id` 与评论数/批次数 | 现状无列表 |
| IT-37-HOME-03 | 集成 | 新建场次接口 + 前端表单闭环 | 页面表单存在且提交 POST `/api/v1/sessions`（带令牌）→ 201；用新 sid 访问 `/?session_id=` 200 | 现状无表单 |
| IT-37-HOME-04 | 集成 | 重命名（API + 页面入口） | `/` 含重命名表单/PATCH 调用；PATCH 后重新 GET `/` 显示新名称且 sid 不变；空名 400、403 无令牌、404 不存在 | 现状无入口 |
| IT-37-HOME-05 | 集成 | 上传表单存在与指纹 | `/` 含 `enctype="multipart/form-data"`、`accept=".csv,.xlsx,.json"`、action/fetch 目标含 `/api/v1/sessions/{sid}/imports`、`id="upload-result"`、必要字段说明文案（10 MB / 50,000 行 / room_id / content / recv_at） | 现状无上传表单 |
| IT-37-HOME-06 | 集成 | 上传后横幅与数据刷新 | 先 POST 导入合法 CSV（2 行）→ `GET /?session_id={sid}&uploaded={batch_id}` 含「导入完成」「接受 2」；评论概览含 2；批次历史含 `csv_upload` 中文标签与文件名；最近评论含评论内容 | 现状无首页 |
| IT-37-HOME-07 | 集成 | 失败批次横幅 | 导入解析失败文件（缺失列/空文件/不支持格式，选一种后端确定的失败样例）→ `uploaded=batch_id` 页面含「导入失败」与失败原因；批次历史含失败状态与原因 | 现状无 |
| IT-37-HOME-08 | 集成 | 未知 uploaded 参数 | `/?session_id={sid}&uploaded=imp_not_exist` → 200，无横幅，无 500 | 现状无 |
| IT-37-HOME-09 | 集成 | 评论概览分类与最近评论来源标签 | 上传批次后概览含上传批次数；最近评论行含来源中文标签（上传 CSV）与作者掩码/内容/时间 | 现状无 |
| IT-37-HOME-10 | 集成 | 数据页保留采集/雷达/全局概览 | `/` 含 `#collector-panel`、`#radar-panel`（或合规关闭提示）、`#global-overview`、`hx-get="/sessions/{sid}/collector"`、`/sessions/{sid}/radar` | 现状在旧详情页 |
| IT-37-HOME-11 | 集成 | 首页与旧路由 404/403 边界 | `/?session_id=not_exist` → 404 HTML 含「场次不存在」；无令牌 PATCH → 403；上传接口无令牌 → 403（既有边界回归） | 现状首页不校验 sid |
| IT-37-WB-01 | 集成 | 分析页无 session 默认最近场次 | 建 2 场次 → `GET /analysis` 200 含最近场次名与 sid；含 `<select` 且选项含两个场次 | 现状 `/` 写死 SessDemo |
| IT-37-WB-02 | 集成 | 分析页指定场次与切换 | `/analysis?session_id={older_sid}` 选中 older；切换控件 `onchange` 或表单目标指向 `/analysis?session_id=` | 现状无选择器 |
| IT-37-WB-03 | 集成 | 分析页未知场次 404 HTML | `/analysis?session_id=nope` → 404 含「场次不存在」与 `/#` 或首页链接文本「场次与数据」 | 现状 200 空壳 |
| IT-37-WB-04 | 集成 | 分析页空库空态 | 空库 `GET /analysis` 200 含空态文案与 `/?` 链接；不含 `id="qa-panel"`、`id="run-control"`、`id="share-card"` | 现状报错/空壳 |
| IT-37-WB-05 | 集成 | 分析页重命名入口 | 页面含 PATCH `/api/v1/sessions/{sid}` 调用与提交按钮；PATCH 后重新 GET 显示新名称 | 现状无 |
| IT-37-WB-06 | 集成 | 分析页迁入模块数据正确 | 给场次写入 hotwords/insight/action item/分享 → `/analysis?session_id={sid}` 含热词词条、情绪摘要、行动项标题、分享 URL 片段（或 HTMX 宿主 `#share-panel` 与片段端点带令牌返回 200） | 现状不在分析页 |
| IT-37-WB-07 | 集成 | SEC-004 提示仍在分析页 | 外部模型配置下 `/analysis` 含「数据外发」「仅分析所需最小文本」「egress_ack」「confirm(」且不含密钥；本地模式含「数据不出本机」 | 迁移后需锁定口径 |
| IT-37-WB-08 | 集成 | 提交主题分析跳转路径 | 页面脚本含 `/analysis?session_id=`（不再跳旧 `/?session_id=`） | 现状脚本为 `/` |
| IT-37-QA-01 | 集成 | 3 轮问答折叠 | 走 QA 提交流程 3 轮 → GET `/analysis?session_id={sid}`：存在 2 个 `<details` 折叠轮次，最新第 3 轮为展开 `div`；三个问题文本都在 HTML；摘要含「第 1 轮」「第 2 轮」与状态 | 现状全部展开、无 details |
| IT-37-QA-02 | 集成 | 未终态不折叠 | 提交瞬间（queued/running）返回的面板中，运行中轮次不在 `<details` 内且带 `qa-poll` | 现状无折叠实现 |
| IT-37-QA-03 | 集成 | 轮询片段独立渲染 | `GET /qa/runs/{run_id}` 返回含 `id="qa-run-{run_id}"` 的展开卡片，不含 `<details` | 同上 |
| IT-37-QA-04 | 集成 | 折叠轮次 XSS 转义 + 模板禁 `|safe` | 第 1 轮问题含 `<script>` → 页面含转义实体、不含原始脚本；`_qa_panel.html`/`_qa_turn.html` 源码不含 `\|safe` | 新增折叠需防回归 |
| IT-37-QA-05 | 集成 | 折叠保留轮次与关联 chip | 第 2 轮折叠摘要/正文仍含「已关联前文」chip 与「第 2 轮」；第 1 轮含「本轮为独立问答，不沿用前文」 | 防止折叠时删信息 |

**纯函数单元测试（可选，随实现抽取的辅助函数）** `tests/unit/test_ia_helpers.py`：

| 用例编号 | 场景 | 断言 |
|---|---|---|
| UT-37-HELP-01 | 批次来源中文映射 | 6 种已知类型映射正确；未知值原样返回 |
| UT-37-HELP-02 | 折叠判定函数（若抽为函数） | 旧轮终态折叠；最新轮不折叠；旧轮未终态不折叠 |
| UT-37-HELP-03 | 场次选择器显示名 | 有别名用别名，无别名截断 sid；空名回退 sid |

### 8.2 受影响现有测试（仅路径/搬迁调整，断言不弱化）

| 文件 | 位置 | 现状 | 调整 |
|---|---|---|---|
| `tests/integration/test_web_qa_panel.py` | L84、L112、L129 | `c.get(f"/?session_id={sid}")` 取分析页与问答面板 | 改为 `c.get(f"/analysis?session_id={sid}")`；其余断言原样保留（第 1/2 轮文本仍在 HTML，顺序断言仍成立） |
| `tests/integration/test_security_notices.py` | L52、L66、L82 | `TestClient(app).get("/")` 取分析页外发提示 | 改为 `.get("/analysis")`；三个断言组不变 |
| `tests/integration/test_action_items_api.py` | L285 | `c.get(f"/sessions/{sid}")` 期望行动项首屏 | 改为 `c.get(f"/analysis?session_id={sid}")`；表单/面板断言不变 |
| `tests/integration/test_video_import.py` | L176 | 断言页面含 `"/?session_id="` 作为分析入口 | 改为断言含 `"/analysis?session_id="`；L177 负向断言保留 |
| `tests/integration/test_web_write_token.py` | L38、L44、L55 | `/` 与 `/?session_id={sid}` 取页面令牌 | 无需改动（首页与分析页均注入同样的 `hx-headers` 令牌）；若首页模板改用 `data-token` 属性，需保持 `X-Session-Token` 正则仍匹配，建议沿用 `hx-headers` |
| `tests/integration/test_compare_web.py` | — | 对比页选场/结果/导出 | 无需改动；新增 IT-37-NAV-01/02 锁定顶栏三项 |

执行前先跑一次上述 4 个受影响文件确认红（路径未改前：`/analysis` 404、`/sessions/{sid}` 仍 200 旧页、视频导入页无 `/analysis?session_id=` 等），再实施改造。

### 8.3 回归与验收命令

```powershell
# 定向（先红后绿）
python -m pytest tests/integration/test_web_ia_navigation.py tests/integration/test_web_data_and_workbench.py -q
# 受影响既有测试
python -m pytest tests/integration/test_web_qa_panel.py tests/integration/test_security_notices.py tests/integration/test_action_items_api.py tests/integration/test_video_import.py tests/integration/test_web_write_token.py tests/integration/test_compare_web.py -q
# 全量回归
python -m pytest -q
```

真机验收使用 `backup/` 下既有验收脚本模板改造或新增 `backup/acceptance_dev37_20261219.py`（只读真实库或独立临时库，避免污染 `data/liveinsight.db`；真实模型调用为可选项并单独记录预算）。

---

## 9. 影响范围、依赖、风险与回滚

### 9.1 预计改动文件清单

| 文件 | 改动类型 | 说明 |
|---|---|---|
| `src/liveinsight/api/routes_analyses.py` | 修改 | `analysis_index` 路径 `/` → `/analysis`；增加场次解析（默认最近/404/空态）、场次列表、当前场次对象、热词/洞察/行动项/分享上下文、重命名所需 token 与 sid；`_qa_panel_context` 不变 |
| `src/liveinsight/api/routes_pages.py` | 修改 | 新增首页路由 `GET /`（场次列表含统计、当前场次数据源上下文、`uploaded` 横幅、最近评论）；`GET /sessions/{sid}` 改为 302 或 404；导出热词/洞察、行动项上下文复用函数；保留片段路由 |
| `src/liveinsight/web/templates/partials/_nav.html` | 新建 | 三项固定导航片段（接收 `active_nav`、`nav_session_id`） |
| `src/liveinsight/web/templates/sessions/data_home.html` | 新建（可由 `detail.html` 拆分重构） | 场次与数据页：列表/新建/重命名/上传/概览/批次/最近评论/采集/雷达/全局概览 |
| `src/liveinsight/web/templates/sessions/detail.html` | 删除或停用 | 旧详情页不再渲染（备份只写 `backup/`） |
| `src/liveinsight/web/templates/analysis/index.html` | 修改 | 导航片段、标题、场次选择器与重命名、`submitAndRun` 跳转、迁入热词/洞察/分享/行动项、折叠样式 |
| `src/liveinsight/web/templates/analysis/_qa_panel.html` | 修改 | 传入 `turn_collapsed` |
| `src/liveinsight/web/templates/analysis/_qa_turn.html` | 修改 | 折叠/展开双形态（`<details>` 与 `<div>`） |
| `src/liveinsight/web/templates/compare/index.html` | 修改 | 顶栏三项固定链接 |
| `src/liveinsight/web/templates/sessions/video_import.html` | 修改 | 顶栏三项、返回链接、成功跳转 |
| `tests/integration/test_web_ia_navigation.py` | 新建 | §8.1 |
| `tests/integration/test_web_data_and_workbench.py` | 新建 | §8.1 |
| `tests/unit/test_ia_helpers.py` | 新建（可选） | §8.1 纯函数 |
| 4 个受影响既有测试文件 | 修改 | §8.2 |
| `docs/04-UX-design.md` | 更新 | 信息架构与页面流章节补充 DEV-37 |
| `docs/指引手册.md` | 更新 | 浏览器操作路径改为新 IA（新建/重命名/上传/选场/折叠/对比导航） |
| `docs/progress.md` | 追加 | DEV-37 执行与验收记录（含真实测试结果） |
| `docs/decision-log.md` | 追加 | 决策：首屏改为数据管理中心；路由 `/analysis`；旧路由 302；QA 折叠方案 |
| `backup/` | 备份 | 改造前备份旧模板（如 `backup/ui-dev37-20261219/templates/`） |

明确不改：`src/liveinsight/adapters/**`（除确需新增只读查询方法时可加，须说明理由并配单测）、`src/liveinsight/domain/**`、`prompts/**`、`migrations/**`、`/api/v1/**` 契约、`partials/_theme.css` 主题色（只允许追加少量新类）。

### 9.2 依赖事项

| 依赖 | 状态 | 说明 |
|---|---|---|
| 现有 sessions/imports API | 已就绪 | 新建/重命名/上传直接复用，无需改动后端契约 |
| 现有 HTMX 片段路由（collector/radar/share/action-items/overview） | 已就绪 | 仅复用 |
| SEC-004 提示口径 | 已就绪 | 随分析页迁移，测试改访问路径 |
| 设计规范（白底、浅灰、蓝主色、无符号） | 已就绪 | 新页面沿用 `_theme.css` |
| 真实模型（qwen3.8-flash） | 可选 | 真机可选验证；自动化测试全用 Fake |

### 9.3 风险与对策

| 风险 | 概率 | 影响 | 对策 |
|---|---|---|---|
| 路由迁移漏改引用导致 404 | 中 | 中 | 全局搜索 `/?session_id=`、`/sessions/` 逐处复核（§2.9 第 5 条）；`test_web_ia_navigation` 覆盖 |
| 迁移模块后上下文缺失（模板变量名不一致） | 中 | 中 | 抽出复用上下文函数；分析页测试用真实数据断言热词/洞察/行动项/分享片段渲染 |
| 折叠实现破坏既有 QA 轮询测试 | 中 | 中 | 轮询片段默认展开；未终态永不折叠；保留轮询属性；跑 `test_web_qa_panel.py` 与新增 QA 用例 |
| JS 拼接用户数据引发 XSS | 低 | 高 | 只用 `textContent`；模板自动转义；禁用 `|safe`；新增 XSS 回归用例 |
| 首页 N+1 查询（每个场次查评论数/批次数） | 中 | 低（场次数十级） | 限制列表 `limit=50`；可接受；若真机明显慢，后续加聚合查询（本轮不做） |
| 上传大文件阻塞请求 | 低 | 中 | 沿用现有 10 MB / 50,000 行限制与同步处理；不新增限制 |
| 真实数据库被测试污染 | 低 | 高 | 测试全部 `tmp_path`；真机验收脚本用临时库或只读路径；不在真实库自动建场次 |

### 9.4 回滚方案

- 纯代码与模板改动，零 schema / 零提示词 / 零 API 契约变化；`git` 未授权前改动均在 working tree，可按文件恢复；旧模板备份在 `backup/ui-dev37-20261219/`。
- 若上线后发现严重问题：恢复旧 `routes_pages.py`、`routes_analyses.py`、`analysis/index.html`、`compare/index.html`、`video_import.html`、旧 `detail.html` 即可回到改动前状态；已入库的场次/评论/批次不受影响。

---

## 10. 预算与执行顺序（不含时间承诺，仅顺序与范围）

| 顺序 | 步骤 | 产出/验收 |
|---|---|---|
| 1 | 规格评审（本文档） | 产品负责人确认 §11 待确认问题 |
| 2 | 备份旧模板到 `backup/ui-dev37-20261219/` | 备份存在、可回滚 |
| 3 | 写新测试（§8.1）+ 调整受影响测试路径（§8.2），先跑确认红 | 失败原因与「未实现」对应，记录真实输出 |
| 4 | 抽公共上下文函数 + 导航片段 | 现有片段路由测试仍绿 |
| 5 | 实现 `/` 场次与数据（列表/新建/重命名/上传/批次/最近评论/保留采集雷达） | IT-37-HOME-01~11 绿 |
| 6 | 实现 `/analysis` 迁移（选择器/重命名/迁入模块/路由兼容） | IT-37-WB-01~08、IT-37-NAV-01~06 绿 |
| 7 | 实现问答折叠 | IT-37-QA-01~05 绿 |
| 8 | 修复 `/compare` 顶栏 + 视频导入页链接 + 302 兼容 | IT-37-NAV-01~04 绿 |
| 9 | 全量回归 + 真机走查（可选真实模型） | A-37-35、A-37-36；结果写入 `docs/progress.md` |
| 10 | 更新 `docs/04-UX-design.md`、`docs/指引手册.md`、`docs/decision-log.md` | 文档与实现一致 |

零模型调用预算；真机真实模型验证如执行，按既有单次分析成本另行记录。

---

## 11. 尚待产品负责人确认的关键问题

| 编号 | 问题 | 选项 | 建议 |
|---|---|---|---|
| Q1 | 数据页路由形态：把 `/` 直接做成「场次与数据」（含场次列表 + 当前场次数据源区，`/sessions/{sid}` 302 到 `/?session_id=`） | A) 单页方案（推荐）<br>B) `/` 只放场次列表，数据源区仍在 `/sessions/{sid}` 独立成页 | 建议 A：与「把上传页面放第一个、统一管理」一致，少维护一套模板 |
| Q2 | 分析工作台新路径用 `/analysis` | A) `/analysis`（推荐）<br>B) 保留 `/` 通过参数区分两种页面 | 建议 A：路径语义清晰、旧链接用 302 兜底 |
| Q3 | 外发/本地安全提示（SEC-004）归属 | A) 只留在分析工作台 `/analysis`，首页不放（推荐）<br>B) 首页与分析台都放 | 建议 A：只有分析台会调用模型外发数据；测试同步改访问路径 |
| Q4 | 本轮是否加录屏导入入口到数据页 | A) 不加（推荐，另立项解决令牌携带方式）<br>B) 加一个说明文字 + 需要令牌的跳转方案 | 建议 A：直接链接触发 403，体验反而更差 |

**大白话说明**：上面四个问题都是实现方式的小选择。第一个问「上传和场次都放在首页，还是分两个页面」，我建议都放首页更省事；第二个问「分析工作台换个清晰网址行不行」，我建议换；第三个问「数据会发给外部模型的提醒放哪」，我建议只放在真正会发数据的分析页；第四个问「视频转评论的入口要不要顺手加到首页」，我建议这轮先不加，因为它需要登录口令，浏览器直接点会报错，单独想办法更稳妥。

---

## 12. 本轮明确不做的范围（回顾）

| 事项 | 本轮状态 | 重启条件 |
|---|---|---|
| 首页录屏导入入口 | 不做 | 单独任务设计令牌携带方式 |
| 删除场次界面 | 不做 | DEV-18 级联删除 |
| 上传预览两段式 | 不做 | 用户需要 |
| 新文件格式 | 不做 | 有真实样本 |
| 对比导出幂等缓存修复 | 不做 | 独立事项 |
| 真实采集合规开关调整 | 不做 | 产品负责人决策 |
| 提示词/模型效果优化 | 不做（零模型调用） | 无 |
| 数据库 schema/迁移 | 不做 | 无 |
| 分享只读页纳入主导航 | 不做 | 无 |
| 场次列表分页/搜索/删除 | 不做 | 场次数量明显增长 |

---

## 13. 成功判定（验收清单汇总）

| # | 验收项 | 结果 |
|---|---|---|
| 1 | 顶栏四页统一三项，且高亮/链接正确（A-37-01~04、30、34） | 通过（自动化） |
| 2 | `/` 场次与数据：列表、新建、重命名、上传、横幅、批次、最近评论、采集/雷达/全局概览（A-37-05~18） | 通过（自动化） |
| 3 | `/analysis`：选择器、重命名、默认最近、404/空态、迁入分享/行动项/热词/洞察（A-37-19~24） | 通过（自动化） |
| 4 | 问答折叠：旧轮折叠、最新轮/未终态展开、轮询片段、XSS 与文案保留（A-37-25~29） | 通过（自动化） |
| 5 | 旧路由 302 与视频导入页链接更新（A-37-31~34） | 通过（自动化） |
| 6 | 新增测试先红后绿并保留真实运行记录；受影响既有测试按 §8.2 更新后通过（A-37-35） | 通过（先红 28 failed/3 passed；修复后 QA 全量 1500 passed） |
| 7 | 真机走查通过并记录到 `docs/progress.md`（A-37-36，真实模型可选） | 部分：Playwright+Edge（Fake 网关+临时库）26 项通过；真实模型人工走查未执行（可选） |
| 8 | 文档同步：`04-UX-design.md`、`指引手册.md`、`progress.md`、`decision-log.md` | 通过（2026-12-19 已同步） |

> 验收补记（2026-12-19）：独立 QA 发现并修复两项高优先级缺陷（HTMX 容器 `outerHTML` 丢 id/轮询、分享按钮返回 JSON 直接渲染），修复后全量 1500 passed；A-37-10 规格文字“400”与现有输入层实际返回 422 存在口径偏差，保留既有 API 契约。DEV-37 功能验收通过，但候选工作树同时包含 PERF-OPT AI 变更且未通过 AI Evals 准确性门禁，整体交付结论为暂不发布（见 `docs/progress.md`、`docs/09-evaluation-report.md` §12）。

---

## 附录 A：术语大白话解释

| 术语 | 大白话 |
|---|---|
| IA（信息架构） | 整个网站「有哪些页面、每个页面放什么、页面之间怎么跳」的总体安排 |
| 首屏 / 首页（`/`） | 浏览器打开站点地址后看到的第一个页面 |
| 路由（Route） | 网址路径和后台处理函数的一一对应关系，比如 `/analysis` 对应分析工作台 |
| 302 重定向 | 老网址还能用，但会自动把你带到新网址，旧书签不失效 |
| 场次（Session） | 一场直播对应的一份数据集合（评论、批次、分析都在它名下） |
| 导入批次（Import Batch） | 每上传一次文件或每次采集，就留一条「这批数据是哪来的、进了多少、拒了多少」的记录 |
| HTMX | 让网页局部刷新的一段前端小工具：点按钮只换某一块内容，不用整页重建 |
| 折叠（`<details>`） | 浏览器自带的「点一下展开、再点一下收起」容器，不需要额外脚本 |
| SpecDD / TDD | 先把「要做成什么样」写成可评审的规格再动手；先把「怎么算做对」写成测试，测试先失败、再写代码让它通过 |
| 令牌（X-Session-Token） | 应用启动时生成的一次性口令，浏览器做写操作（新建、改名、上传、分析）时必须带上，防止别人从别的网页偷偷调用 |
| 幂等 / 去重（dedup） | 同一个文件传两次不会把评论翻倍，重复部分会被识别出来并计数 |
