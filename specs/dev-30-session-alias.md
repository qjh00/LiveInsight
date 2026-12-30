# DEV-30 Spec：场次别名机制（SpecDD 规格 + TDD 测试设计）

> **状态**：草案，待产品负责人评审（2026-12-10）。**评审通过前不写业务代码。**
> 编号：DEV-30（暂定，见 §八 待确认 #1）。需求编号：REQ-30-01。
> 来源：DEV-29 真机走查发现——IM（即时通信，Instant Messaging，指飞书这类聊天软件）命令 `/analyze`、`/ask` 必须输入 `ses_xxxxxxxxxxxx` 形式的场次编号（数据库主键，primary key，表中每行的唯一身份证号），12 位十六进制（hexadecimal，0-9a-f 的 16 进制字符）随机串无法记忆、极易输错。产品负责人 2026-12-10 批准"别名机制"方案：不动主键，给场次增加"好记别名"，IM 命令可用别名引用场次。

## 0. 背景与目标

- 现状：场次（session，一场直播对应一条场次记录）主键为 `ses_<12位随机串>`；`/sessions` 命令列出的编号只能复制粘贴，手打必错。
- 目标：允许给场次设置一个人类可读的别名（alias，如 `双十二`、`d12-test`），IM 命令与任务提交入口**用别名即可引用场次**，内部自动映射到真实 `session_id`。
- 非目标（见 §七）。

## 一、适用范围

| 改动点 | 改 / 不改 |
| --- | --- |
| `sessions` 表新增 `alias` 列（可空）+ 唯一索引（migration `0003_session_alias`） | **改**（数据库结构变更，已按规矩提交评审） |
| `domain/models.py` Session 数据类、`adapters/db/models.py` sessions 表定义、`SqlSessionRepository` 读写 | **改** |
| `domain/session_rules.py` 别名校验（纯函数） | **改** |
| `application/sessions.py` SessionAppService.create/update 支持 alias；新增场次引用解析 `resolve_session_ref` | **改** |
| `application/im_commands.py`：`/analyze` `/ask` 接受别名；`/sessions` 显示别名 | **改** |
| `application/task_service.py` 提交入口：`session_id` 参数接受"别名或编号" | **改** |
| `api/routes_sessions.py`：创建/编辑请求体增加 `alias` 字段；PATCH 支持设置/修改/清空别名 | **改** |
| 业务能力层（AnalysisPipeline / ModelGateway / PromptRegistry / 证据校验 / 报告）、既有 API 响应结构、安全边界本体 | **不改** |
| 主键生成方式、既有 `session_id` 值 | **不改**（历史数据零迁移风险） |

## 二、输入 / 输出

| 项 | 输入 | 输出 |
| --- | --- | --- |
| 设置别名（创建时） | `POST /api/v1/sessions` 增加可选 `alias` 字段；或 IM 无此入口（MVP 别名维护走 Web/API） | 201，`alias` 已归一化落库 |
| 修改/清空别名 | `PATCH /api/v1/sessions/{session_id}` `{"alias": "新别名"}` 或 `{"alias": null}` | 200，更新后场次 |
| IM 引用场次 | `/analyze <别名或编号> [时间范围] [要求]`、`/ask <别名或编号> <问题>` | 同现行：立即回执 + 后台执行结果回发；未知引用 → 回执"场次引用不存在" |
| `/sessions` 列表 | — | 每行显示 `别名(未设置显示 -)  编号  名称  时间` |
| 任务提交（HTTP） | `POST /api/v1/tasks` 的 `session_id` 字段接受别名或编号 | 同现行 202 契约；解析后落库的仍是真实 `session_id` |
| 引用解析 | `resolve_session_ref(token)`：先按 `session_id` 精确查，未命中再按 `alias`（归一化后）查 | 命中 → `Session`；未命中 → `None`（调用方决定 404 / IM 回执） |

## 三、业务规则

1. **别名格式**（`domain/session_rules.validate_alias`，纯函数校验）：
   - 长度 1~32 个字符（按 Unicode 字符数计）；
   - 允许：中文、英文字母、数字、`-`、`_`；不允许空白与其他标点；
   - 不以 `ses_` 开头（避免与主键格式混淆，保证"编号优先"解析无歧义）；
   - 存储前 `strip()` 并将 ASCII 字母归一为小写（大小写不敏感，case-insensitive，指 `D12` 与 `d12` 视为同一个别名）；
   - 空字符串视作"未设置"（等同 `null`）。
2. **唯一性**：别名全局唯一（全库不允许两个场次同一别名）；数据库层加唯一索引（unique index，数据库强制不允许重复值）兜底，应用层先查后写给出友好错误，撞唯一约束时回读转成业务错误（并发安全）。
3. **可空**：`alias` 可为 NULL；SQLite（本项目使用的本地文件数据库）中多个 NULL 不违反唯一约束，未设置别名的场次不受影响。
4. **解析口径**："别名与场次编号等价引用"——`resolve_session_ref` 在**任务提交入口**统一调用（IM 命令与 HTTP API 同一口径）；场次 CRUD（增删改查）的 `GET/PATCH/DELETE /api/v1/sessions/{session_id}` 路径参数**仍只认 `session_id`**（保持 URL 契约稳定），别名维护通过 PATCH 的 body 字段完成。
5. **落库不变**：`runs`、`channel_tasks` 等所有子表引用的始终是真实 `session_id`；别名只在"引用解析"瞬间起作用，不写入任何运行记录。
6. **显示**：`/sessions` 与 `GET /api/v1/sessions` 响应增加 `alias` 字段；IM 列表行显示别名便于直接复制。
7. **修改/清空**：PATCH 支持 `alias` 改名与置空；改名后旧别名立即失效（不做别名历史）。

## 四、异常与安全边界

1. **错误码**（沿用 `SessionValidationError` → HTTP 400 信封 `{code, message, stage, next_action}`）：
   - `SESSION_ALIAS_INVALID`：格式非法（含空格、非法字符、`ses_` 前缀、超长）；
   - `SESSION_ALIAS_TAKEN`：别名已被占用（**默认映射 HTTP 409 Conflict**，冲突类语义，见 §八 待确认 #2）；
   - IM 侧未知引用：回执"场次引用 <token> 不存在。用 /sessions 查看可用场次。"（不抛异常、不炸长连接）。
2. **注入防御**：别名查询全部走 SQLAlchemy（结构化查询语言工具库）参数化语句，禁止字符串拼接 SQL；别名不进入提示词（prompt，发给大模型的指令文本）与日志正文之外的位置。
3. **日志纪律**：只记别名与 session_id 的引用解析结果，不记评论内容；脱敏规则不变。
4. **不破坏既有安全回归**：写令牌（X-Session-Token，写操作必须携带的口令）、CSRF（跨站请求伪造防御）、PromptRegistry（提示词注册表）SHA-256（内容指纹校验）回归保持全绿。
5. **输入上限**：别名 32 字符上限同时防滥用（防止把长文本塞进索引字段）。

## 五、验收标准（真实测试证据，缺一不可）

| 编号 | 验收标准 | 证据 |
| --- | --- | --- |
| A-30-01-1 | 创建场次带别名 → 落库归一化（小写/去空白），GET 可见 | 先红后绿测试输出 |
| A-30-01-2 | 非法别名（空格/标点/`ses_` 前缀/33 字符）全部拒绝，错误码 `SESSION_ALIAS_INVALID` | 测试输出 |
| A-30-01-3 | 重复别名拒绝且不产生第二条记录（含并发撞唯一索引场景） | 测试输出 |
| A-30-01-4 | `resolve_session_ref`：编号命中、别名命中、大小写不敏感命中、都未命中返回 None | 测试输出 |
| A-30-01-5 | IM `/analyze <别名> …`、`/ask <别名> …` 提交成功且任务落库的 `session_id` 为真实编号；`/sessions` 显示别名 | 测试输出 + 真机截图/日志 |
| A-30-01-6 | `POST /api/v1/tasks` 用别名提交 → 202，结果与用编号提交一致；错误别名 → 404 `SESSION_NOT_FOUND` | 集成测试输出 |
| A-30-01-7 | 迁移 0003：`sessions.alias` 列 + 唯一索引创建；既有数据与 13+1 张表不受影响 | 迁移测试输出 |
| A-30-01-8 | 全量回归等效全绿（`uv run pytest` 与 `uv run python -m pytest` 串行执行，既有断言零改动） | 测试输出 |
| A-30-01-9 | 真机：飞书发 `/analyze <别名> …` 完成一次真实分析并回发结果（qwen3.8-flash，**先报预算获批后执行**） | 手动走查记录 |

## 六、TDD 测试设计（先红后绿：先写测试见红，再写实现转绿）

| 用例 | 层级 | 场景 | 期望 |
| --- | --- | --- | --- |
| test_alias_valid_and_normalized | unit | `"  D12 Test "`→非法空格；`"D12"`→归一 `d12`；中文别名合法 | 校验通过/归一正确 |
| test_alias_invalid_rejected | unit | 空格、标点、`ses_abc`、33 字符 | `SESSION_ALIAS_INVALID` |
| test_alias_empty_means_null | unit | `""` / 全空白 | 视作未设置（None） |
| test_alias_unique_conflict | unit | 两个场次同别名 | `SESSION_ALIAS_TAKEN`，第二条不落库 |
| test_alias_update_rename_and_clear | unit | PATCH 改名 / 置空 | 改名后旧别名失效；置空后可复用 |
| test_resolve_session_ref_by_id_and_alias | unit | 分别用编号、别名、`D12` 大小写变体解析 | 三者均命中同一场次；未知 → None |
| test_im_analyze_accepts_alias | unit | `/analyze 双十二 2026-12-10T14:00~15:00` | 提交的 session_id 解析为真实编号 |
| test_im_ask_accepts_alias | unit | `/ask 双十二 观众最关心什么` | 同上；未知引用 → 友好回执不抛异常 |
| test_im_sessions_shows_alias | unit | 有/无别名场次列表 | 行内显示别名 / `-` |
| test_post_tasks_accepts_alias | integration | 带令牌用别名 POST /tasks | 202；落库 session_id 为真实编号 |
| test_post_tasks_unknown_alias_404 | integration | 未知道别名 | 404 `SESSION_NOT_FOUND` |
| test_migration_0003_alias_column_and_index | integration | 迁移后查列与唯一索引 | 列存在 + 唯一索引存在 + 既有行完好 |
| （手动）飞书真机别名走查 | manual | `/analyze <别名>` 真实模型 | A-30-01-9 |

## 七、非目标（本轮不做）

- 一个场次多个别名（多对多映射表）；别名历史/改名回滚；
- IM 命令内创建/修改别名（别名维护走 Web/API，避免命令集膨胀）；
- 场次删除时别名回收站；跨场次别名命名空间（按用户/组织隔离）；
- Web 页面别名编辑控件的视觉优化（仅保证接口字段可用）。

## 八、待产品负责人确认

1. **编号归属**：本功能是 DEV-29 范围外的新功能，暂定 DEV-30（REQ-30-01）独立规格。备选：并入 DEV-29 作 REQ-29-07（缺点：DEV-29 已接近收口，规格膨胀）。**推荐独立 DEV-30。**
2. **别名冲突错误码的 HTTP 状态**：推荐 409（冲突语义清晰）；备选 400（与既有 `SessionValidationError` 映射一致、改动最小）。
3. **解析入口范围**：推荐"任务提交入口统一解析"（IM + HTTP API 同口径，语义=别名与编号等价）；备选"仅 IM 命令解析"（API 契约零变化，但两套口径易混乱）。
4. **别名大小写**：推荐归一为小写（大小写不敏感，好记不纠结）；备选区分大小写（实现更简单，但 `D12`/`d12` 会算两个别名）。
5. 其余规则（单列单别名、`ses_` 前缀禁用、1~32 字符、不进运行记录）如无异议按上述执行。

## 九、影响范围与风险

- 迁移 0003 仅加列 + 加索引，不改既有列；SQLite 加列是低风险操作（表重写风险极低），downgrade 删列删索引。
- 既有测试若断言 sessions 响应字段严格相等需补 `alias` 字段（预期影响面小，实现时逐一核对，不改预期语义）。
- `resolve_session_ref` 是新增纯查询路径，不触碰分析/问答业务链路（含 2026-12-10 修复的证据键管线）。
