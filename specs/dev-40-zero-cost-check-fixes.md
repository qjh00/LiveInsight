# SpecDD：DEV-40 零费用实点检查问题修复与手册修订

> **规格驱动开发（先定可评审规格再写业务代码）文档。**
> 适用任务：DEV-40「修复 2026-12-19 零费用实点检查发现的问题，并同步修订实点测试手册」。
> 对应需求：FR-ANL-002（多场对比结果可回看）、FR-QA-001（问答面板错误可见）、DOC-MANUAL-001（实点测试手册与实现一致）。
> **状态**：已获产品负责人确认（“1、修复；2、修订”）。
> **本轮范围**：零模型调用、零数据库 schema 变更、零 API 签名破坏。

---

## 0. 需求编号与适用范围

| 编号 | 问题 | 证据 | 修复方式 |
|---|---|---|---|
| **R-40-1**（BUG-40-01） | 对比结果页整页加载/刷新时 `#progress-area` 为空，看不到“已完成 + 耗时 + 共 N 条对比结论”；进度片段端点正常 | `backup/manual-check-fake-20261219/cmp_full_page_progress_defect.html`；`compare_index` 仅传 `run_data`，`compare/_progress.html` 读顶层 `status/duration_ms/summary/item_count` | 抽出进度上下文 helper，页面路由与片段路由共用，页面路由在带 `compare_run_id` 时补齐进度上下文；整页场景 `hx_poll=False` 避免自动刷新循环 |
| **R-40-2**（BUG-40-02） | 未完成主题分析/无评论的场次在分析页点击“提问”：页面端点未捕获 `SessionNoThemeAnalysisError`（以及 `SessionNotFoundError`），触发未处理异常 500；HTMX 不替换错误响应导致页面无反馈 | `server_stdout.log` Traceback；`routes_qa.qa_panel_submit` 只捕获 `ThreadDepthError`/`ValueError` | 页面端点补齐捕获，复用 `qa_panel_context(error=...)` 在面板 `.qa-error` 中展示中文提示（HTTP 200 片段，HTMX 正常替换）；不创建运行、不调用模型 |
| **R-40-3**（DOC-40-01） | 手册 `IMP-07`、`QA-05` 预期与实际实现不一致 | 零费用实点检查 `results_summary.md` 偏差项 | 修订 `docs/指引手册.md` 对应预期与说明；在 `docs/progress.md` 追加修复与修订记录 |

- **输入**：对比页 `GET /compare?room_id=...&compare_run_id=...`；问答面板提交 `POST /qa/ask` 表单（`question`、`session_id`、`from_at`、`to_at`）。
- **输出**：R-40-1 页面首屏进度区含状态/耗时/摘要/结论数；R-40-2 返回整块 `analysis/_qa_panel.html`，含 `.qa-error` 提示与既有历史；R-40-3 文档与实现一致。
- **业务规则**：不改变对比/问答的领域语义（QA 仍要求已有 `succeeded` 主题分析；空评论场次的 empty 主题分析不视为已完成）；错误提示不暴露堆栈、令牌、内部路径；不新增模型调用。
- **异常与安全边界**：`from_at`/`to_at` 非法仍提示刷新重试；`ThreadDepthError`/`ValueError` 原有提示保持；全部模板输出自动转义，不使用 `|safe`。
- **非目标**：不新增对比取消、不调整主题/问答提示词、不改评估口径、不改真实采集、不改飞书、不提交或发布代码。

## 1. 验收标准

1. 对比：提交后整页带 `compare_run_id` 加载，`#progress-area` 出现 `data-status="succeeded"`、`已完成`、`耗时`、`共 N 条对比结论`，且无 `location.reload()`；片段端点 `/compare/{id}/progress` 行为不变。
2. 问答面板：未完成主题分析场次、空评论场次（empty 主题态）、不存在场次提交均返回 HTTP 200 面板片段，展示 `.qa-error` 中文提示，不产生回答/轮次，不出现 500/Traceback。
3. 既有对比/问答/页面测试全部通过；手动复测无回归。
4. `docs/指引手册.md` 的 IMP-07、QA-05 与实测行为一致；`docs/progress.md` 记录修复与复验结果。

## 2. TDD 测试设计（先红后绿）

| 测试文件 | 新增用例 | 覆盖 | 修复前预期 |
|---|---|---|---|
| `tests/integration/test_compare_web.py` | `test_full_page_resume_renders_progress_status` | R-40-1 | 失败（无 `data-status="succeeded"`/耗时/结论数） |
| `tests/integration/test_web_qa_panel.py` | `test_submit_without_theme_analysis_shows_error`、`test_submit_empty_theme_session_shows_error`、`test_submit_unknown_session_shows_error` | R-40-2 | 失败（页面端点 500） |

正常、异常、安全边界：
- 正常：既有 QA 提问与多轮、既有对比轮询/结果/导出回归；
- 异常：无主题分析、空评论（empty）主题态、未知场次；
- 安全：错误以转义文本写入 `.qa-error`，不输出异常堆栈/令牌。

## 3. 涉及文件

- `src/liveinsight/api/routes_compare.py`：新增 `_progress_context()`，`compare_index` 与 `compare_progress` 共用。
- `src/liveinsight/api/routes_qa.py`：`qa_panel_submit` 捕获 `SessionNotFoundError` / `SessionNoThemeAnalysisError`。
- `tests/integration/test_compare_web.py`、`tests/integration/test_web_qa_panel.py`：新增回归测试。
- `docs/指引手册.md`：修订 IMP-07、QA-05 与修订说明。
- `docs/progress.md`：追加 DEV-40 修复与复验记录。
