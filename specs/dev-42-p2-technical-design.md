# DEV-42 P2 轮增量技术方案（实现前评审版）

> 对应需求规格：[dev-42-p2-session-clarity-collection-room-and-cleanup-round.md](file:///E:/AI/AI-Portfolio/LiveInsight/specs/dev-42-p2-session-clarity-collection-room-and-cleanup-round.md)（Q1–Q10 已于 2026-12-20 全部按建议确认）。
> 对应验收：DEV-42 规格 §7.2 A-42-01～A-42-36。
> 状态：**已实现并完成验证（2026-12-20）：自动化回归最终 1785 passed（含独立 QA 回归用例；修复 PATCH `platform` 超范围落库）、Fake 走查 10/10 PASS、T7 白名单 24 场清理执行退出 0（备份/审计/报告齐全）、清理后性能最终复测全部页面低于原始基线**。本文件不改业务代码、不删数据、不调用模型。
> 架构原则：沿用现有 FastAPI + Jinja2/HTMX + SQLAlchemy Core + SQLite 分层（domain 纯规则 / application 编排 / adapters 基础设施 / api 路由 / web 模板），不引入新框架、新依赖、新表；优先复用 `sessions.room_id`、`PATCH /api/v1/sessions/{sid}`、`CollectionAppService.start_collection(room_id)` 与 `DataManagementService`。

---

## 1. 已确认方案摘要（Q1–Q10）

| 决策 | 确认结果 | 技术落地方式 |
|---|---|---|
| Q1 | 就地说明卡 + 字段提示 + 空数据引导 | 仅模板文案与上下文布尔值，无弹窗/无 JS 依赖 |
| Q2 | 新建后停留在 `/?session_id=新&created=1` 并显示回执与「去数据与评论」 | `/` 新增可选查询参数 `created`，JS 创建成功后拼 `&created=1`；不写库 |
| Q3 | 规范化后保存到 `sessions.room_id`（零 schema） | 复用字段；支持平台下纯数字/地址规范化；保存前提示双重用途 |
| Q4 | 保持池 `auto` 旧语义，页面诚实显示真实/演示模式 | 不改 `CollectorPool` 解析；读取 `pool.provider` 展示；Fake 按钮/标题标注演示 |
| Q5 | 仅 https + 官方直播域名白名单 + 纯数字 | `live.bilibili.com` / `live.douyin.com` / `live.kuaishou.com`；拒绝 http/内网/其他域名/非常规端口/userinfo |
| Q6 | 不支持平台禁用开始并引导上传，API 400 | `custom`（及非三平台）在页面不显示开始；API 返回 `COLLECTOR_PLATFORM_UNSUPPORTED` |
| Q7 | 保存复用 PATCH；start 可选 `room_url`（表单/查询），响应不变 | 新 JS fetch 调 PATCH/start；旧调用不传 `room_url` 仍可用 |
| Q8 | 清理脚本默认 dry-run + 显式 manifest + 强制备份 + 复用 `DataManagementService`；先出候选清单再确认执行 | 新脚本 `scripts/cleanup_test_sessions.py`；本轮实现阶段不自动删库 |
| Q9 | 单场失败继续剩余白名单并报告，退出码非 0 | 逐场 `try/except` 汇总，报告成功/失败 |
| Q10 | 采集卡只显示当前场次平台，不显示全局 `collector_platform` | `/data` 上下文以 `session.platform_label` 为准 |

**一个需要确认的实现细节（D-42-1，见 §7）**：`PATCH /api/v1/sessions/{sid}` 原本对 `room_id` 不做语义校验。为了满足 A-42-17「保存或启动非法地址都要求服务端报 `COLLECTOR_ROOM_URL_INVALID`」且不改 API 字段，建议在 PATCH 更新 `room_id` 时：**仅当值“像直播间地址”（含 `://`、`javascript:`/`file:` 等协议前缀，或纯数字）且场次平台为 bilibili/douyin/kuaishou 时**，复用同一纯函数校验并规范化；普通房间标签（如 `room_real_live`、`ROOM-EVD`）保持原样。若你希望 PATCH 完全不改，则保存按钮只能前端校验（无法满足 A-42-17 服务端验收），需另加页面端点。建议按前者执行。

---

## 2. 现有实现定位与可复用能力

### 2.1 功能/页面/模块/关键文件定位

| 需求 | 现有实现（位置） | 现有限制/缺口 | 可复用能力 |
|---|---|---|---|
| 场次新建与列表 | `api/routes_pages.py` `data_home_page`（L325-L391）；`web/templates/sessions/manage.html`（L82-L178）；JS `createSession`（L191-L221） | 无“场次是什么”说明；`room_id` 仅一句对比提示；创建后跳 `/?session_id=` 无回执 | 现有 `POST /api/v1/sessions`、列表/筛选/选中保持、`resolve_session` |
| `/data` 数据页 | `routes_pages.py` `data_comments_page`（L394-L471）；`data_home.html`（L147-L289、L191-L221 采集卡、L295-L361 JS） | 采集卡只显示全局平台/全局地址；没有输入框；当前场次无数据无引导 | 现有页面上下文（session、platform_label、room_id、total_comments、batch_count、active_collector）、JS fetch + token 模式 |
| 采集面板片段 | `routes_pages.py` `collector_panel_fragment`（L504-L524）+ `_collector_for_session`（L111-L125）；`_collector_panel.html` | 片段用假对象 `type("S", ...)` 只有 session_id，拿不到场次平台/地址；仅当全局地址非空显示开始按钮；活动状态缺地址/模式 | HTMX `hx-get` 轮询框架、停止/开始表单结构、现有 `gate_enabled` 语义 |
| 采集器池/模式 | `adapters/collector/pool.py`：`Provider` 属性（L66、L71-L88）、`start_collect`（L124-L130）、`PlaywrightCollector._resolve_room_url`（L467-L480，已支持完整 URL/纯数字按平台拼 URL） | 页面没展示模式；`ALLOWED_PLATFORMS` 含 `web` 但业务场次只允许 bilibili/douyin/kuaishou/custom | **无需改池**：读取 `pool.provider` 值 `fake`/`playwright`；`start_collect(collector, real_room_url)` 已按次传地址 |
| 采集应用服务 | `application/collection.py`：`CollectionState`（L41-L52）、`start_collection`（L93-L180）、`stop_collection`、`status_collection`、`pool_overview` | 无地址校验/优先级；仅用 `room_id or session.room_id or session_id`；`session.update` 失败被 `except: pass` 吞掉；构造器未拿全局地址配置 | 已有 session/batch/comment/gap 仓储注入、状态锁、`_active`、批次创建/失败清理、`import_batches` 流程；`app.py` L152-L163 已装配并挂 `app.state.collection_app/collector_pool` |
| 采集启动 API | `api/routes_collection.py` `POST /{session_id}/start`（L66-L86） | 不读取任何输入；只捕 `PermissionError/ValueError` | 统一 `AppError` 错误结构与 `_check_gate`；响应 3 字段保持不变 |
| 场次 PATCH | `api/routes_sessions.py`（L140-L165）+ `application/sessions.py` `update`（L131-L150）+ `domain/session_rules.py`（`UPDATE_ALLOWED_FIELDS` 含 `room_id`） | 不校验 `room_id` 语义 | 现有 PATCH 闭环、400/404/403 错误映射、别名/重命名逻辑 |
| 测试数据清理 | `application/data_management.py`：`preview_delete`（L128-L176）、`execute_delete`（L307-L398）、`_delete_database_for_session`（L402-L534）；`app.py` L415-L441 构造注入；`scripts/` 已有运维脚本风格 | 无批量脚本/白名单/备份；`preview_delete(scope=session)` 仅统计 9 张原主链表，而实际删除还包含 action_items/hotwords/recording_gaps/session_insights/radar_snapshots 与 compare 孤儿链 | **直接复用** `DataManagementService.preview_delete(scope="session")` 与 `execute_delete(scope="session", confirm=True)`：单事务级联、审计 `deletion_audits`、报告文件删除、SEC-007 保留声明；`SqlDeletionAuditRepository.list_all_raw` 可查审计 |
| 数据库与配置 | `config.py` L83-L103：`allow_real_collection`、`collector_room_url`、`collector_platform`、`collector_provider`；当前本地 `.env` 实测 gate=true、provider=playwright、全局地址已设置 | 全局地址仅兜底 | 设置对象继续传入路由/构造器；无需新增配置项 |
| 页面帮助函数 | `api/session_view_helpers.py` 已有纯函数风格；模板禁用 `\|safe`（有专门测试） | — | 新增领域纯函数模块与现有风格一致，便于单测 |

### 2.2 测试现有约束（实现时必须兼容）

- `tests/integration/test_web_session_data_split.py`：`/` 不得含上传/采集/雷达；`/data` 必须含 `id="collector-panel"`、`真实采集`、`实时雷达` 等；最近评论不重复列在采集面板；模板不得含 `|safe`。
- `tests/integration/test_web_data_and_workbench.py`：`/` 保留 `name="room_id"` 等字段；`/data` 合规关闭时必须保留“真实采集功能未启用”字样；`/` 不承载采集面板。
- `tests/integration/test_web_ia_navigation.py`：HTMX 目标 `#collector-panel`、`hx-swap="innerHTML"` 不得改为 `outerHTML`；片段自指向不能 `outerHTML`；合规开启时页面仍可用。
- `tests/integration/test_collection_api.py`：gate off 403/404 语义、gate on 用 Fake 池（无全局地址、session 无 `room_id`、platform=`web`）启动 201、start/stop 流程，必须保留兼容。
- `tests/integration/test_collection_e2e.py`：Fake 池（`MagicMock settings` 无全局地址、session platform=`douyin`、无 `room_id`）多次 `start_collection(sid)` 必须仍可启动。
- `tests/unit/test_collector_pool.py`：`auto` 模式判定规则断言（gate off、gate on + 全局 URL、显式 fake/playwright），Q4 决定不改池，因此这些测试原样通过。
- `tests/integration/test_delete*.py`、`test_security_notices.py`：删除服务行为与保留声明不得改。
- 当前基线（本轮只读实测）：上述采集/页面/删除相关 9 个测试文件 **110 passed in 71.08s**；开发库只读统计 `sessions=29, comments=15302, import_batches=233, runs=257, snapshots=240, deletion_audits=0`。

---

## 3. 增量技术方案

### 3.1 分层设计（不引入新技术）

```text
domain/collection_target.py（新增，纯函数，无框架依赖）
  supports_real_collection(platform)
  normalize_room_target(platform, raw) -> str
  resolve_room_target(platform, explicit, session_room_id, global_default) -> (url|None, source)
  normalize_room_if_address_like(platform, raw) -> str   # PATCH 保存用：非地址形态标签原样返回
  CollectionTargetError(code, message, field)

application/collection.py（修改，编排）
  CollectionAppService.__init__(..., default_room_url: str = "")
  .collector_mode / .collector_mode_value  # 只读读取 pool.provider
  start_collection(session_id, room_id=None, room_url=None)
    合规 → 场次存在 → 平台/模式判定 → resolve_room_target → 需要时保存 session.room_id/started_at → 批次/状态/启动

api/routes_collection.py（修改，薄路由）
  POST /{session_id}/start 读取可选 room_url（表单 > 查询），映射 CollectionTargetError→400 统一错误
  响应保持 {collector_id, batch_id, session_id}

api/routes_pages.py（修改，只读上下文）
  / 增加 created 参数与 show_created_banner
  /data 与 /sessions/{sid}/collector 共用 _collector_panel_context(request, session)
  _collector_for_session 增加 room_url、mode 展示字段（容错 getattr）

web/templates/sessions/{manage.html, data_home.html, _collector_panel.html}（修改）
  说明卡/回执/零数据引导/采集地址表单/模式徽标/演示警示/JS save+start

api/routes_sessions.py（小改，PATCH room_id 地址形态校验）
  仅在 room_id 为地址形态且平台支持时复用 normalize_room_if_address_like，其余不变

scripts/cleanup_test_sessions.py（新增，一次性运维脚本）
  只读候选清单 / manifest 校验 / dry-run / 强制备份 / 逐场调用 DataManagementService / 全表复核 / 报告
```

**为什么不新建服务/框架/表**：本轮三个需求分别是展示文案、已有采集启动链路上的地址规则、一次性运维数据治理，均可在现有模块边界内解决；新增 schema 列会带来迁移与兼容成本（Q3 已否决），把清理做成 API/页面会增加误删面（规格非目标）。

### 3.2 状态与用户流程

#### 3.2.1 场次新建流程（Q1/Q2）

1. `/` 新建表单上方常驻说明卡（固定文案见规格 §2.1.1）；`room_id` 字段标签改「房间 ID / 直播间地址（选填）」并加双重用途提示。
2. 提交仍由现有 JS `createSession` 调 `POST /api/v1/sessions`；成功后跳转 `/` 改为：
   `/?session_id=<sid>&created=1`。
3. `data_home_page` 增加查询参数 `created: str | None = None`，上下文 `show_created_banner = (created == "1" and current is not None)`。当前场次已在函数内解析，**不新增查询**。
4. 模板在二级页签下方渲染回执：
   - 文案：`新场次已创建：这是一个空场次。下一步请到「数据与评论」上传评论文件或开启真实采集。`
   - 按钮「去数据与评论」`href="/data?session_id=<sid>"`；「知道了」`href="/?session_id=<sid>"`（去掉 `created`）。
5. `/data` 当前场次 `total_comments == 0 and batch_count == 0` 时显示零数据引导卡；已有评论或批次不显示（无需额外查询，已有变量可判定）。

#### 3.2.2 `/data` 采集卡状态机

| 状态 | 条件 | 页面渲染 | 可用操作 |
|---|---|---|---|
| S1 合规关闭 | `gate_enabled=False` | 保留“合规开关未开启/真实采集功能未启用”提示；只读展示场次平台、采集器模式、目标地址来源（场次/全局/未设置）；**不渲染输入框与保存/开始按钮** | 仅查看 |
| S2 合规开 + 平台不支持 | `gate_enabled=True` 且 `not supports_real_collection(platform)`（如 `custom`） | 显示“当前场次平台为「自定义」，真实采集暂不支持该平台；请使用上方「上传评论文件」导入评论。”；可保留只读/可保存房间标识输入框（仅保存，不启动） | 保存房间标识（不做官方域名校验）；上传文件 |
| S3 合规开 + 平台支持 + 未采集 | 平台 ∈ bilibili/douyin/kuaishou 且无 active | 显示模式徽标（真实/演示）、当前场次平台、地址来源；地址输入框（预填场次已保存地址；空时提示全局默认）；「保存地址」+ 开始按钮（真实文案「开始采集」，演示文案「开始演示采集」）；错误提示区 | 保存地址 → PATCH 成功后 `location.reload()`；开始采集 → JS fetch POST start，成功 reload，失败就地显示中文错误 |
| S4 采集中 | `active_collector` 非空 | 保留采集器 id/状态/评论产出/空档/停止按钮 + `最新评论见下方「最近评论」`；新增 `目标地址` 与 `模式`；**不渲染开始表单**（避免重复启动） | 停止采集（现有 HTMX 表单保留） |
| S5 无当前场次 | 空库 `/data` | 保持既有“还没有场次”空态 + 跳 `/` 按钮 | 新建场次 |

**表单提交实现（避免 HTMX 对 JSON 400 不换 DOM 的问题）**：
- `data_home.html` 中 `<div id="collector-panel" hx-get="/sessions/{sid}/collector" hx-trigger="load[,...]" hx-target="#collector-panel" hx-swap="innerHTML">` 结构保留；首次渲染与片段渲染都 include `_collector_panel.html`，避免首屏/刷新不一致。
- 输入框、保存按钮与开始按钮的提交逻辑改用页面已有风格的 JS `fetch`（与 `uploadFile`/`renameSession` 一致），不使用 `hx-post` 接收 JSON：
  - 新增 `saveCollectorRoom()`：非空校验 → `PATCH /api/v1/sessions/{sid}`，头 `X-Session-Token`，`{"room_id": 输入值}` → 200 后 `window.location.reload()`；400/403/404/网络异常写入 `#collector-error`（优先 `data.message`）。
  - 新增 `startCollection()`：`POST /api/v1/collections/{sid}/start`，头 `X-Session-Token`，body 用 `URLSearchParams({room_url: 输入值})` + `Content-Type: application/x-www-form-urlencoded`（空输入也发送空串，由服务端按优先级回退）→ 201 后 `window.location.reload()`（或 `htmx.ajax` 局部刷新；选 reload 最简单且能让批次/轮询状态同步）；失败把 `data.message` 写到 `#collector-error`。
  - 保留现有停止表单 HTMX（`hx-post .../stop` + `hx-target="#collector-panel"`），不改其契约与测试断言；如实现时发现 HTMX stop 的 JSON 响应导致面板显示 JSON，可同步用 JS `stopCollection()` reload，但需保留 `停止采集` 文本与 `hx-target="#collector-panel"` 兼容测试（建议本轮只改新按钮，停采沿用既有行为并人工走查确认）。
- 停止后页面刷新/片段重新渲染进入 S3，地址输入框回显已保存地址（A-42 `回显`）。

#### 3.2.3 地址解析与优先级（服务端唯一事实来源）

```text
resolve_room_target(platform, explicit_input, session.room_id, settings.collector_room_url):
  1. explicit_input（表单/查询/旧 room_id 参数，strip 后非空）优先
  2. session.room_id（strip 非空）
  3. default_room_url（构造器传入 settings.collector_room_url，strip 非空）
  4. 都空 → (None, "missing")
  只要某级非空：立即 normalize_room_target(platform, value)；非法即抛错，不回退到更低优先级
```

- 校验规则（纯函数 `normalize_room_target`）：
  - 去首尾空白；空 → `ROOM_URL_REQUIRED`。
  - 纯数字（`^\d{1,20}$`）→ 按场次平台：
    - bilibili → `https://live.bilibili.com/{id}`
    - douyin → `https://live.douyin.com/{id}`
    - kuaishou → `https://live.kuaishou.com/u/{id}`
    - 其它平台 → `COLLECTOR_PLATFORM_UNSUPPORTED`
  - 否则按 URL 解析：
    - 原始长度 ≤ 500；必须 `https://`（`http://` 拒绝）；
    - 标准库 `urllib.parse.urlsplit`；scheme 必须 `https`；必须 hostname；禁止 `username/password`；端口仅允许缺省或 443；禁止空白/控制字符；丢弃 query/fragment（防止带 token 参数落库），保留 path；host 转小写后必须精确等于平台白名单域名（bilibili: `live.bilibili.com`；douyin: `live.douyin.com`；kuaishou: `live.kuaishou.com`）；`https://127.0.0.1/...`、`.local`、内网 IP 等自然被白名单拒绝。
    - 规范化输出：`https://{host}{path}`（path 为空输出 `/`；保留原始 path 大小写；不额外补尾斜杠）。例：`https://live.bilibili.com/22637261?from=x` → `https://live.bilibili.com/22637261`。
  - 其他字符串 → `COLLECTOR_ROOM_URL_INVALID`，message 中文且不回显原始输入内容，例：`直播间地址仅支持 B站/抖音/快手官方直播域名（https）或纯数字房间号`。
- `normalize_room_if_address_like(platform, raw)`（PATCH 保存用，D-42-1）：
  - `raw` 若命中“地址形态”判定（含 `://`，或前缀匹配 `javascript:` / `file:` / `data:` / `ftp:` 等 scheme 形式，或纯数字），且 `supports_real_collection(platform)` → 调 `normalize_room_target(platform, raw)` 返回规范化值；非法抛同一 `CollectionTargetError`。
  - 否则原样返回（兼容历史房间标签/对比分组键，如 `room_real_live`、`ROOM-EVD`）。
  - 平台不支持（如 custom）→ 原样返回，只由 PATCH 原有长度/类型约束处理。

#### 3.2.4 `CollectionAppService.start_collection` 规则细化

签名保持兼容：`start_collection(self, session_id: str, room_id: str | None = None, room_url: str | None = None)`。
构造函数新增可选 `default_room_url: str = ""`；`app.py` 装配时传 `settings.collector_room_url`。旧测试不传该参数时默认空串。

处理顺序（保证失败不产生副作用）：

1. `if not self._allow: raise PermissionError(...)`（403 不变）。
2. `session = self._session.get(session_id)`；None → `ValueError("SESSION_NOT_FOUND: ...")`（404 不变）。
3. 取 `mode = self.collector_mode`（`"playwright"` | `"fake"`，来自 `getattr(pool, "provider", "")` 归一化：`PoolProvider.PLAYWRIGHT`→`"playwright"`，其余→`"fake"`）。
4. 合并本次显式输入：`explicit = (room_url if room_url and room_url.strip() else room_id)`（`room_url` 优先；空串视为未填）。
5. 平台/模式兼容判断（保留旧测试）：
   - `supported = supports_real_collection(session.platform)`
   - 若不支持：
     - 当 `mode == "playwright"` 或 `explicit` 非空或 `session.room_id` 非空或 `default_room_url` 非空 → `raise CollectionTargetError("COLLECTOR_PLATFORM_UNSUPPORTED", "当前场次平台不支持真实采集，请改用上传评论文件")`（路由 400）；
     - 否则（demo Fake、无任何地址、旧 `platform="web"` 测试场景）→ 继续旧路径，`effective_url` 用旧回退 `session_id`，不导航真实地址。
6. 支持平台：
   - `effective_url, source = resolve_room_target(session.platform, explicit, session.room_id, self._default_room_url)`
   - 若 `effective_url is None`：
     - `mode == "playwright"` → `raise CollectionTargetError("ROOM_URL_REQUIRED", "请填写当前场次的直播间地址或房间号后再开始采集")`（400）；
     - `mode == "fake"` → 兼容旧演示：`effective_url = session_id; source = "demo_fallback"`（不修改 `session.room_id`）。
7. 写入场次元数据（在创建批次/注册状态之前）：
   - `needs_update = {}`；若 `source in ("explicit", "session")` 或 `mode=="playwright"` 且 `session.room_id != effective_url` 时设置 `room_id = effective_url`（注意：仅 `source=="explicit"` 才覆盖/回写，或 `session.room_id` 为空且 source=="global"` 时是否回写？规则：**只在 `source=="explicit"` 且与现有值不同时保存；其余不修改历史字段**。这避免真实模式下全局兜底地址被写进每个场次污染对比分组。）
   - 若 `session.started_at is None`: `started_at = now`。
   - 调用 `self._session.update(session_id, needs_update)`；**不再吞异常**：失败则抛 `RuntimeError("COLLECTION_START_FAILED")`（路由映射 500 `COLLECTION_START_FAILED`），此时尚未创建批次/注册状态，无脏状态。
8. 后续保持原逻辑：创建 `ImportBatch`（`file_name=f"collect_{effective_url}"`，长度如超 DB 限制则截断/哈希？现有字段长度未限制；为安全可截断到 200 字符，规格未要求，实现时确认 DB 列宽；如 TEXT 则原样）、注册 `_active`（`CollectionState.room_id=effective_url`、`platform=session.platform.lower()`、新增 `mode=mode` 字段）、`pool.start_collect(collector, effective_url, ...)`、失败清理 batch/状态不变。
9. `pool.get(platform)` 对 `custom/web` 可能抛 `PLATFORM_UNSUPPORTED`：由于第 5 步已拦截或旧 Fake 单例 `get("web")` 可用，按旧逻辑处理异常；不新增平台。

**路由层 `POST /api/v1/collections/{session_id}/start`**：
- 解析可选 `room_url`：不改变函数签名中的 body 模型（保持空 body 可用）：
  ```python
  async def start_collection(session_id: str, request: Request):
      _check_gate(request)
      room_url = None
      ctype = (request.headers.get("content-type") or "").lower()
      if ctype.startswith("application/x-www-form-urlencoded") or ctype.startswith("multipart/form-data"):
          form = await request.form()
          val = form.get("room_url")
          if isinstance(val, str):
              room_url = val
      if room_url is None or room_url == "":
          q = request.query_params.get("room_url")
          if q:
              room_url = q
      # 注意：表单字段显式非空优先于查询；表单为空串时按“未提供”回退到查询/场次/全局
  ```
  - 调用 `svc.start_collection(session_id, room_url=room_url)`。
  - 捕获顺序：`PermissionError`→403；`ValueError("SESSION_NOT_FOUND")`→404；`CollectionTargetError`→ `AppError(e.code, e.message, stage="validation", next_action=..., status_code=400)`；`RuntimeError("COLLECTION_START_FAILED")`→ `AppError("COLLECTION_START_FAILED", "启动采集前保存场次地址失败，请稍后重试", status_code=500, ...)`；其他异常维持现状。
  - 成功响应 **只保留现有 3 字段**（`collector_id`、`batch_id`、`session_id`），HTTP 201。
  - 确定性优先级：非空表单字段 > 查询参数 > 场次 > 全局（表单空串视为未填）。A-42-21 可测。
- 旧客户端不传任何输入：
  - Fake 池 + 无地址：仍 201（`test_collection_api.py`/`test_collection_e2e.py` 继续通过）；
  - Playwright 池 + 场次已有合法 `room_id`：使用并 201；
  - Playwright 池 + 无任何地址：400 `ROOM_URL_REQUIRED`。

**`routes_pages.py` 页面上下文**：
- 新增 `_collector_mode_of(request) -> str`：`svc = getattr(app.state,"collection_app",None)`；`pool = getattr(svc,"_pool",None) or getattr(app.state,"collector_pool",None)`；读 `provider`（枚举 `.value` 或字符串），返回 `"playwright"` / `"fake"` / `"unknown"`。
- 新增 `_collector_panel_context(request, session_obj) -> dict`（首屏 `/data` 与片段共用）：
  - `gate_enabled`
  - `collector_mode`（`playwright`/`fake`/`unknown`）
  - `collector_mode_label`：`真实采集器（Playwright）` / `演示采集器（Fake）` / `未知`
  - `collector_is_demo`：bool
  - `platform_supported`：`supports_real_collection(session.platform)`；无 session 时 False
  - `saved_room_url`：`session.room_id or ""`
  - `global_room_url`：`settings.collector_room_url or ""`
  - `target_room_url`：只看只读展示有效地址（场次优先，否则全局；非法值也按原文展示但页面会提示？为防 XSS Jinja 自动转义，安全；不调用会抛错的校验，若需标注“无效”可由 `display_room_target` 容错处理：尝试规范化失败则显示“已配置但格式不合规”，不阻断页面）
  - `target_room_source`：`"当前场次"` / `"全局配置（LIVEINSIGHT_COLLECTOR_ROOM_URL）"` / `"未设置"`
  - `collector_room_url` 保留旧变量名兼容任何既有模板引用（设为 `global_room_url`）。
- `/data` 调 `_collector_panel_context(request, current)`，把字段并入 context；`session` dict 增加 `platform` 已有。
- `/sessions/{session_id}/collector`：从 `SqlSessionRepository.get(session_id)` 取真实场次（1 次主键查询；旧实现不查库）；若存在，使用真实 `platform/room_id/session_id/name`；若不存在，返回带 `session_id`、`platform=""` 的降级片段（`platform_supported=False`，不泄露信息、不 500）。`active_collector` 通过 `_collector_for_session` 取；注意若已 active，片段顶部进入 S4 无需 session 查询也可展示，但平台/地址仍用 session 值。
  - 片段上下文同样包含 `gate_enabled` 与 mode 字段；**不输出 boot token**（现有测试断言片段不含 token；HTMX 请求头由父页面 body 继承）。
- `_collector_for_session`：
  ```python
  return {
    "collector_id": cid,
    "total_comments": getattr(state, "total_comments", 0),
    "total_gaps": getattr(state, "total_gaps", 0),
    "collector_status": getattr(state, "collector_status", "running"),
    "room_url": getattr(state, "room_id", "") or "",
    "mode": getattr(state, "mode", None) or collector_mode,
  }
  ```
  兼容 `tests/integration/test_web_session_data_split.py` 的 `SimpleNamespace` 假状态（缺 `room_id/mode` 时默认值，不报错）。模板活动状态显示目标地址时，若模式 `fake` 且 `room_url == session_id`（旧演示回退）显示 `未设置（演示模式）`。

**模板改动要点**：
- `manage.html`：
  - 说明卡（固定文案）+ `room_id` 标签/占位符/提示；保持 `name="room_id"`、`id="session-create-form"`、`session-filter` 等既有测试锚点。
  - `created` 回执仅当 `show_created_banner`；保留 `还没有场次` 原空态（追加引导说明不破坏）。
  - `createSession` 成功跳转加 `&created=1`。
- `data_home.html`：
  - 在 `{% if session %}` 内、评论概览前加零数据引导卡（条件 `total_comments == 0 and batch_count == 0`），不影响 `该场次还没有评论` 既有文本。
  - 替换采集卡上半部分静态信息：显示当前场次平台、模式徽标+演示警示；下方 `#collector-panel` 容器 + include 片段。
  - 添加 `saveCollectorRoom(event)`、`startCollection(event)` JS + `#collector-error` 展示；保留 `uploadFile/toggleBatches`；全局 `CURRENT_SID` 已有。
  - 确保页面仍含「真实采集」「实时雷达」「采集中概览」等既有断言文字；合规关闭时仍含“真实采集功能未启用”（由片段渲染）。
- `_collector_panel.html`：
  - S1 gate off：`真实采集功能未启用，请联系管理员开启。` + 只读平台/模式/地址来源文本。
  - S2 平台不支持：上传引导（链接 `#upload-card`）+ 只读地址；若 gate on 可显示保存地址表单（不做官方校验，JS `saveCollectorRoom` 仍走 PATCH；服务端 custom 不校验地址形态）或简化为只读地址+提示（按规格 §2.2.1 保留可保存输入框；保留非空校验）。
  - S3：模式徽标、当前场次平台、地址来源、`<input name="room_url">`（预填 `saved_room_url`，`maxlength=500`）、全局默认提示、双重用途提示、保存/开始按钮（按钮文案按模式）、错误框；开始按钮类型 `button` 或表单 `onsubmit` 调 JS。
  - S4：现有信息 + 目标地址/模式 + 停止表单（保留 `hx-post`/`停止采集`）；不显示地址输入与开始按钮。
  - 所有输出走 Jinja 自动转义；模板不出现 `|safe`。

**PATCH 地址形态校验（D-42-1，`routes_sessions.py`）**：
- 在 `update_session` 组装 `patch` 后：
  ```python
  if "room_id" in patch and isinstance(patch["room_id"], str) and patch["room_id"].strip():
      existing = service.get(session_id)  # 存在性仍按原逻辑；不存在让后续报 404 或此处返回 404
      if existing is not None:
          try:
              patch["room_id"] = normalize_room_if_address_like(existing.platform, patch["room_id"])
          except CollectionTargetError as e:
              raise AppError(e.code, e.message, stage="validation", next_action="请填写官方直播域名地址或纯数字房间号", status_code=400)
  ```
  - 不新增请求/响应字段；非地址形态原样；平台不支持原样；空串不处理；不改变创建/删除/分享等接口。
  - 注意：此路径只增加“当地址形态时”的语义校验；普通 PATCH（name/alias/platform/note/时间）零额外查询（仅当 patch 含非空 `room_id` 才 `service.get`）。页面保存地址会多一次 PK 查询，可忽略。

### 3.3 测试数据清理脚本设计（`scripts/cleanup_test_sessions.py`）

#### 3.3.1 模块结构与可测试性

- 纯标准库 + 项目已有模块：`argparse`、`json`、`hashlib`、`sqlite3`、`shutil`、`datetime`、`pathlib`、`sqlalchemy`（只读查询/构造 `DataManagementService` 所需引擎）。
- 顶层提供可导入函数，`main(argv: list[str] | None = None) -> int` 返回退出码；CLI 入口 `if __name__ == "__main__": raise SystemExit(main())`，便于测试直接调用/子进程断言退出码。
- 支持 `--project-root PATH`（默认脚本上级项目根 `Path(__file__).resolve().parent.parent`）：用于测试隔离到 `tmp_path`，真实运行默认项目根；DB 路径 `project_root/data/liveinsight.db`；备份根 `project_root/backup/cleanup-test-data/`；报告输出 `--output` 默认 `project_root/backup/cleanup-test-data/`。**任何路径不得落到 C 盘工作区外（除非测试显式给 tmp_path，它位于临时目录但属于测试隔离；真实 CLI 默认工作区 backup）**。
- 构造服务函数 `build_data_service(engine)`：按 `app.py` L427-L440 同样注入 11 个仓储 + `SqlDeletionAuditRepository`，`backup_dir=project_root/"backup"`、`log_dir=project_root/"data"/"logs"`（用于 SEC-007 retention_notice 展示；与现有 app 构造保持一致）。

#### 3.3.2 命令模式与数据流

1. **候选清单（只读）**：`--list-candidates [--output PATH] [--write-manifest PATH]`
   - 用 `sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)` 只读查询，保证 DB 文件字节哈希不变。
   - 查询所有 sessions（按 `updated_at` 倒序或有稳定顺序；列出 sids）；每场统计：`comments`、`import_batches`、`runs`、成功主题分析数（`runs.run_type='theme_analysis' AND status='succeeded'`）、`snapshots`；`room_id`、平台、创建日期。
   - 疑似标签（纯函数，仅提示不自动选）：`房间像 URL`（`://`）、`名称/房间含 test/qa/demo/bug/mock/测试/回归/示例`（大小写不敏感）、`无评论`、`有成功分析`。
   - 输出 Markdown 表格 + 顶部说明“疑似标签仅供人工判断，脚本不会自动加入白名单”。`--write-manifest` 写模板 JSON：`{"confirmed_by": "", "confirmed_at": "", "reason": "", "sessions": []}`（不自动填候选，防止误执行）。
2. **预演/执行**：`--manifest PATH [--execute]`
   - **manifest 校验**（只读）：JSON 合法、对象；必须含非空字符串 `confirmed_by`/`confirmed_at`/`reason`、`sessions` 为非空 list；每项 dict 且 `session_id` 非空字符串、`reason` 非空字符串；重复 id 拒绝；顶层出现 `all` 或 id 含 `*`/`all` 拒绝；每个 id 必须存在于 DB（只读查询），不存在则列出并拒绝。任何失败打印原因、退出 1、不备份不删库。
   - 预演（无 `--execute`）：用只读连接/服务 `preview_delete(scope="session", session_id=...)` 获取现有 9 表计数与 `report_files_to_delete`（复用 `DataManagementService`，构造引擎但不调用写方法；为绝对只读，预览等价 SQL 也可用服务只读方法——服务预览本身只 SELECT）；汇总输出每个场次将删总计、报告文件列表、retention notice；退出 0。DB 哈希前后不变（测试断言）。
   - 执行（`--execute`）：
     1. 生成时间戳目录 `backup/cleanup-test-data/<YYYYMMDD-HHMMSS>/`（若同秒已存在加后缀避免覆盖）；先确保目录可写。
     2. **强制备份**：`sqlite3.connect(db_path)`（读写连接只读用 backup API 打开源；用 `source.backup(dest_conn)` 到 `.../liveinsight.db`）；关闭后校验备份可打开、`PRAGMA integrity_check` 为 ok、计算 SQLite 主库文件与原库 SHA-256 记录。备份失败/校验失败 → 清理失败目录标记、退出 **3**，不删除任何记录。
     3. 写 `manifest.resolved.json`（复制已校验 manifest + 备份哈希 + 时间 + project_root DB 路径）。
     4. 记录删除前全表行数快照：对 `BUSINESS_TABLES_ORDERED_FOR_DELETE` 中所有表 + `run_chunks` + `deletion_audits`（由固定表名常量，不动态拼用户输入；用 `sqlite3` 只读查询）。记录每个非白名单场次的 `session_id` 及归属主表计数（comments/import_batches/runs/snapshots/action_items/hotwords/recording_gaps/session_insights/radar_snapshots/compare_run_inputs）。
     5. 逐场执行：对每个白名单 sid 调 `DataManagementService.execute_delete(scope="session", confirm=True, session_id=sid)`：
        - 成功/partial：记录 `audit_id`、status、deleted_counts、report_files_deleted/failed、retention_notice；
        - 抛异常：记录错误（截断、脱敏），继续下一个白名单项（Q9）；
        - 每场后（或全部后）从只读连接查该 sid 是否已不存在。
     6. 删除后快照：全表行数、非白名单场次的存在性与归属计数、孤儿检查：
        - 被删 sid 在 sessions/comments/import_batches/runs/snapshots/action_items/hotwords/recording_gaps/session_insights/radar_snapshots/compare_run_inputs 无残留；
        - `import_rejections` 不指向已删批次（按 batch 归属已随 batch 删除）；
        - `conclusions/citations/reports/run_chunks` 不指向已删 runs；`snapshot_comments` 不指向已删 snapshots；
        - `compare_citations` 不指向已删 compare_conclusions；`compare_conclusions` 不指向已删 compare_runs；
        - `compare_run_inputs` 不残留在已删 session；`compare_runs` 不再有“无任何 input”的孤儿（若原库已有孤儿需在基线记录中区分，避免把历史脏数据算成本次失败；报告列出前后数量）。
     7. 生成 `cleanup_report.json` 与 `cleanup_report.md`（不含评论文本、令牌、密钥）：备份路径/哈希、manifest 摘要、前后场次总数与各表计数、白名单逐场结果、非白名单核对结果、孤儿检查、审计记录列表（通过只读查询本次 audit_ids）、retention notice、退出码/失败摘要。
     8. 退出码：全部 `completed` 且核对通过 → 0；任何场内异常、`status != completed`（partial/failed）或核对不通过 → 2（已完成场次不回滚，报告如实记录；未成功场次数据保持原样）；manifest/参数错误 → 1；备份失败 → 3。

#### 3.3.3 注意事项（现有删除服务口径）

- `DataManagementService.preview_delete(scope="session")` 返回的 `counts` 只有 9 张原主链表（comments/import_batches/import_rejections/runs/run_chunks/snapshots/conclusions/citations/reports），不包含 DEV-32 之后的 action_items/hotwords/recording_gaps/session_insights/radar_snapshots 及 compare 孤儿链；但 `_delete_database_for_session` 实际会删除这些。脚本**不修改 `DataManagementService`**（避免改变既有 API 与测试），改由脚本自己的全表前后快照与孤儿检查补齐验收证据（A-42-28/29），报告同时保留预览计数与全表计数。
- `execute_delete` 的 DB 部分是单事务（`_delete_database_for_session` 内 `with engine.begin()`），失败回滚；文件删除在提交后执行，失败会把审计标为 `partial` 并返回 `report_files_failed`；脚本按非 0 退出如实呈现，不隐瞒。
- 当前开发库 `deletion_audits=0`；执行清理后仅新增白名单对应审计记录；`scope=all` 不暴露给脚本（无 `--scope`、禁止 manifest `all`）。
- 脚本不执行 VACUUM、不删备份目录/日志、不写 C 盘；报告和备份均在 `project_root/backup/cleanup-test-data/<timestamp>/`。

---

## 4. 影响分析

### 4.1 功能与页面

| 影响面 | 变化 | 兼容措施 |
|---|---|---|
| `/` 场次管理 | 新增说明卡/字段提示/`created=1` 回执 | 保留既有 DOM 锚点、筛选/列表/重命名；无 `created` 时与 DEV-41 一致 |
| `/data` 数据与评论 | 零数据引导；采集卡信息重构；输入/保存/开始按钮；模式徽标 | 保留 `id="collector-panel"`、HTMX 目标、`真实采集`/`真实采集功能未启用`/`实时雷达` 文本；其他模块不动 |
| 采集片段 `/sessions/{sid}/collector` | 改用真实场次上下文，补充地址/模式；活动状态显示地址 | 未知场次降级不 500；片段不输出 token；保留 `hx-swap=innerHTML` 与停止表单结构；测试假状态使用默认值容错 |
| 采集启动 | 接收可选 `room_url`；地址校验/优先级/保存/错误码；`custom` 拦截 | Fake 无地址旧行为保留；响应三字段不变；权限/gate/404/并发逻辑不变 |
| 场次 PATCH | 地址形态 `room_id` 做规范化/校验（D-42-1） | 普通标签和平台不支持值原样；字段/权限/错误结构不变 |
| 分析/问答/对比 | 不改代码 | 仅用户修改 `room_id` 后 `/compare` 房间分组按新值生效，属已确认 Q3 行为；历史分析结果不动 |
| 导入/分享/雷达/行动项/飞书/报告 | 不改 | 回归测试覆盖 |

### 4.2 接口/权限/安全

- 接口新增仅为 `POST /api/v1/collections/{sid}/start` 可选输入 `room_url`（表单/查询）与 PATCH 语义校验；无必填字段/响应字段变化；`/api/v1/**` 其他不改。
- 权限：页面写操作仍带 `X-Session-Token`（JS fetch 加头；HTMX 继承 body `hx-headers`）；`/collector` 片段仍只读无令牌（公开字段不含令牌/密钥）；`POST start/stop` 仍需令牌 + gate 双拦截；清理脚本本地运维运行，不新增网络入口。
- 安全：URL 白名单 + https + 禁止内网/userinfo/非常规端口/query 丢弃，防止 SSRF 与敏感参数落库；错误消息不回显完整输入；模板不使用 `|safe`；清理脚本禁止 all/通配、显式白名单、备份哈希校验、审计留痕；不写真实隐私/密钥到源码/报告。
- 数据：零 schema 变更；`sessions.room_id` 被显式地址更新；历史 29 个场次/评论/批次/运行不变；清理仅在用户确认 manifest 后删白名单场次并留审计+备份。

### 4.3 依赖

- 无新增第三方依赖/服务/构建步骤（脚本用标准库 sqlite3 + 现有 SQLAlchemy 仓储；页面复用既有 htmx 与原生 fetch）。
- 依赖现有装配：`app.state.collection_app`、`app.state.collector_pool`、`app.state.settings`、`SqlSessionRepository`、`DataManagementService` 构造参数、`deletion_audits` 表。
- 依赖现有配置语义（Q4）：本地 `.env` 已为 gate=true/provider=playwright/全局地址已设置，演示走查将用隔离 project-root + Fake 配置，避免启动真实浏览器和写真实库。

### 4.4 AI 链路与效果

- **零影响**：不调用模型、不改 `prompts/**`/`registry.yaml`/模型网关/评估口径；不重跑 AI Evals（无 AI 行为变化）；现有 `docs/09-evaluation-report.md` 与 `backup/ai-evals-20261219` 基线保留有效。走查明确使用 `LIVEINSIGHT_FORCE_FAKE=1`。

### 4.5 性能与成本

| 路径 | 改动前基线（真实库） | 本轮预期影响 | 验证 |
|---|---|---|---|
| `/` | 36.4 ms / 31 SQL | 仅静态文案 + `created` 判断，SQL 不变 | 改动前后同脚本 5 次中位数；SQL 必须不增加；中位数增幅 ≤30% |
| `/data?session_id=…` | 9.7 ms / 6 SQL | 新增字段均来自已加载 session 与内存 pool；不新增 SQL | 同上；SQL 必须仍为 6 |
| `/sessions/{sid}/collector` 片段 | 原实现不查库 | 新增 1 次 session 主键读 + 内存字段；HTMX 首屏/采集中轮询会多 1 次 PK 查询（毫秒级以内） | 记录片段耗时/SQL 变化，如实标注 |
| 采集启动 | 原启动路径 | 字符串/标准库 URL 解析 O(1)；不新增外部网络探测；仅在显式地址时多 1 次 session update（原本可能已 update） | 单测 + 启动耗时无明显变化即可 |
| 清理脚本 | 不适用（本地） | 线性读取 + 每场单事务级联；仅用户手动执行，不影响 Web 运行 | 测试库验证 + 复核报告；真实库执行前备份 |

成本：零模型费用；新增成本只是 `backup/` 下备份/报告文件磁盘占用。

---

## 5. 分阶段任务清单与测试计划（TDD 顺序）

> 每个任务先写/更新测试并确认红灯，再实现到绿灯；测试使用 `LIVEINSIGHT_FORCE_FAKE=1`、临时 project_root，不启动真实 Playwright、不访问平台、不调模型。

| 任务 | 依赖 | 改动范围 | 对应验收 | 测试与验证方式 |
|---|---|---|---|---|
| **T0 稳定版本与基线保存**（无业务代码） | — | 备份当前受影响文件到 `backup/ui-dev42-20261220/`（`routes_pages.py`、`routes_collection.py`、`routes_sessions.py`、`application/collection.py`、`app.py`、`sessions/manage.html`、`sessions/data_home.html`、`sessions/_collector_panel.html`）；SQLite 在线备份真实库到 `backup/dev-42-pre/liveinsight.db` + SHA-256；记录当前 DB 表计数；新建 `backup/dev-42-perf/` 并复制/适配只读测量脚本，产出 `baseline.txt`；记录定向基线 110 passed 与既有全量 1643 passed/2 warnings | 工程纪律 / §6 | `Get-FileHash` 对比、`sqlite3 PRAGMA integrity_check`、只读测量、`git status` 记录（不提交） |
| **T1 地址规则纯函数** | T0 | 新增 `src/liveinsight/domain/collection_target.py`；新增 `tests/unit/test_collection_target.py` | A-42-11、14（规则侧）、17、18（规则侧）、23、A-42-33 | 先写单测：平台支持（3 支持 + custom/web 不支持）；数字→各平台 URL；合法 https URL 规范化（去 query/fragment/默认端口）；拒绝 http/javascript/file/非白名单域名/localhost/127.0.0.1/内网/端口 8443/userinfo/超 500/空白/控制字符；优先级 explicit>session>global（不回退）；`normalize_room_if_address_like` 普通标签原样、地址形态校验、custom 原样 |
| **T2 采集服务/接口与 PATCH 校验** | T1 | `application/collection.py`（构造器 `default_room_url`、`collector_mode`、`start_collection` 规则/错误/保存失败不吞、`CollectionState.mode`）；`api/routes_collection.py`（可选 room_url 解析、错误映射、响应不变）；`api/routes_sessions.py`（D-42-1）；`app.py`（传 `default_room_url`）；新增/更新采集测试 | A-42-12～16、18～21、23、A-42-33 | 更新/新增测试：API 表单/查询优先级与空表单回退；数字/URL 规范化落库与批次 file_name；explicit 覆盖 session；全局兜底不写 session；Playwright 无地址 400 `ROOM_URL_REQUIRED`（用池 provider 模拟，不启动浏览器）；Fake 无地址旧 201 兼容；custom/web 兼容分支；非法地址 400 且无批次/无状态/无 started_at；session.update 抛异常→500 `COLLECTION_START_FAILED`；权限/404/403 回归；PATCH 地址形态 400/规范化/普通标签原样；既有 `test_collection_api.py`、`test_collection_e2e.py`、`test_collector_pool.py` 全部通过 |
| **T3 `/` 场次引导与回执** | —（可与 T1/T2 并行，建议按顺序） | `api/routes_pages.py`（`created` 参数 + context）；`web/templates/sessions/manage.html`（说明卡、字段标签/提示、回执、JS 跳转） | A-42-01～04、06、A-42-33 | 新增 `tests/integration/test_web_p2_session_guidance.py`：HTML 含说明卡/空场次不自动数据/去数据引导；字段标签与双重用途提示；`created=1` 回执+链接+「知道了」；无 `created` 无回执；创建后 DB comments/batches/runs 为 0；无 `\|safe`；既有 `test_web_session_data_split.py`、`test_web_data_and_workbench.py` 锚点保持 |
| **T4 `/data` 采集卡与片段** | T1（纯函数）、T2（接口）、T3（模板风格） | `api/routes_pages.py`（`_collector_mode_of`、`_collector_panel_context`、`_collector_for_session`、`/data` 与片段上下文、零数据标记）；`web/templates/sessions/data_home.html`（零数据引导、采集卡重构、JS save/start、演示警示）；`web/templates/sessions/_collector_panel.html`（状态 S1-S4/上传引导/输入保存开始） | A-42-05、07～10、22、24、A-42-33 | 新增 `tests/integration/test_web_p2_collection_room.py`（用临时 project_root；gate on/off、fake/playwright 池配置注入或 settings provider 组合；场次保存/未保存地址；全局兜底；片段与首屏一致；未知场次片段降级；不输出 token；custom 无开始+上传引导；`gate off` 无输入/按钮且保留未启用提示；active 假状态展示地址/模式且兼容缺字段；`/data` SQL 不增加确认）；走查 JS 行为（保存/开始/错误提示）见 T6；更新或确认既有页面测试全部通过 |
| **T5 清理脚本与测试** | T0（备份位置约定） | 新增 `scripts/cleanup_test_sessions.py`；新增 `tests/unit/test_cleanup_test_sessions_script.py` | A-42-25～32、A-42-33 | 临时 project_root（`tmp_path`）用现有 schema 建库造 3 场 + 子表 + compare 链 + 报告文件：候选只读哈希不变；manifest 空/缺字段/未知 id/重复/`all`/通配拒绝退出 1；dry-run 不改哈希、输出 preview/report 文件、退出 0；execute 生成备份+哈希、仅删白名单、子表与 compare 孤儿清理、非白名单归属计数不变、审计 `completed`、报告无敏感内容、退出 0；模拟备份目录不可写→退出 3 且零删除；模拟某场删除异常→继续其余、报告失败、退出 2（用 monkeypatch service 或触发失败 fixture）；确认无新页面/API 入口；额外在真实库只运行 `--list-candidates` 输出到 `backup/cleanup-test-data/candidates.md`（只读，等待确认名单，不执行删除） |
| **T6 全量回归、性能、Fake 走查与文档** | T1–T5 | 更新受影响既有测试断言（如确有文案/上下文变化，不删弱测试）；`docs/04-UX-design.md`、`docs/指引手册.md`、`docs/progress.md`、`docs/decision-log.md`、`specs/dev-41-*.md` 修订指向；截图/走查脚本备份到 `backup/dev-42-walkthrough/` | A-42-33～36 | 全量 pytest（预期总数 >1643，全绿）；性能复测 `/`、`/data`（及片段）存 `backup/dev-42-perf/after.txt`，对比基线并如实记录；Fake 隔离走查（独立 `--project-root` 防写真实库）：新建说明/回执/空数据引导、保存地址成功、非法地址提示、演示/真实模式徽标、未启动真实采集；真机逐步核对；零模型/零提示词/零 schema 检查（`git diff -- prompts/ migrations/ models.py` 无改动）；确认候选清单只读生成未删真实库 |
| **T7 清理清单确认后执行（独立于代码实现，待你确认名单）** | T5、T6 | 运行 `scripts/cleanup_test_sessions.py --manifest <你确认的清单>` dry-run → `--execute`；备份/报告留 `backup/cleanup-test-data/<timestamp>/`；更新 `docs/progress.md` 记录 | A-42-25～32 真实执行记录 | 先看 dry-run 清单，再执行；核对报告与备份；若任何异常可用备份恢复（见 §7.3） |

**测试文件汇总**：新增 `tests/unit/test_collection_target.py`、`tests/unit/test_cleanup_test_sessions_script.py`、`tests/integration/test_web_p2_session_guidance.py`、`tests/integration/test_web_p2_collection_room.py`；可能最小更新 `tests/integration/test_web_data_and_workbench.py` / `test_web_session_data_split.py` 仅当新文案/上下文需要新增断言（不删除既有断言）。

---

## 6. 开发前稳定版本、基线确认与回滚

### 6.1 需保存的稳定版本（T0 执行，均由工作区 `backup/` 承载）

| 项 | 路径 | 方法 |
|---|---|---|
| 受影响源文件/模板 | `backup/ui-dev42-20261220/<同名相对路径>` | 直接复制；保留 `routes_pages.py`、`routes_collection.py`、`routes_sessions.py`、`application/collection.py`、`app.py`、`sessions/manage.html`、`sessions/data_home.html`、`sessions/_collector_panel.html`（如有需要也备份 `tests` 中受影响既有测试） |
| 开发库稳定副本 | `backup/dev-42-pre/liveinsight.db` + `liveinsight.db.sha256` | 先停应用（或确认无写入）用 SQLite online backup API 复制；`PRAGMA integrity_check`；记录 `sessions=29…` 等计数与哈希；**不得写 C 盘** |
| 现有未提交改动说明 | `backup/ui-dev42-20261220/git_status.txt` | 记录 `git status --short` 与 `git diff --stat`；因工作区含前几轮未提交改动，**不依赖 git revert/checkout 回滚**，以文件备份为准，且禁止覆盖/回退他人前序改动 |

### 6.2 测试与 AI Evals / 性能基线

| 基线 | 当前确认值/方式 | 实现后复测 |
|---|---|---|
| 定向相关测试 | 本轮只读实测：9 个文件 **110 passed in 71.08s** | 同命令全绿；新增测试另计 |
| 全量测试 | 上一轮 DEV-41 最终：**1643 passed / 2 warnings**（503.75s）；本轮开发前如时间允许重跑或记录沿用，实现后全量必跑且总数 >1643 | `docs/progress.md` 记录真实命令/结果/耗时 |
| 性能基线 | DEV-41 最终真实库：`/` 36.4 ms / 31 SQL、`/analysis` 33.7 ms / 33 SQL、`/compare?room_id=room_real_live` 11.6 ms / 3 SQL、`/data?session_id=ses_c9dd45a70d65` 9.7 ms / 6 SQL（`backup/dev-41-perf/final.txt`）；T0 用同脚本在当前 `.env`（gate=true、provider=playwright、全局地址已设；只记录布尔，不打印密钥/完整内容）输出 `backup/dev-42-perf/baseline.txt` | `/` 与 `/data` SQL 次数不得增加；中位数相对基线 ≤30% 为目标，超标如实记“未达标”；片段/启动记录耗时说明 |
| AI Evals | **无 AI 行为变化**：不调用模型、不改提示词/评估口径，沿用 `docs/09-evaluation-report.md` 与 `backup/ai-evals-20261219` 既有结论，不重跑、不编造新数值 | 开发后确认 `prompts/**`、`registry.yaml`、模型/评估代码零 diff；零付费调用 |

### 6.3 回滚方案

1. **代码/模板回滚（实现后任意时刻）**：将 `backup/ui-dev42-20261220/` 中备份的 8 个文件按原相对路径覆盖回 `src/liveinsight/...`；删除新增 `domain/collection_target.py`、`scripts/cleanup_test_sessions.py` 与新增测试文件（可选保留）；运行 `tests/integration/test_collection_api.py`、`test_web_session_data_split.py` 等冒烟。因未提交 git，不回滚整个工作区，避免误删前序轮次未提交内容。
2. **数据回滚（清理执行后）**：本轮业务代码不迁移 schema；若已执行清理且需恢复：停止应用 → 用 `backup/cleanup-test-data/<timestamp>/liveinsight.db` 覆盖 `data/liveinsight.db`（先复制当前库到 `backup/` 再覆盖，保留审计证据）→ 启动后核对 29 场与计数。未获得白名单确认前不执行删除，因此默认无数据回滚需求。
3. **配置回滚**：本轮不新增必需配置，无需变更 `.env`；Q4 保持 `provider/auto` 语义不变；若走查/测试临时使用隔离 project_root，结束后不触碰真实 `.env`/真实库。

---

## 7. 主要风险、待确认决策与验证重点

| # | 风险/决策 | 等级 | 应对/待确认 |
|---|---|---|---|
| D-42-1 | PATCH `room_id` 是否做“地址形态”服务端校验（见 §1） | 中 | **请确认**：建议按本文执行（地址形态校验/规范化，普通房间标签原样、custom 原样）；若你坚持 PATCH 完全零语义变化，则需要追加页面保存端点才能满足 A-42-17 服务端校验 |
| D-42-2 | custom 平台地址框可保存为房间标识且不做官方域名校验（Q6 与规格 §2.2.1 的衔接） | 低 | **请确认**：建议 custom 只显示上传引导 + 可保存房间标识（仅限长/非空，不启动）；若不需要，也可在 custom 下隐藏保存按钮仅显示当前房间 |
| D-42-3 | 停止采集按钮：保留现有 HTMX stop 表单还是顺手改 JS reload | 低 | 建议保留现状（不改非本轮范围），仅新保存/开始按钮用 JS fetch；若走查发现 JSON 直出影响体验再最小修正 |
| R-42-01 | 保存地址修改 `room_id` 改变 `/compare` 房间分组 | 中 | Q3 已确认；页面固定提示双重用途；测试覆盖保存后对比页房间；文档说明；可再次编辑恢复 |
| R-42-02 | 演示模式（Fake）产出历史仍记为 `live_comment` 显示“实时采集” | 中 | 本轮不改数据模型（非目标）；页面在采集卡明确演示徽标/警示与按钮文案；走查确认不误导；后续另开需求评估来源口径 |
| R-42-03 | 旧测试依赖 Fake 无地址/`platform="web"` 启动 | 中 | §3.2.4 保留兼容分支；仅真实（Playwright）模式无地址 400；新增测试覆盖两分支 |
| R-42-04 | `/data` 采集片段用真实 session 后新增加载查询/轮询开销 | 低 | 仅 1 次主键读；记录片段 SQL；页面直出渲染不变；如走查发现轮询抖动再考虑将片段缓存到模板上下文 |
| R-42-05 | HTMX 轮询 1.5s 替换面板会重置正在输入的地址 | 中 | 方案：合规开、非采集空闲时**不启用每 1.5s 轮询**（当前仅 active 才 `every 1500ms`，初始 `load` 一次），输入期间不会被刷新；开始/停止后 reload 重新同步；若实现时发现 idle 有轮询需关闭，确保输入不丢失 |
| R-42-06 | 清理脚本误删/备份失败/部分删除 | 高 | 白名单严格校验、禁止 all/通配、默认 dry-run、备份+哈希+完整性校验失败不删、仅复用单事务级联与审计、全表前后核对与孤儿检查、报告与备份都在工作区 `backup/`；先候选清单人工确认；备份失败退出 3；单场失败退出 2 且报告如实列明 |
| R-42-07 | 清理后 `DataManagementService` 审计 counts 仅 9 表、报告口径不一致 | 低 | 脚本报告同时列“服务 preview/审计计数”和“全表前后计数”并标注口径；不修改删除服务契约；测试断言 `deletion_audits` 存在 `completed` 记录 |
| R-42-08 | 真实走查可能写真实库（DEV-41 曾发生） | 中 | 走查强制独立 `--project-root backup/dev-42-walkthrough/project_root` + Fake 池/gate 隔离设置，走查后核对真实库 29 场与哈希未变；Playwright 真实采集不在自动测试/走查中启动 |
| R-42-09 | 真实 `.env` 当前 gate=true/playwright 被测试误用 | 中 | 所有 pytest 用 `make_settings` 临时目录/隔离配置；实际页面基线测量只读不启动采集；走查隔离配置 |

**待确认清单（确认后进入实现）**：
1. D-42-1：PATCH 对“地址形态”的 `room_id` 做服务端校验/规范化（推荐）还是保持 PATCH 完全不变并追加页面保存端点？
2. D-42-2：`custom` 平台是否保留“可保存房间标识（不做官方域名校验）”的输入/保存按钮（推荐）？
3. D-42-3：停止采集按钮是否保持当前 HTMX 行为不动（推荐）？
4. 是否确认按 T1→T6 顺序实施，并在 T5/T6 只生成真实库候选清单、待你勾选 manifest 后再执行 T7 清理？
