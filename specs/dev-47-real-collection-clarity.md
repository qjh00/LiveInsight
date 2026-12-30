# DEV-47：真实采集板块清晰度与同用户识别修复

- 状态：已确认（产品负责人 2026-12-28 回复“三项都进行修复”）
- 范围：`/data` 最近评论展示口径、真实采集评论脱敏用户号稳定性、采集批次状态与历史遗留 `processing` 清理
- 对应测试：`tests/integration/test_dev47_real_collection_clarity.py`（IT-47-01～03，先红后绿）
- 不涉及：真实直播间联网测试、模型提示词、飞书、分享、对比报告

## 1. 背景

真实采集实测后产品负责人提出三项问题并确认全部修复：

1. 页面最近评论只看到十来条，但采集器显示评论产出 700 条；
2. 真实昵称脱敏成 `用户XXXX` 后，是否能区分哪些评论是同一个用户所发；
3. 停止采集后批次历史仍显示“处理中”。

实测结论：最近评论面板默认只取最新 15 条；`用户XXXX` 由昵称 4 位十六进制哈希生成，存在哈希碰撞和改名变号；采集中批次状态本就为 `processing`，`accepted_rows` 仅在停止收尾写回，且批次历史不随停止自动刷新；修复前失败留下的旧批次永久停留在 `processing`。

## 2. 需求与验收规则

| 编号 | 需求 | 影响文件 | 规则与验收标准 |
| --- | --- | --- | --- |
| R-47-01 | 最近评论明确展示“最新 N 条 / 场次共 M 条”，并支持加载更多 | `api/routes_pages.py`、`web/templates/sessions/data_home.html`、`web/templates/sessions/_recent_comments.html` | 默认 `recent_limit=15`；`/data?recent_limit=N` 与 `/sessions/{sid}/recent-comments?limit=N` 共用同一归一化规则：非数字/小于 15 → 15，最大 1000；摘要显示 `最新 {实际展示条数} 条 / 场次共 {总数} 条`；总数大于已展示条数且未达上限时显示「加载更多」链接，点击后以更大 limit 重新加载 `/data`（新 limit = `min(总数, max(limit+15, limit*2), 1000)`）；已展示全部或达到上限时不显示加载更多。采集中自动轮询片段保持当前 limit。 |
| R-47-02 | 有 `author_id` 的评论使用按 `author_id` 生成的稳定脱敏用户号，避免昵称哈希碰撞和改名变号；历史评论迁移回填 | `domain/identity.py`、`adapters/db/repositories.py`、`adapters/db/alembic/versions/0015_stable_author_pseudonym.py` | `mask_author_name(name, author_id=None)`：`author_id` 非空时取 `sha256("author_id:" + trim(author_id))` 前 8 位大写十六进制，返回 `用户XXXXXXXX`；同一 `author_id` 不因昵称变化而变号；不同 `author_id` 即使昵称相同也不同号；无 `author_id` 时保持原昵称 4 位哈希规则（上传/旧兼容）。评论入库调用传 `author_id`。迁移 0015 将所有 `author_id` 非空的现有评论 `author_name_masked` 回填为新规则，无 `author_id` 的行保持不变；降级时按原昵称 4 位规则恢复。 |
| R-47-03 | 采集批次状态清晰可信：启动清理无主 `processing` 批次；后台启动失败自动结束为 `failed`；停止后页面自动刷新批次历史 | `adapters/db/repositories.py`、`app.py`、`application/collection.py`、`adapters/collector/playwright_collector.py`、`web/templates/sessions/_collector_panel.html`、`web/templates/sessions/data_home.html` | 新增 `SqlImportBatchRepository.fail_stale_processing()`：把所有 `status='processing'` 批次改为 `status='failed'`、`error_summary` 记录“采集中断（服务重启…）”，返回更新行数；`create_app` 在数据库引擎创建后调用并记录日志。`CollectionAppService._on_gap` 收到 `GapType.BLOCKED`（浏览器启动失败/导入失败/页面导航失败）时落库空档后，将活跃采集移出并把批次 `finish(status='failed', error_summary='采集启动失败：...')`；普通 `DISCONNECTED` 空档不结束批次。Playwright 页面导航失败改为 `GapType.BLOCKED`。停止采集按钮改为前端 `stopCollection(event)` 调用停止 API，成功后 `window.location.reload()` 刷新页面（批次历史、采集概览、最近评论同步更新），失败时显示错误并恢复按钮。 |

## 3. 测试设计（TDD）

- IT-47-01：20 条评论时首屏显示 `最新 15 条 / 场次共 20 条`、15 行、含 `recent_limit=20` 的加载更多链接；`recent_limit=20` 显示 20 行且无加载更多；片段 `?limit=20` 返回 20 行与相同摘要；非法 limit 回退 15。
- IT-47-02：同一 `author_id` 不同昵称生成同一 8 位脱敏号；不同 `author_id` 同昵称生成不同脱敏号；无 `author_id` 保持旧 4 位规则；迁移 0015 对历史 `author_id` 非空评论回填新格式，无 `author_id` 不变，重复升级幂等。
- IT-47-03：
  - 启动前数据库存在 `processing` 批次与 `done` 批次，`create_app` 后 `processing` → `failed`（原因含服务重启/中断），`done` 不变；
  - `CollectionAppService._on_gap(BLOCKED)` 后批次 `failed`、错误摘要含原因、活跃列表清空、空档留存；`DISCONNECTED` 不结束批次；
  - 模板含 `stopCollection`、停止按钮 `data-collector-id`，成功后调用 `window.location.reload()`。

## 4. 安全与边界

- 脱敏号仍为不可逆哈希伪匿名标识；原始昵称继续仅存数据库、不由页面输出。
- 不改动历史快照与报告内容；新评论与迁移后的评论列表使用稳定脱敏号。
- 启动清理只针对数据库中无活跃采集器对应的历史 `processing` 批次（应用重启时内存活跃采集必为空）。
- 自动化测试不访问外网、不调用真实模型。
