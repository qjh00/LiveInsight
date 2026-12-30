# DEV-45 实点测试 UI 修复规格

- 来源：产品负责人 2026-12-24 实点测试反馈（6 项）
- 范围：仅前端模板/样式/HTMX 片段与只读上下文；无数据库 schema 迁移、无 Prompt/模型变更、无真实数据修改。
- 原则：SpecDD + TDD；先写失败测试再实现；不删除/弱化既有有效断言（被新需求取代的旧断言更新为新验收口径）。

## R-45-01 场次管理筛选控件统一尺寸

- 输入：`/` 场次管理筛选条的平台、创建时间（起）、创建时间（止）、数据类型控件。
- 规则：四个控件统一使用同一 class（`filter-control`），统一宽度、高度、内边距、字体、边框圆角；操作按钮同高对齐。
- 验收：HTML 四个控件均带 `filter-control`；CSS 对该 class 明确统一 `width/height/padding/font-size`；按钮同高。

## R-45-02 场次列表行统一两行格式

- 规则：每行统一为两行结构，与“真实评论演示场 · 美妆护肤”一致：
  - 第一行：`名称` +（有别名时）别名 chip + `平台 · 房间 room_id · 创建 YYYY-MM-DD`（无房间时省略房间段）+ `ses_...`；
  - 第二行：`N 条评论 · N 个批次 · 更新 YYYY-MM-DD HH:MM` + `主来源：<标签>`。
- 验收：每行包含 `.session-line-primary` 与 `.session-line-secondary`，顺序正确；`主来源` 不出现在第一行；缺别名/缺房间时不出现空占位或错位。

## R-45-03 新建场次置顶与别名文案

- 规则：`/` 页面「新建场次」表单位于场次列表与筛选条上方；列表区域标题为「场次列表」；「好记别名（选填）」改为「别名（选填）」，字段名仍为 `alias`，提交行为不变。
- 验收：HTML 中 `session-create-form` 位于 `session-filter`、`session-list` 之前；页面不出现「好记别名」；接口与创建跳转保持不变。

## R-45-04 数据与评论页功能顺序

- 规则：当前场次页面从上到下依次为：
  1. 场次名称/信息（`session-header`）
  2. 上传结果横幅（如有）
  3. 评论概览（`comment-overview-card`）
  4. 上传评论文件（`upload-card`）
  5. 真实采集（`collector-card`）
  6. 采集中概览（`collection-overview-card`）
  7. 实时雷达（`radar-card`）
  8. 导入与采集批次历史（`batch-history-card`）
  9. 最近评论（`recent-comments-card`，定高滚动）
- 验收：上述顺序在 `/data?session_id=<sid>` 的 HTML 中严格成立；空评论引导位于场次名称后、评论概览前。

## R-45-05 采集中概览去重并仅展示当前场次

- 规则：
  - `/data` 只渲染一个「采集中概览」标题/状态区，不出现重复标题、重复提示或「跨场次」字样；
  - 展示只针对当前场次的直播间：场次在采集中时显示当前场次目标直播间、平台、采集状态、评论产出、空档；空闲时显示“该场次当前没有正在采集的直播间”提示；
  - 其他场次的活跃采集不得出现在当前场次页面；HTMX 轮询请求必须带 `session_id`；
  - `/collections/overview-panel?session_id=<sid>` 返回当前场次片段；未知场次返回 200 友好空态，不 500、不泄露其他场次信息。
- 验收：当前场次 + 另一场次同时活跃时，当前场次页面只出现当前场次的直播间与数据；片段与首屏口径一致；`采集中概览` 仅出现一次。

## R-45-06 移除场次列表上下按钮与最近评论定高滚动

- 规则：
  - 场次列表保留固定高度与原生滚动条（`max-height: 420px; overflow-y: auto`），删除「向上」「向下」按钮及相关滚动 JS；
  - 最近评论容器固定高度（如 360px）并 `overflow-y: auto`，内容超出后可上下滚动；空态同样位于该容器内。
- 验收：`/` 不出现 `session-scroll-up/down`、`scrollSessionList`；`/data` 的 `#recent-comments` 带 `recent-comments-scroll`，样式明确固定高度与纵向滚动。

## 非目标与安全边界

- 不改 API 业务语义、数据库、鉴权、Prompt、模型；不引入真实采集访问；不新增第三方前端依赖（继续使用现有 HTMX）。
- 不泄露启动令牌、全局采集地址或非当前场次数据；模板不使用 `|safe`。

## 自动化测试映射

- `tests/integration/test_dev45_manual_ui_fixes.py`：IT-45-UI-01～08（先红后绿）。
- 同步更新受新需求取代的 DEV-41/42 旧断言：`test_web_session_data_split.py`、`test_web_p2_session_guidance.py`、`test_web_ia_navigation.py`、`test_web_data_and_workbench.py`。

## TDD 与实现记录

- 红灯：`backup/dev-45-ui-20261224/red.txt` 8 failed（实现前新用例全部按预期失败）。
- 绿灯：`backup/dev-45-ui-20261224/green.txt` 8 passed；相关前端测试含 DEV-45 与数据拆分 25 passed（26.87s）。
- 改动文件：`manage.html`（控件类、两行结构、新建置顶、别名、移除上下按钮/JS）、`data_home.html`（顺序、定高评论、单行当前场次概览容器）、`routes_pages.py`（`_collection_overview_context`、`/collections/overview-panel?session_id=` 改为当前场次语义）、新增 `sessions/_session_collector_overview.html`、删除已无引用的 `sessions/_global_collectors.html`。
- 全量回归：`pytest -q` → **1849 passed, 2 warnings in 321.69s（0 failed / 0 skipped）**（`backup/dev-45-ui-20261224/full_pytest.txt`）；相关前端回归 152 passed in 164.89s（`related_all_green.txt`）。
- 非目标遵守：无 schema/Prompt/模型/API 业务语义变更；无真实采集访问；无提交/推送/发布。
