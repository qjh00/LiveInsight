# DEV-46：实点测试 9 项问题修复规格（SpecDD）

> 状态：已确认（本轮修复范围）
> 关联：DEV-45 实点测试 UI 修复；DEV-41/42/43 数据页与采集规则；DEV-32 对比报告；DEV-29/31 渠道任务。

## 1. 需求编号与范围

| 编号 | 问题 | 范围 | 验收标准 |
| --- | --- | --- | --- |
| R-46-01 | 分析工作台筛选条四个控件高度不统一 | `analysis/index.html` | 平台、创建时间（起）、创建时间（止）、数据类型统一 `.filter-control`（160×36），筛选按钮同高 36px |
| R-46-02 | 只读分享页「已有分析」只看到答案看不到问题 | `routes_share.py`、`share/index.html` | QA 场次分享页展示 `runs.question`（问题原文）与回答结论；无问题时不显示「问题」行 |
| R-46-03 | 同房间多场对比筛选条四个控件高度不统一 | `compare/index.html` | 四个筛选控件统一 `.filter-control`（160×36），筛选按钮同高 36px；房间下拉保持原宽度 |
| R-46-04 | 对比报告 HTML / Markdown 的结论没有评论具体内容 | `application/reports_compare.py`、`adapters/report_compare_html.py`、`adapters/report_compare_markdown.py` | 每条结论的证据引用附带来源场次快照中的评论原文（脱敏作者 + 正文）；HTML 需转义；旧版无评论原文报告在未 force 时也能自动重新生成（报告版本标记 v2） |
| R-46-05 | 飞书回答的证据引用看不到具体评论 | `application/task_service.py`、`application/im_commands.py`、`app.py` | 飞书主题/问答/对比结果在「证据引用」后列出最多 3 条有效引用的评论（脱敏作者 + 原文 + 引用编号）；不足 3 条按实际数量展示；缺失原文时不编造 |
| R-46-06 | 飞书 `/keywords real-女装` 提示场次不存在 | `application/keywords.py` | `get_keywords` / `get_trends` 支持「真实 ID 或别名」解析（与 HTTP 路由及 `/ask`/`/analyze` 口径一致），返回真实 `session_id` |
| R-46-07 | 真实采集地址清空后总恢复旧地址 | `sessions/data_home.html` | 空输入允许保存并发送 PATCH `room_id=""` 清空；刷新后输入框为空；保留旧的非空校验由后端负责 |
| R-46-08 | 抖音真实采集 0 条评论 | `adapters/collector/douyin_parser.py`、`playwright_collector.py` | 支持抖音真实 WS 协议：PushFrame（含 gzip/zlib 解压）→ Response → Message（method=WebcastChatMessage）→ ChatMessage（User/Common 子消息）；非弹幕消息忽略；兼容旧简化样本；`str` 帧转 bytes |
| R-46-09 | 真实采集平台默认抖音且无法更改（2026-12-28 追加修正） | `sessions/_collector_panel.html`、`routes_pages.py`、`adapters/db/repositories.py` | 按产品负责人追加要求恢复原样：真实采集面板只读展示 `当前场次平台：<中文平台名>`，不提供下拉；平台由新建场次时选定（默认抖音）；`SqlSessionRepository.update` 不包含 `platform`（恢复最小授权白名单，PATCH platform 不落库） |
| R-46-10 | 重启后打开 `/data` 报 500 `AttributeError: 'str' object has no attribute 'get'`（2026-12-28 追加二） | `adapters/db/repositories_radar.py` | `SqlRadarSnapshotRepository.parse_hotwords` 同时接受 `dict`（含 `hotwords_json`）与 `str`（原始 JSON 字符串）；非法 JSON 返回 `[]`，不再抛异常；`routes_radar.py` 的 dict 入参保持兼容 |
| R-46-11 | 重启后真实采集仍 0 评论：浏览器启动失败被静默吞掉，且抖音无头模式不下发弹幕（2026-12-28 追加二） | `adapters/collector/playwright_collector.py`（及 `.env` 配置） | 未显式配置渠道时自动选择可用浏览器（Windows 优先系统 Edge → Chrome → Playwright 自带 chromium），避免 `chrome-headless-shell` 缺失导致启动失败；抖音平台自动使用有头模式（`headless=False`），因为无头模式页面不建立弹幕 WebSocket；浏览器启动失败必须记录 ERROR 日志并通过 `on_gap` 上报 `GapType.BLOCKED`（含失败原因），运行状态保留 `ERROR` 而非被 finally 覆盖为 `STOPPED` |
| R-46-12 | 真实采集启动/连接过程不可观测（2026-12-28 追加二） | `adapters/collector/playwright_collector.py` | 启动参数（平台/渠道/是否无头/URL）、页面打开成功、拦截到弹幕 WebSocket 均写入日志；日志不含评论正文与作者昵称 |

## 2. 输入 / 输出与业务规则

- 筛选控件：四控件共用 `.filter-control`，CSS 明确 `width: 160px; height: 36px; padding: 6px 10px; font-size: 14px; line-height: 1.4; border: 1px solid #dcdfe6; border-radius: 4px;`；按钮 `.filter-actions .btn { height: 36px; }`。
- 分享页：`run.question` 来自 `runs` 表，只读展示，不新增写接口；输出经 Jinja2 自动转义。
- 对比报告：
  - 从 `inputs[*].snapshot_id` 定位快照；仅 `status == "valid"` 的引用解析原文；按 `snapshot_id -> selection_key` 一次性批量解析。
  - 找不到快照/键时不编造内容，仅展示原引用编号。
  - HTML 对作者与正文做 `html.escape`；Markdown 保持纯文本但压缩换行。
  - 报告元信息写入「报告版本：v2」；导出时若已有文件不含该标记，视为旧版并重新生成；包含标记时保持幂等（force=False 复用）。
- 飞书引用：展示层最多取 3 条「有效且解析到原文」的评论；`TaskService` 可选注入 `snapshot_repo`，仅当 `get_task(..., include_citation_evidence=True)`（IM/飞书回复层）才附带评论原文；默认 `get_task(task_id)` 保持 IT-41-EVD-06 契约（task JSON 不含评论正文）；未注入 `snapshot_repo` 时不改变旧行为；任务视图不落日志、不新增外部调用。
- 关键词/趋势：先按真实 ID 查；未命中再按归一化别名查（仅接受 `session_id` 为字符串且 `alias` 与查询别名一致的会话对象，防止测试替身误命中）；其余情况沿用 `场次不存在: <ref>`。
- 采集地址清空：前端不再拦截空输入；发送 `PATCH /api/v1/sessions/{sid}` `{"room_id": ""}`；后端 DEV-43 语义保持「空串 → NULL」。
- 抖音协议：
  - 优先保留旧「field 1 string + field 2 varint + field 3 string」锚定样本兼容。
  - PushFrame：field 8 = payload；field 6 = payloadEncoding；按 gzip 魔数/编码解压（gzip → zlib → 原样）。
  - Response：repeated field 1 = Message；Message：field 1 = method（UTF-8），field 2 = payload，field 3 = msgId。
  - 仅 `method` 以 `ChatMessage` 结尾（如 `WebcastChatMessage`）解析 ChatMessage。
  - ChatMessage：field 2 = User（field 1 = id varint，field 3 = nickname string），field 3 = content，field 6 = timestamp（可选），field 1 = Common（field 4 = createTime 可选兜底）。
  - 非 Chat 消息（Like/Member/Gift/Social/Ack）返回空列表；不产生垃圾弹幕。
- 抖音心跳/ACK 由直播间页面自身 JS 维护，采集器不再向页面 WS 注入裸 `b"ping"`（与 PushFrame 协议不兼容且可能触发断连）；B站/快手心跳保持原逻辑。
- 平台展示（追加修正后）：真实采集面板只读展示「当前场次平台：<中文平台名> · 采集器模式：…」，不再渲染平台下拉与切换脚本；平台在新建场次表单选择（默认抖音）；仓储层 `allowed` 不包含 `platform`，`PATCH {"platform": ...}` 返回 200 但不改变数据库值（与原 DEV-42 最小授权白名单一致）。
- 追加二（真实采集启动与雷达兼容）：
  - `parse_hotwords(row)`：`row` 为 `str` 时直接作为 JSON 文本；为 `dict` 时读取 `row.get("hotwords_json")`；其他类型返回 `[]`；`json.loads` 失败/空值返回 `[]`。
  - 浏览器渠道解析：显式 `browser_channel` 非空时原样使用；为空时 Windows 检测系统 Edge（`Program Files (x86)`、`Program Files`、`%LOCALAPPDATA%` 或 PATH）→ Chrome → `"chromium"`；构造 `launch_persistent_context`/`launch` 时 `"chromium"` 映射为 `channel=None`。
  - 抖音有头约束：`platform == "douyin"` 时实际 `headless` 固定为 `False`；若配置为 `True` 记录 WARNING 说明原因；其他平台沿用配置值。
  - 启动失败可观测：浏览器启动/持久化上下文创建抛异常时，记录 `ERROR` 日志（含平台、URL、异常摘要），`runtime.on_gap` 回调一次 `RecordingGap(collector_id, GapType.BLOCKED, started_at, reason_detail="浏览器启动失败: ...")`，`runtime` 状态为 `CollectorStatus.ERROR`；`_thread_main` 的 `finally` 不得把 `ERROR` 覆盖为 `STOPPED`（用户显式 `stop()` 仍置 `STOPPED`）。
  - 运行日志：启动日志包含平台、渠道、实际是否无头、直播间 URL；页面 `domcontentloaded` 成功后记录页面已打开；拦截到 WS 时记录 WS URL（截断）；不输出评论内容或作者昵称。

## 3. 异常与安全边界

- 不引入新的外部网络调用；抖音协议测试使用本地构造的 protobuf/gzip 帧，不访问真实直播间。
- 分享页不泄露启动令牌；报告中的评论正文做 HTML 转义，降低导出 HTML 的 XSS 风险。
- 采集地址清空不改动已有评论/批次；平台 PATCH 仍经过 `validate_update_input` 的允许平台校验；非法值 400。
- 飞书回复不记录评论正文到日志。

## 4. 测试设计与验收（TDD）

先写测试并确认未实现时失败，再实现并运行通过：

- IT-46-01 分析工作台筛选四控件统一 class + CSS 尺寸 + 按钮 36px。
- IT-46-02 分享页 QA 结论展示问题原文与回答摘要。
- IT-46-03 对比页筛选四控件统一 class + CSS 尺寸。
- IT-46-04 对比报告 HTML/Markdown 含证据评论原文与作者；旧版报告标记缺失时自动重生成；幂等仍成立。
- IT-46-05 `TaskService.get_task` 为引用附带评论原文；`format_task_result` 最多展示 3 条，第 4 条不显示。
- IT-46-06 `KeywordsAppService.get_keywords/get_trends` 接受别名并返回真实 session_id。
- IT-46-07 清空地址：前端 JS 不再拦截空值且后端 PATCH 空串后页面输入框为空。
- IT-46-08 抖音 PushFrame gzip 真协议样本解析出正确弹幕；非弹幕消息忽略；Collector 帧处理链路产出 CommentEvent。
- IT-46-09 真实采集面板只读展示当前平台（当前场次平台：<strong>抖音</strong>），无平台下拉、无切换 JS；PATCH platform 不落库（恢复只读原样，避免旧后端 + 新模板导致空下拉）。
- IT-46-10 `parse_hotwords` 接受 JSON 字符串与含 `hotwords_json` 的 dict 并解析热词；非法/空值返回 `[]`。
- IT-46-11 浏览器渠道自动解析（Edge→Chrome→chromium）与显式配置优先；抖音平台实际 headless 强制为 `False`，B站/快手保留配置。
- IT-46-12 浏览器启动异常时不向外抛未捕获异常：`on_gap` 收到 `GapType.BLOCKED` 且原因包含异常摘要，状态为 `ERROR`，日志包含「浏览器启动失败」。

回归范围：`tests/unit/test_douyin_parser.py`、`test_compare_report.py`、`test_im_commands.py`、`test_compare_im.py`、`test_keywords_service.py`、`tests/integration/test_web_p2_collection_room.py`、`test_share_api.py` 及全量 `pytest -q`。
