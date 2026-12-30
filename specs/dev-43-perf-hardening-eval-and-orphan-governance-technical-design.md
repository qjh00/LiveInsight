# DEV-43 性能收口、低风险加固、评估基建与历史孤儿治理增量技术方案（实现前评审版）

> 对应需求规格：[dev-43-perf-hardening-eval-and-orphan-governance-round.md](file:///E:/AI/AI-Portfolio/LiveInsight/specs/dev-43-perf-hardening-eval-and-orphan-governance-round.md)（Q-43-1～Q-43-8 已于 2026-12-20 确认按推荐方案执行，见 D-43-1～D-43-8）。
> 对应验收：规格 §7.3 A-43-01～A-43-25。
> **状态：技术方案草稿，待产品负责人确认后进入 TDD（测试驱动开发）实现。** 本阶段**不修改业务代码、Prompt（提示词）、模型或数据库**。
> 架构原则：沿用 FastAPI + Jinja2/HTMX + SQLAlchemy Core + SQLite 分层（domain 纯规则 / application 编排 / adapters 基础设施 / api 路由 / web 模板），不引入新框架、新依赖、新表；默认零 schema（数据库表结构）迁移；零真实模型调用。

---

## 1. 已确认决策与技术落地摘要（D-43-1～D-43-8）

| 决策 | 确认结果 | 技术落地方式 |
|---|---|---|
| D-43-1 | `/` 批次计数保持 `min(总批次数, 200)` | 新增 `SqlImportBatchRepository.count_by_sessions(session_ids, cap=200)`，一次 `GROUP BY session_id` 聚合，Python 侧取 `min(count, cap)`；`_session_list_rows` 改为消费该映射，消除 N+1（列表 N 行额外查 N 次数据库） |
| D-43-2 | `/analysis` 先零 schema 优化；不达标再报批索引迁移 | T3 先在数据集 A 做 SQL 级剖析与零 schema 优化（候选场次收窄 + 复用/合并可证明等价的查询）；若中位仍 >31.7 ms 或高于实现前基线，停止并提交 `comments(session_id, source_type)` 覆盖索引方案与实测证据，获确认后才新增 `0014` 迁移 |
| D-43-3 | 合规关闭态隐藏全局 `LIVEINSIGHT_COLLECTOR_ROOM_URL` 及“全局配置”来源 | `_collector_panel_context` 在 `gate_enabled=False` 时不读取/不输出全局值，来源只在“当前场次/未设置”间取值；模板门禁关闭分支不渲染全局地址；`/data` 与 `/sessions/{sid}/collector` 片段共用同一上下文；活跃采集实例分支不变 |
| D-43-4 | `PATCH {"room_id": ""}` 清空为 `NULL`，响应 `room_id=null` | 路由继续跳过空串的地址校验；`SessionAppService.update` 把 `room_id == ""` 识别为“显式清空”并写成 `None`，绕开现有 `v is not None` 过滤；`PATCH {"room_id": null}` 与缺省仍为“不修改”；仓储白名单写入 `NULL` |
| D-43-5 | 评估隔离小分块（69 条稳定 5 块）+ 校正夹具 `evidence_keys`，不改 demo 与产品默认 | `eval_golden.py` 使用 `AnalysisSettings(chunk_target=14)`（5 块 × 14 条，范围 1–14/15–28/29–42/43–56/57–69），`PromptLoader` 真实装配，`ReportAppService.data_dir` 指向临时目录；4 个夹具证据键改为 1..69 且落在对应块内；恢复 `chunk3_fail` 为缺第 3 块（块 1、2 成功） |
| D-43-6 | DEV-39 预算先审计后统一口径，不改历史原始产物 | 只读审计脚本汇总 `backup/dev-39-20261219/results/*.json` 中全部 `usage` 字段，形成对账表解释 8,925,886 与 9,031,915 差异；在 `docs/09-evaluation-report.md` 写入口径说明与唯一计费口径；不改历史 JSON，不可还原处标“不可核对” |
| D-43-7 | 孤儿仅白名单两类，只读审计→备份→事务精确删除；真实库执行前再确认 | 新增 `scripts/cleanup_orphan_rows.py`：默认只读审计；`--execute` 强制在线备份+校验+`orphans_dump.json`，单事务 `DELETE ... WHERE NOT EXISTS`，行数/完整性/外键复核失败回滚；白名单外违规只报告；真实库执行前再次 dry-run 并等确认 |
| D-43-8 | 固定数据集 A 硬门禁 + 当前库冒烟，实现前补测旧基线 | 新增 `backup/dev-43-perf/measure_perf_dev43.py`（临时 DB 副本 + 1 预热 + 5 次中位 + SQL 计数 + 原始样本）；T0 产出 `baseline.txt`，实现后产出 `final.txt`，对 `/`、`/` 筛选组合、`/analysis`、`/compare`、`/data`、采集片段同口径对比 |

---

## 2. 现有实现定位与约束

### 2.1 需求—代码—缺口定位

| 需求 | 现有实现（位置） | 现状问题/缺口 | 可复用能力 |
|---|---|---|---|
| R-43-01 批次计数 | `api/routes_pages.py` `_session_list_rows`（L355-L384）每场次调用 `SqlImportBatchRepository.list_by_session(sid, limit=200)`；`data_home_page`（L399-L467） | N+1：29 场 31 条 SQL（列表 1 + 来源统计 1 + 批次 29） | `SqlImportBatchRepository` 现有 SQLAlchemy `sa.table` 写法、`ix_import_batches_session(session_id)` 索引 |
| R-43-03 `/` 筛选 | `data_home_page` L441-L445；`api/session_view_helpers.py` `parse_filter_params` / `session_matches_filters` / `filter_sessions`（L111-L183） | 先取最多 500 场 → 对全部统计来源 → Python 过滤 → 前 50；平台/时间可前置评估但未前置 | 现有纯函数筛选语义与白名单；`source_type_counts` 支持任意 ID 集合 |
| R-43-02 `/analysis` 主来源 | `api/routes_analyses.py` `analysis_index`（L252-L452）：`session_repo.list(500)` → `comment_repo.source_type_counts(全部)` → `primary_map` → `filter_sessions[:50]`；当前场次不在计数集合时补查 1 次 | 29 场时 `/analysis` 中位 35.7 ms / 33 SQL（DEV-42 T0），高于 DEV-41 目标（≤24.4×1.30=31.7 ms）；`comments` 无 `(session_id, source_type)` 覆盖索引 | `source_type_counts` 单条 `GROUP BY session_id, source_type`；`_session_option`、`primary_source_from_counts`、`session_matches_filters` 均纯函数 |
| R-43-04 清理脚本路径 | `scripts/cleanup_test_sessions.py` `_resolve_under_project`（L150-L156）、`list_candidates`（L342-L375）、`load_manifest`（L380-L445）、`run_preview`（L559-L595）、`run_execute`（L696）、`main`（L917-L935） | `_resolve_under_project` 仅拼接相对路径，绝对路径/`..` 可逃出项目根；`list_candidates` 先读库后解析输出路径；`run_preview` 后置解析 `--output` | 现有退出码 0/1/2/3、`ManifestError`、备份/审计/报告逻辑全部复用 |
| R-43-05 关闭态采集卡 | `routes_pages.py` `_collector_panel_context`（L133-L180）；`web/templates/sessions/_collector_panel.html`（L31-L66 关闭分支、L92-L98 全局地址提示） | 关闭态 `raw_target` 回退到全局 `collector_room_url`，来源显示“全局配置（LIVEINSIGHT_COLLECTOR_ROOM_URL）”；context 无条件带 `global_room_url`/`collector_room_url` | 现有 gate 分支、`platform_supported`、`saved_room_url`、未知场次 200 降级、活跃实例分支均不变 |
| R-43-06 PATCH 空串 | `api/routes_sessions.py` `update_session`（L144-L184）；`application/sessions.py` `update`（L131-L150）；`adapters/db/repositories.py` `SqlSessionRepository.update`（L126-L135） | 路由对 `""` 跳过校验；服务层 `sanitized = {k:v ... if v is not None}` 会丢弃 `None`；现状 `""` 直接落库，库内存在 `NULL` 与 `""` 两种“未设置” | `normalize_room_if_address_like` 仍用于非空输入；`exclude_unset=True` 区分缺省与显式值；仓储 `allowed` 已含 `room_id` |
| R-43-07 评估脚本 | `scripts/eval_golden.py` `_build_client`（L87-L182）、`run_scenario`（L189-L294）、`main`（L301-L361）；`tests/fixtures/golden/*.json` | 提交 202 后不轮询；未传 `prompt_loader` 导致指纹字段为空；`QAAppService` 传入 pydantic `Settings` 而非 `AnalysisSettings`；`ReportAppService.data_dir` 指向真实 `data/`；69 条 demo 只分 1 块，夹具按 5 块写且含 `c000080+` 等无效键；`chunk3_fail` 实际缺的是第 1 块；始终退出 0 | `FakeModelGateway`、内存 SQLite + `StaticPool`、`dbm.metadata.create_all`、现有路由集合、从 `runs` 读观测字段 |
| R-43-08 孤儿数据 | 当前库只读盘点：`PRAGMA foreign_key_check` 共 6 条（`run_chunks` 缺 `runs` 2 行；`snapshot_comments` 缺 `snapshots` 4 行）；其他父子关系孤儿计数为 0；`PRAGMA integrity_check=ok` | 无治理工具；`cleanup_test_sessions.py` 的 `ORPHAN_QUERIES` 只做测试场次删除后的核对，不提供全库孤儿备份/清理 | SQLite 在线备份（`Connection.backup`）、`PRAGMA foreign_key_check`/`integrity_check`、`sha256_file`、工作区 `backup/` 约定 |

### 2.2 既有约束与基线（实现时必须兼容）

- **测试基线**：全量 `pytest` **1785 passed**（2 个第三方 `lark_oapi` warning）；18 个评估/判分/Prompt 契约文件 **247 passed**；本轮新增测试后只增不减、不修改既有断言预期。
- **数据库**：主库 `data/liveinsight.db` SHA-256 `11e381b5114dbd60c22d477dcfda04231beb76b283ba632991da8d40597eabb2`；当前 5 场/14,997 评论/211 批次；性能数据集 A = `backup/cleanup-test-data/20261220-041635/liveinsight.db`（29 场/15,302 评论/233 批次）的临时副本。
- **既有页面测试约定**：`/` 不承载采集面板；`/data` 合规关闭必须保留“真实采集功能未启用”；片段未知场次 200 降级；模板禁用 `|safe`；`PATCH platform` 不落库（Q-42-01 修复结果）。
- **采集/场次测试约定**：`test_web_p2_collection_room.py` 覆盖保存/开始 JS、地址规则、`custom` 平台、gate 开关；`test_sessions_api.py` 覆盖 PATCH 字段/别名/权限；既有 `room_id=""` 行为相关断言若与 D-43-4 冲突，需按规格更新为“清空为 NULL”并在测试/文档中注明（不放宽其他断言）。
- **脚本测试约定**：`tests/unit/test_cleanup_test_sessions_script.py` 现有参数/清单/退出码断言保持；新增路径边界用例。
- **AI 约定**：不改 `prompts/`、`registry.yaml`、`src/liveinsight/application/analysis_pipeline.py` 与模型网关；评估仅 `FakeModelGateway`；不得宣称效果提升。
- **环境约定**：所有备份/临时副本写工作区 `backup/`，不写 C 盘；测量同机同解释器同轮对比；不提交/推送/部署。

---

## 3. 增量技术方案

### 3.0 改动矩阵（文件 → 变更类型）

| 文件 | 变更 | 对应需求 |
|---|---|---|
| `src/liveinsight/adapters/db/repositories.py` | 新增 `SqlImportBatchRepository.count_by_sessions` | R-43-01 |
| `src/liveinsight/api/session_view_helpers.py` | 新增候选前置筛选纯函数（平台/创建时间） | R-43-03 |
| `src/liveinsight/api/routes_pages.py` | `/` 行批次计数改为批量映射；筛选改为候选前置 + 按需统计来源；采集卡上下文 gate 关闭收敛 | R-43-01/03/05 |
| `src/liveinsight/api/routes_analyses.py` | `/analysis` 候选前置/按需统计与可证明等价的查询收敛 | R-43-02 |
| `src/liveinsight/api/routes_sessions.py`、`src/liveinsight/application/sessions.py` | `PATCH room_id=""` 显式清空为 `NULL` | R-43-06 |
| `src/liveinsight/web/templates/sessions/_collector_panel.html` | 关闭态只展示当前场次来源/未设置（不改开启态与活跃态结构） | R-43-05 |
| `scripts/cleanup_test_sessions.py` | `_resolve_under_project` 增加根内边界校验与前置校验 | R-43-04 |
| `scripts/eval_golden.py`、`tests/fixtures/golden/*.json` | 终态轮询/超时/PromptLoader/隔离目录/期望断言/退出码；证据键校正；`chunk3_fail` 改缺块 3 | R-43-07 |
| `scripts/cleanup_orphan_rows.py`（新增） | 孤儿只读审计/备份/事务清理/报告 | R-43-08 |
| `src/liveinsight/adapters/db/alembic/versions/0014_*.py`（**仅 D-43-2 门禁批准后**） | 仅新增 `comments(session_id, source_type)` 覆盖索引，可 downgrade | R-43-02（条件） |
| `backup/dev-43-perf/`、`backup/dev-43-tdd/`、`backup/dev-43-pre/`、`backup/dev-43-eval-audit/` | 基线/探针/红绿日志/对账脚本与结果（工作区，非产品代码） | 全部 |
| `tests/unit/*`、`tests/integration/*`（新增/扩展） | TDD 测试（见 §5） | 全部 |

> 不改：`domain/` 规则（`session_rules` 除必要测试外不动）、`config.py` 字段、`application/analysis.py` / `analysis_pipeline.py` / `qa.py` 生产逻辑、`prompts/`、`data/golden_questions.json`、历史原始评估 JSON。

---

### 3.1 R-43-01 `/` 批次计数批量聚合

#### 设计

1. **仓储方法**（`SqlImportBatchRepository`）：
   ```python
   def count_by_sessions(self, session_ids: Iterable[str], cap: int = 200) -> dict[str, int]:
       ids = list(dict.fromkeys(sid for sid in session_ids if sid))
       if not ids:
           return {}
       with self._engine.connect() as conn:
           rows = conn.execute(
               sa.select(self._t.c.session_id, sa.func.count())
               .where(self._t.c.session_id.in_(ids))
               .group_by(self._t.c.session_id)
           ).all()
       return {sid: min(int(cnt or 0), cap) for sid, cnt in rows}
   ```
   - 空 ID 集合直接返回 `{}`，**不发 SQL**。
   - 语义等价：旧逻辑 `list_by_session(sid, limit=200)` 按 `imported_at DESC` 取最多 200 条，`len(batches)` 即 `min(总数, 200)`（D-43-1）；新逻辑 `min(count, cap)` 完全一致；无批次场次不在结果中，调用方 `get(sid, 0)`。
   - 绑定参数上限：调用方来源只有 `/` 最终展示的 ≤50 个场次 ID（远低于 SQLite 999/32766 参数上限），无需分批；方法 docstring 写明输入上限假设。
   - 不新增索引：`ix_import_batches_session(session_id)` 已存在，分组计数可走该索引。

2. **路由改造**（`routes_pages._session_list_rows`）：
   - 签名扩展为 `_session_list_rows(request, sessions, *, raw_counts=None, batch_counts=None)`。
   - 若 `batch_counts is None`：内部调用 `SqlImportBatchRepository(engine).count_by_sessions([s.session_id for s in sessions])`；若传入则直接使用（`data_home_page` 一次调用传入）。
   - 行内 `batch_count = batch_counts.get(s.session_id, 0)`；其余字段不变。
   - 其他调用方（若存在）不传 `batch_counts` 时自动获得批量能力、行为不变。

3. **`/` 预期 SQL 条数**：无筛选 = 3（场次列表 + 来源统计 + 批次聚合）；带 `session_id` 参数解析当前场次 = 4（调用 `repo.get` 时为兼容“当前场次不在前 500/前 50 补偿”逻辑保持，见 3.2 说明）。与展示场次数 5/29/50 无关。

#### TDD 测试要点
- 仓储单测（新建 `tests/unit/test_import_batch_counts.py` 或并入仓储单测）：
  - 0/1/多场次混合、无批次场次 → 缺失键；多批次正确计数；
  - `cap=200` 边界：构造 200、201、250 条批次 → 分别输出 200/200/200；`cap` 可传小值单测（如 3）；
  - 空列表/仅空串/重复 ID → 不执行 SQL（SQLAlchemy `before_cursor_execute` 计数为 0）、结果去重；
  - 与旧实现逐场对照：对测试库 `list_by_session(sid, limit=200)` 长度 == `count_by_sessions([sid])[sid]`（含 >200 场景）。
- 集成测试（`tests/integration/test_web_session_filters.py` 扩展或新建 `test_web_home_batch_counts.py`）：
  - `/` 页面各行 `batch_count` 与数据库实际 `min(total,200)` 一致；
  - 5 场与 29 场夹具（测试构造，不依赖真实库）SQL 计数差为固定值（无 N+1）；断言 `/` 无筛选 SQL ≤5；
  - 0 场次/空库/仅有场次无批次页面正常（A-43-03/04）。

---

### 3.2 R-43-03 `/` 筛选查询收口

#### 语义参考（必须逐项保持）
现有语义：`all_sessions = session_repo.list(limit=500)`（`updated_at DESC`）→ `raw_counts` 全量 → `primary_map` → `filter_sessions` 按 `platform` → `created_at ∈ [from_ts, to_ts)` → `data_type == primary_source(或 none)` 顺序过滤（保持原顺序）→ `[:50]`。`parse_filter_params` 的非法/未知值忽略与错误提示、`had_any_sessions=bool(all_sessions)`、缺省当前场次取 `all_sessions[0]` 均不变。

#### 设计

1. **纯函数**（`session_view_helpers.py`）：
   ```python
   def session_matches_candidate_filters(session, parsed: dict) -> bool:
       # 仅 platform + created_at 本地自然日区间；不读取 primary_map
   def candidate_sessions(sessions: list, parsed: dict) -> list:
       return [s for s in sessions if session_matches_candidate_filters(s, parsed)]
   ```
   与 `session_matches_filters` 共享同一判断分支（后者可调用前者再判 `data_type`，保持单一规则来源），不改变后者对外的函数签名与行为。

2. **`data_home_page` 查询编排**：
   ```python
   parsed = parse_filter_params(platform, date_from, date_to, data_type)
   candidates = candidate_sessions(all_sessions, parsed)          # 0 SQL，顺序不变
   if parsed["data_type"]:
       # 需要在截断前对候选集合分类
       raw_counts = _source_counts(request, [s.session_id for s in candidates])
       primary_map = _primary_map_from_counts(raw_counts)
       matched = filter_sessions(candidates, primary_map, parsed)[:50]
   else:
       matched = candidates[:50]
       raw_counts = _source_counts(request, [s.session_id for s in matched])
       primary_map = _primary_map_from_counts(raw_counts)
   batch_counts = SqlImportBatchRepository(engine).count_by_sessions(
       [s.session_id for s in matched]
   )
   session_rows = _session_list_rows(
       request, matched, raw_counts=raw_counts, batch_counts=batch_counts
   )
   ```
   - **等价性证明**：平台/日期条件只依赖场次字段，与评论计数无关，前置不改变集合与顺序；`data_type` 分支仍在全部候选上完成分类后才截断前 50；无 `data_type` 时行展示只需命中场次（前 50）的计数与标签，故只统计它们；`has_any_sessions`、提示文案、`current` 解析不变。
   - 边界：候选为空 → `source_type_counts([])` 与 `count_by_sessions([])` 均 0 SQL；`data_type="none"` 仍按 `primary_map.get(sid) or "none"` 命中无评论场次（因这些场次无计数键）。
   - `session_id` 当前场次解析：`resolve_session` 保留现有逻辑（显式 id 调用 `repo.get`）；不影响展示行。

3. **SQL 条数**：列表 1 + 来源统计 0/1 + 批次聚合 0/1 + 可选 `repo.get` 1；不随场次数线性增长，且不高于实现前（旧实现固定 2 条 + N 条批次查询）。

#### TDD 测试要点
- 纯函数单测：`candidate_sessions` 对平台、起止日期（含当日左闭右开、跨日、空值、非法忽略）逐项断言，与 `session_matches_filters` 在无 `data_type` 时等价。
- 对照矩阵测试：构造多场次（不同平台、不同 `created_at`、不同来源组合/并列/无评论）测试库，用旧算法（测试内复刻：全量 `source_type_counts` + `filter_sessions` + `list_by_session`）作参考，逐参数组合断言页面场次 ID 顺序、`comment_count`、`batch_count`、`primary_source_label`、提示与当前场次完全一致：
  - 单参数：`platform`（合法/未知）、`date_from`/`date_to`（合法/非法/倒置）、`data_type`（live/upload/mock/other/none/未知）、`session_id`（存在/不存在/不在前 50/不在前 500）；
  - 组合：平台+日期、平台+`data_type`、日期+`data_type`、三者组合；
  - 截断：>50 场次时顺序与前 50；空库/无匹配。
- 性能/查询计数：见 §4；单测内 SQL 计数只断言“与场次数无关 / ≤固定值”，不写脆弱时间断言。

---

### 3.3 R-43-02 `/analysis` 主来源统计性能

#### 现状剖析计划（T3 第一步，只读探针）
- 在数据集 A 临时副本上，用 `backup/dev-43-perf/profile_analysis_dev43.py`（新，工作区）通过 SQLAlchemy `before/after_cursor_execute` 记录每次请求每条 SQL 的耗时与文本摘要，输出前 N 条（脱敏，不打印参数值中的评论文本），落 `backup/dev-43-perf/profile_analysis_before.txt`。
- 目标：量化 33 条 SQL 的构成（重点区分 `source_type_counts` 与其余固定查询的耗时占比），作为零 schema 优化选择依据。

#### 零 schema 优化方案（按剖析结果落其一或组合，均须语义等价）
1. **候选前置 + 按需统计**（与 R-43-03 同一纯函数）：
   - `candidates = candidate_sessions(all_sessions, parsed)`；
   - `data_type` 存在：对候选统计来源（必须分类后才能截断）；否则只对 `matched[:50]` 统计来源；
   - 当前场次 `current` 若存在且不在已统计集合内，沿用现有补查 `source_type_counts([current.session_id])`；
   - `current_mismatch`、`session_options`（不匹配时置顶）、`primary_map` 计算方式不变；当前场次无 run 时 `total_in_range = sum(raw_counts[csid].values())` 需要当前场次计数：若 `current` 不在 `matched` 内也已在补查中覆盖；若在则直接有值。
   - 修正实现顺序注意：现逻辑先 `matched_sessions[:50]` 再解析 `current`；改造后须保证 `current` 的计数在 `total_in_range`/`primary_map` 使用前已就绪（补查逻辑保留，测试覆盖“当前场次不在前 50/前 500”）。
2. **去重/复用可证明等价的查询**（严格限定在 `/analysis` 页面自身，且仅当剖析显示其为显著耗时或重复）：
   - `current` 若来自 `all_sessions`（默认取 `matched[0]` 或 `session_id` 恰好已加载）时，复用已加载对象避免重复 `repo.get`；
   - 当前场次无 run 时范围统计已复用 `raw_counts`（现状已是），不得再发 `count_range`；
   - 若 `_action_items_panel_context` / `hotwords_insight_context` / `qa_panel_context` 在无数据（0 行动项、0 热词、无 insight、无问答线程）时产生可合并/可省略的等价空查询，仅在断言页面输出完全一致且不改变组件语义的前提下减少查询；不删除任何面板功能。
3. **不采用的方案**：不改 `comments` 表/字段、不加物化表（预计算表）/进程缓存、不改变评论统计口径（`source_type_counts` 对所有 `source_type` 原样计数）、不延迟加载（lazy load）隐藏功能。

#### D-43-2 决策门禁（索引迁移仅获批后）
- 触发条件：完成零 schema 方案并实测后，`/analysis` 数据集 A 中位仍 >31.7 ms 或高于实现前基线。
- 交付给产品负责人：剖析结果、零 schema 后前后对比、索引方案（列 `(session_id, source_type)`、预期 `EXPLAIN QUERY PLAN` 使用 `USING COVERING INDEX`、体积/写入开销评估、可 downgrade）。
- 获批后实现：`src/liveinsight/adapters/db/alembic/versions/0014_comments_session_source_index.py`
  - `revision="0014_comments_session_source_index"`，`down_revision="0013_prompt_assembled_fingerprint"`；
  - `upgrade()`：`CREATE INDEX IF NOT EXISTS ix_comments_session_source ON comments (session_id, source_type)`；
  - `downgrade()`：`DROP INDEX IF EXISTS ix_comments_session_source`；
  - `models.py` 的 `comments` 表声明同步加入 `Index("ix_comments_session_source", "session_id", "source_type")`（保持 `create_all` 与迁移一致）；
  - 新增迁移测试（升级/降级/重复升级/数据行数不变/旧库升级路径）；
  - 复测同口径性能并落 `final.txt`。
- 未获批（或零 schema 已达标）：**不创建 0014 文件**，A-43-09 记录“零 schema 达标，无新增迁移”。

#### 语义与测试
- 语义对照：在固定数据集/测试库上逐场断言 `session_options` 的 `primary_source_label`、顺序、`current_not_in_filter`、`total_in_range`、`source_type`、`data_type` 筛选结果、`current_mismatch`、`filter_no_match` 与旧逻辑一致。
- 查询与性能：SQL 次数 ≤33（不增加）；固定数据集测量由 §4 协议脚本完成，不在单测做毫秒断言。

---

### 3.4 R-43-04 清理脚本路径边界

#### 设计

1. 新增异常与解析：
   ```python
   class PathBoundaryError(ValueError):
       """用户传入路径越出项目根。"""

   def _resolve_under_project(project_root: Path, value: str | None, *, param: str = "") -> Path | None:
       if not value:
           return None
       root = project_root.resolve()
       p = Path(value)
       candidate = p if p.is_absolute() else (root / p)
       resolved = candidate.resolve(strict=False)   # 解析 .. 与符号链接/联结，不要求路径存在
       root_s = os.path.normcase(str(root))
       cand_s = os.path.normcase(str(resolved))
       inside = cand_s == root_s or cand_s.startswith(root_s + os.sep)
       if not inside:
           label = f"（参数 {param}）" if param else ""
           raise PathBoundaryError(f"路径必须位于项目根目录内{label}：{value}")
       return resolved
   ```
   - 采用 `normcase` + 分隔符后缀判断，避免 `C:\proj` 与 `C:\proj-evil` 前缀误判，并兼容 Windows 大小写不敏感。
   - 项目根本身允许（`--output` 指向根文件合法）；根内相对/绝对/嵌套均可。
   - 不存在路径也参与解析（`strict=False`），不会因不存在而绕过；符号链接/Windows 目录联结（junction）由 `resolve()` 还原真实目标后判断。

2. **校验时机（必须早于任何读/写/备份/删除）**：
   - `main()` 在分派前对小节参数 `--output`、`--write-manifest`（`--list-candidates` 分支）与 `--manifest`（manifest 分支）统一调用 `_resolve_under_project` 预校验；捕获 `PathBoundaryError` → `print(str(exc), file=sys.stderr)` 并 `return 1`；不读取 manifest、不查库、不写输出、不备份、不删除。
   - 函数内部仍各自调用 `_resolve_under_project` 做纵深防御，并调整顺序：
     - `list_candidates`：先解析 `out_path` 与 `write_manifest`（并构造默认路径）再读库；
     - `run_preview`：先校验/解析 `output` 再 `load_manifest`；
     - `load_manifest`：首行解析 manifest 路径，越界即抛 `PathBoundaryError`（`run_preview`/`run_execute` 入口捕获转退出码 1；`load_manifest` 对外抛出的异常类型在测试中明确）。
   - 内部生成路径（`backup/cleanup-test-data/<stamp>/`、报告文件）仍基于 `project_root`，不经过用户输入。

3. **不变项**：白名单/禁止 `all` 与通配符/重复检查、`confirmed_by/at/reason` 校验、dry-run 语义、`--execute` 强制备份与完整性校验、退出码 0/1/2/3、报告字段与脱敏（`_mask_error`）全部保持。

#### TDD 测试要点（扩展 `tests/unit/test_cleanup_test_sessions_script.py`）
- `_resolve_under_project` 单测：相对路径、根内绝对路径、嵌套路径、`backup/../backup/x` 解析后仍在根内 → 通过；`../outside`、根外绝对路径（临时另一目录）、兄弟前缀目录（`<root>-evil/x`）→ `PathBoundaryError`；符号链接/目录联结指向根外 → `PathBoundaryError`（实现：优先 `os.symlink(..., target_is_directory=True)`，Windows 权限不足时用 `cmd /c mklink /J` 创建目录联结；若两者均受限，测试直接构造解析断言并在测试注释说明平台限制，不静默跳过）。
- `main`/子进程级测试（临时 `--project-root` + `data/liveinsight.db` 副本）：
  - `--list-candidates --output <根外>`、`--write-manifest <根外>`、`--manifest <根外>` → 退出 1、stderr 含“必须位于项目根目录内”与参数名；目录/文件未创建、DB SHA-256 前后不变；
  - `--manifest <根内合法> --output <根外>`（preview）→ 退出 1，manifest 未被读取（可用无效 JSON 的 manifest 证明？注意：应证明“未读 manifest”：使用不存在/非法 manifest 搭配越界 output 时，报错仍是路径错误而非 manifest 错误）、无输出文件；
  - `--manifest <根内合法> --execute` 且 manifest 在根外 → 退出 1，无备份目录、无删除；
  - 根内路径（默认/相对/绝对/嵌套）既有测试全部通过。

---

### 3.5 R-43-05 合规关闭态采集卡展示

#### 设计

1. **上下文收敛**（`_collector_panel_context`）：
   ```python
   saved_room_url = (getattr(session_obj, "room_id", "") or "") if session_obj is not None else ""
   global_room_url = (getattr(settings, "collector_room_url", "") or "") if gate_enabled else ""

   if saved_room_url.strip():
       raw_target, source = saved_room_url.strip(), "当前场次"
   elif global_room_url.strip():
       raw_target, source = global_room_url.strip(), "全局配置（LIVEINSIGHT_COLLECTOR_ROOM_URL）"
   else:
       raw_target, source = "", "未设置"
   ```
   - gate 关闭时 `global_room_url` 立即置空：`raw_target/source` 只可能是“当前场次”或“未设置”；context 中 `global_room_url` 与兼容字段 `collector_room_url` 均为 `""`，即使未来模板误引用也不会泄露。
   - 地址规范化/非法判断逻辑不变（`platform_supported` 时 `normalize_room_target`，失败置 `target_room_invalid`；非支持平台原样展示）。
   - gate 开启时逻辑与现状逐字节等价（已保存 > 全局 > 未设置）。
   - `_collector_for_session` 活跃实例返回不变（活跃采集卡顶部运行信息与停止入口不动）。

2. **模板**（`_collector_panel.html`）：
   - 关闭分支（L31-L66）继续展示：合规开关状态、当前场次平台徽标、采集器模式徽标、演示提示（如适用）、目标地址/来源（现在只可能显示当前场次已保存地址或未设置）、“真实采集功能未启用”文案；不渲染输入框与按钮。
   - 开启分支（L82+）保持全局默认地址提示原文与条件不变。
   - 不新增 `|safe`；所有插值沿用 Jinja 自动转义。
   - 页面无活跃实例且 gate 关闭时，响应 HTML 不含全局 URL 值、不含“全局配置”来源文案；`/data` 与片段同源上下文，天然一致。

#### TDD 测试要点（扩展 `tests/integration/test_web_p2_collection_room.py`）
- 测试夹具可按需覆盖 `settings.allow_real_collection` 与 `collector_room_url`（通过 `create_app(Settings(...))` 或测试现有构造方式）。
- 关闭态 + 配置全局 URL + 当前场次已保存有效地址：`/data` 与 `/sessions/{sid}/collector` 含当前场次有效地址与来源“当前场次”，不含全局 URL、不含“全局配置”；含“真实采集功能未启用”。
- 关闭态 + 全局 URL + 当前场次无地址：显示“未设置”，无全局 URL、无“全局配置”。
- 关闭态 + 当前场次已保存非法地址：显示“已配置但格式不合规”，无全局 URL。
- 开启态：原所有断言通过（全局地址提示、保存/开始、`custom` 引导、未知场次 200 降级）。
- 活跃实例存在时（gate 开/关）：原活跃卡展示与停止按钮不变（若现有测试未覆盖 gate 关闭+活跃组合，补充断言）。
- 响应文本不含未转义注入（沿用既有 XSS/转义测试模式）。

---

### 3.6 R-43-06 `PATCH room_id=""` 空值语义

#### 设计（D-43-4 方案 A）

1. **路由**（`routes_sessions.update_session`）：
   - 保持 `patch = body.model_dump(exclude_unset=True)` 与空 patch 直接返回。
   - 地址形态校验分支不变：仅对 `isinstance(patch["room_id"], str) and patch["room_id"] != ""` 做 `normalize_room_if_address_like`；`"   "` 仍由该函数抛 `CollectionTargetError` → 400 `COLLECTOR_ROOM_URL_INVALID`（保持既有错误码/文案）。
   - 空串 `""` 不在此转换，原样交给应用服务（由服务统一处理“显式清空”语义，避免 `""`→`None` 与用户显式 `null` 在路由层不可区分）。

2. **应用服务**（`SessionAppService.update`）：
   ```python
   ALLOWED = {"name", "note", "room_id", "platform", "started_at", "ended_at"}
   clear_room = "room_id" in patch and patch.get("room_id") == ""
   sanitized = {k: v for k, v in patch.items() if k in ALLOWED and v is not None}
   if clear_room:
       sanitized["room_id"] = None   # 显式清空：写入 NULL
   ```
   - `PATCH {"room_id": null}`（显式 `None`）与缺省：`clear_room=False` 且 `v is not None` 过滤 → 不进 `sanitized`，保持“不修改”。
   - 普通非空字符串仍进入 `sanitized` 原样/规范化值；`alias` 逻辑不动（`None` 清空别名的现有特判保留）。
   - `platform` 行为不变：服务层 `ALLOWED` 虽含 `platform`，仓储层 `allowed` 不含 `platform`（Q-42-01），仍不落库。

3. **仓储**（`SqlSessionRepository.update`）：
   - 现有 `values = {k: v for k, v in patch.items() if k in allowed}`；`room_id: None` 以键存在方式进入 `values`，SQLAlchemy 生成 `UPDATE sessions SET room_id=NULL, updated_at=?`。
   - `_to_response` 输出 `room_id=None`（JSON `null`）。
   - 下游兼容：`find_by_room_id` 精确匹配不命中 `NULL`（与未设置一致）；采集卡 `saved_room_url = room_id or ""` 显示未设置；`CollectionAppService.start_collection` 在 `session.room_id` 为空时按既有逻辑回退/拒绝；对比分组按 `room_id is not null and room_id != ''`（实现时检查现有 SQL，二者均视为未设置，补断言）。

#### TDD 测试要点（扩展 `tests/integration/test_sessions_api.py` 与 `tests/integration/test_web_p2_collection_room.py`）
- 先红：`PATCH {"room_id": ""}` 现状写 `""`；目标断言 HTTP 200、响应 `room_id is None`、直接查库 `SELECT room_id FROM sessions WHERE session_id=?` 为 `NULL`。
- 回归矩阵：`"   "` → 400 `COLLECTOR_ROOM_URL_INVALID` 且库不变；`null` → 200 原值不变（非空保持原值）；字段缺省 → 原值不变；普通标签原样；合法地址规范化；非法地址 400；`platform="custom"` 非空标识原样；`custom` 平台地址不校验；`platform` 字段仍不落库。
- 下游：清空后 `/data` 采集卡显示未设置（无全局兜底时）；`start` 行为按既有规则（有全局地址回退全局、无则按既有报错/引导，依现有测试口径断言）；`/compare` 分组不把他场与清空场归为同房间。
- 既有断言若原本期望 `room_id == ""`，按 D-43-4 更新为 `None` 并在测试注释引用 D-43-4；不得改动其他无关断言。

---

### 3.7 R-43-07 评估基建修复（`eval_golden.py` + 夹具 + 预算对账）

#### 3.7.1 `eval_golden.py` 设计

1. **隔离装配 `_build_client(fixture_path, *, data_dir: Path)`**：
   - 内存 SQLite + `StaticPool` + `dbm.metadata.create_all(engine)` 保持不变（每个场景独立）。
   - `fake = FakeModelGateway(fixtures_path=fixture_path)` 不变。
   - `settings = Settings(project_root=PROJECT_ROOT, data_dir=data_dir)`（`data_dir` 为 `tempfile.TemporaryDirectory()` 下的绝对临时路径，确保 `ReportAppService` 报告文件只写临时目录，不污染真实 `data/`；`Settings` 字段 `populate_by_name=True` 支持按字段名传参）。
   - `prompt_loader = PromptLoader(PROJECT_ROOT)`；`pipeline = AnalysisPipeline(model_gateway=fake, settings=settings, prompt_loader=prompt_loader)`。
   - `eval_analysis_settings = AnalysisSettings(chunk_target=14)`（`chunk_cap=1200`、`chunk_max=20` 默认不变；`69` 条 → `chunk_count=ceil(69/14)=5`、`chunk_size=ceil(69/5)=14`、范围 `(0,14)/(14,28)/(28,42)/(42,56)/(56,69)`，与 D-43-5 一致）。
   - `analysis_svc = AnalysisAppService(..., pipeline=pipeline, evidence_svc=evidence_svc, settings=eval_analysis_settings)`。
   - `qa_svc = QAAppService(..., pipeline=pipeline, evidence_svc=evidence_svc, settings=eval_analysis_settings)`（修正原传 pydantic `Settings` 的类型错误）。
   - `report_svc = ReportAppService(..., data_dir=settings.data_dir, templates_dir=...)`。
   - 其余装配/路由不变；`TestClient` 仍用内存库与临时报告目录；结束后清理临时目录（`with` 管理或显式 cleanup）。

2. **轮询终态**：
   - `POST /api/v1/analyses/theme` 返回 202 且含 `run_id`；按 `--wait-timeout`（默认 10.0 秒）轮询 `GET /api/v1/analyses/{run_id}`（间隔建议 0.05–0.1 秒），直到 `status in {"succeeded","failed"}` 或超时。
   - 超时记录 `terminal_status="timeout"`、`ok_expectation=False`，不崩溃、不误报成功。
   - 每场景记录：`submit_http_status`、`run_id`、`terminal_status`、`error_kind`、`error_stage`、`duration_ms`（服务端字段 + 本地轮询耗时）、`chunk_count`、`analyzed_count`、`total_in_range`；从内存库只读查询脱敏统计：结论数、`citations` 按 `status` 计数、`run_chunks` 逐块 `chunk_no/status/error_kind/attempts`、`runs` 的提示词字段（`prompt_id/prompt_version/prompt_sha256/prompt_assembled_sha256` 与 merge 对应字段）、`snapshots.analyzed_count`；不输出评论原文/密钥。
   - `ok_complete` 语义调整为“全部场景满足各自期望”（或保留 `ok_complete` 表示正常链路 + 新增 `expectation_passed`；**建议**：每场景写 `expectations` 逐项 `{name, expected, actual, passed}` 与 `expectation_passed`，顶层 `ok_complete` 保持“全部场景 expectation_passed”并更新 `version: "v2"`，旧字段兼容说明写入文档/输出）。为满足 A-43-16/18，顶层同时汇总 `failed_expectations`。

3. **场景期望（固定写死，不允许“改期望凑绿”）**：

   | 场景 | 终态 | 错误/阶段 | 块状态 | 结论/证据/引用 | 提示词指纹 | 报告 |
   |---|---|---|---|---|---|---|
   | `ok` | `succeeded` | 无错误 | 5 块全部 `succeeded`，merge 成功 | 结论 ≥1；所有结论 evidence 引用 `valid`；`citations.status=='invalid'` 数为 **0**；无无效 key | `runs` 与 `run_chunks`（若记录）map/merge 指纹字段非空，且 `prompt_version/sha256` 等于 `PromptLoader.load("theme_map"/"theme_merge")` 返回的 active 项 | `html` 与 `markdown` 导出 200 且 `generated=true` |
   | `chunk3_fail` | `failed` | `error_kind=MAP_CHUNK_FAILED`、`error_stage=map`（以实际管线定义为准，先观测再写死） | 块 1、2 `succeeded`；块 3 `failed`；块 4、5 状态按实际记录 | 不得出现“成功运行”终态；结论/引用实际计数写入报告；若发现前两块脏结论残留，按规格 §2.7 记录为问题并报告（不擅改产品管线） | 记录实际字段；map 指纹若写入则断言非空 | 不导出（未 succeeded） |
   | `schema_error` | `failed` | `error_kind=MAP_CHUNK_FAILED`、`error_stage=map` | 块 1 `failed`（或记录实际块状态） | 结论数 0 | 记录实际 | 不导出 |
   | `empty` | `failed` | `error_kind=MAP_CHUNK_FAILED`、`error_stage=map`（实际观测口径；旧 `_meta` 写 `MODEL_UNKNOWN_ERROR` 与观测不符，在报告/文档如实说明不改产品错误映射） | 块 1 `failed` | 结论数 0 | 记录实际 | 不导出 |

   - TDD 顺序：先写脚本测试锁定上述期望（含 `ok` 的 5 块/0 invalid/指纹非空/导出成功）；再改脚本与夹具跑测试至绿；若实际观测与期望冲突（例如部分失败留下脏结论），先保留报告证据并回到产品负责人确认，而不是降低断言。
   - 轮询实现注意：FastAPI `BackgroundTasks` 在 `TestClient` 请求返回后同步执行完成，轮询首查即可能已到终态；仍保留循环以兼容后台线程/未来异步实现，并测试“人为制造超时”（例如将 `--wait-timeout` 设极小或注入慢状态）路径。
   - `main`：
     - 参数：`--scenario`（choices 4 场景）、`--output`（默认保持 `PROJECT_ROOT/data/golden_results.json` 兼容；测试与文档建议显式传 `backup/...`；评估运行默认仍兼容旧路径）、`--wait-timeout`（float，默认 10.0）。
     - 退出码：全部场景满足期望 → 0；任一不符/超时/构造失败 → 1。
     - 输出 JSON：`version: "v2"`、`generated_at`、环境信息（Python/平台、是否 Fake、PromptLoader 路径、分块参数 `chunk_target=14`）、每场景 `expectations`、`scenarios`、汇总 `ok_complete/all_passed`、`elapsed_sec`；stderr/stdout 摘要不输出评论原文与密钥。
     - 评估运行输出路径：测试使用临时目录，正式/留档运行输出到工作区 `backup/dev-43-eval/`（不写真实 `data/`）。

4. **夹具校正（D-43-5）**：`tests/fixtures/golden/*.json` 不改 demo 生成代码、不改 69 条数据与 `selection_key`（`c000001`..`c000069`）。统一证据键映射规则：chunk1 ∈ 1–14、chunk2 ∈ 15–28、chunk3 ∈ 29–42、chunk4 ∈ 43–56、chunk5 ∈ 57–69。建议替换（保留主题文案，仅换键）：

   | 夹具 | 原键（越界/错块） | 改为（示例，均在对应块内） |
   |---|---|---|
   | 全部夹具 chunk3 的 `c000044` | 44（属块 4） | `c000038`（块 3，29–42） |
   | 全部夹具 chunk4 的 `c000060/61/62/63/64/65` | 60–65（属块 5） | `c000045/46/47/48/50/52`（块 4，43–56；与原文案保持每条主题至少 1 键） |
   | 全部夹具 chunk5 的 `c000080/81/83/85/86` | 80–86（无此 key） | `c000060/62/64/65/68`（块 5，57–69） |
   | `theme_merge` / `qa_reduce` 引用上述键 | 同步 | 同步替换为对应新键，全部 ∈ `c000001`..`c000069` |
   | `fake_chunk3_fail.json` `theme_map`/`qa_map` | 现为键 `2,3,4,5`（实际缺块 1） | 改为键 `1,2,4,5`（块 1、2 成功，**缺块 3** 触发部分失败），同步替换证据键；`theme_merge`/`qa_reduce` 保持空（失败不 reduce）；`_meta.description` 更新为“缺 chunk 3（5 块）”；`fake_chunk3_fail` 的 `qa_map` 同改 |
   | `fake_schema_error.json` | 与 `ok` 同构、含越界键 | 同规则替换证据键（仍保持第一块 `theme_id` 为 int 触发 schema 失败） |
   | `fake_empty.json` | `{}` | 不改 |

   - 校验断言（测试内）：所有夹具 `evidence_keys` ∈ 69 个 selection_key 集合，且每个 `theme_map["k"]` 的键落入第 k 块范围；`fake_chunk3_fail.theme_map` 键集合恰为 `{1,2,4,5}`；`fake_ok.theme_map` 键集合 `{1..5}`。
   - 注意：`qa_reduce` 中 `"c000080"` 等同步替换；`theme_map` 中每个 chunk 的 `chunk_id` 字符串可保持（`b1..b5` 仅为展示字段，实际映射按响应外层 key 与块号对应，实现时以管线实际解析为准，T5 首跑确认）。

#### 3.7.2 DEV-39 预算对账（D-43-6）

1. **审计脚本**（工作区，一次性，不进入产品代码）：`backup/dev-43-eval-audit/audit_dev39_usage.py`
   - 只读遍历 `backup/dev-39-20261219/results/*.json`；递归提取所有含 `prompt_tokens/completion_tokens/total_tokens` 的 `usage`/`usage_total`/`meta_usage` 结构，记录来源文件、JSON 路径、`total_tokens`；按文件类别（生成、支持度判分、准确性判分、校准）汇总并输出 CSV/JSON 明细与 Markdown 对账表。
   - 尝试复现 8,925,886（`summary.json.budget.actual_usage_total_tokens`）与 9,031,915（`budget.note`）两个数字的构成；对每笔确认“计入/不计入/不可核对”。
   - 注意避免重复计数：同一文件内 `usage_total` 与 `meta_usage` 可能同值（v18 生成项），需按语义取一次并在脚本中写明规则；只统计真实计费调用，不把旧 int/重复嵌套字段重复相加。
2. **结论落档**：
   - 审计结果与对账表存 `backup/dev-43-eval-audit/`（证据）。
   - 在 `docs/09-evaluation-report.md` §14.6（及 §14 预算段落附近）新增“预算口径对账说明”：保留历史原始值（不改 `backup/dev-39-20261219/results/*`），说明 8,925,886 与 9,031,915 的核对结论（能对上则说明差异来源；对不上则明确标“不可核对”及原因）；写明后续唯一口径：`actual_usage_total_tokens` = 该轮所有真实计费调用 `usage.total_tokens` 之和（生成 + 支持度判分 + 准确性判分 + 校准；含失败重试；同一响应不重复计入），`note` 只能引用该字段，不再手写不一致数字。
   - 若审计发现文档中存在硬编码/模板生成逻辑，按 D-43-6 修正模板/说明（无生成脚本则文档注明“历史 summary 为手工汇总，已按上述口径固定后续填报规则”）。
   - 历史 JSON 只读验证：审计前后对 `backup/dev-39-20261219/results/*` 记录 SHA-256 列表并断言未变化（A-43-19）。

#### 3.7.3 测试（新增 `tests/unit/test_eval_golden_script.py` 或 `tests/integration/`）
- 夹具静态校验：全部 `evidence_keys` ∈ 1..69、块归属、`chunk3_fail` 缺块 3。
- `_build_client` 装配单测：`AnalysisAppService`/`QAAppService` settings 为 `AnalysisSettings` 且 `chunk_target=14`；`ReportAppService.data_dir` 为临时目录（≠真实 `PROJECT_ROOT/data`）；pipeline 持有 `PromptLoader` 且加载不再 fallback（可查 `entry.version/sha256` 非空）。
- 端到端运行（内存库、Fake，耗时可控）：
  - 正常 `ok` 全绿；断言 5 块、0 invalid、报告写到临时目录（真实 `data/` 无新增文件）；
  - `chunk3_fail` 前两块成功、第三块失败（终态/块状态/错误码）；
  - `schema_error`/`empty` 失败、0 结论；
  - 指纹字段与 `PromptLoader(PROJECT_ROOT).load("theme_map"/"theme_merge")` 的 `version/sha256/assembled` 规则一致（assembled 需等于运行记录值，若运行记录为空需先按 A-43-17 排查装配，不擅改管线；测试断言非空且与数据库值一致，产品逻辑不变）；
  - 退出码：满足期望 0；注入超时/不满足期望 1；`--scenario` 单跑与 `--output` 生效。
- 预算审计：审计脚本可重跑、输出确定、历史原始 JSON 哈希未变；文档说明存在且含两个数字与唯一口径（文档断言可选，避免过度耦合文案）。
- 评估/契约测试基线：原 18 个文件 247 passed 不降，新增测试计入总数。

---

### 3.8 R-43-08 历史孤儿数据治理（`scripts/cleanup_orphan_rows.py`）

#### 3.8.1 白名单定义（仅两类）

```python
WHITELIST = (
    {
        "name": "run_chunks_missing_run",
        "table": "run_chunks",
        "parent_table": "runs",
        "fk_col": "run_id",
        "parent_pk": "run_id",
        "pk_cols": ("run_chunk_id",),
    },
    {
        "name": "snapshot_comments_missing_snapshot",
        "table": "snapshot_comments",
        "parent_table": "snapshots",
        "fk_col": "snapshot_id",
        "parent_pk": "snapshot_id",
        "pk_cols": ("snapshot_id", "selection_key"),
    },
)
```
谓词统一：`NOT EXISTS (SELECT 1 FROM parent p WHERE p.parent_pk = child.fk_col)`；`snapshot_comments` 以复合主键 `(snapshot_id, selection_key)` 标识；`run_chunks` 以 `run_chunk_id` 标识；删除 SQL 使用参数化或在同一事务内按审计期快照精确主键删除（建议先在同一事务读取待删行主键并导出/校验行数，再用 `DELETE ... WHERE NOT EXISTS` 后核对 `rowcount`；若删除后 `rowcount` ≠ 审计数则回滚）。为避免并发期间删到新增孤儿，采用“事务内先 `SELECT` 出目标表/主键集合与行数 → 校验与审计一致 → 按主键精确 `DELETE` → 复核”，仍使用与审计一致的 `NOT EXISTS` 谓词做删除后检查。

#### 3.8.2 CLI 与流程

- 参数：
  - `--project-root`（默认脚本上级目录；用于定位 `<root>/data/liveinsight.db` 与 `backup/`，也用于测试隔离临时根）。
  - `--execute`（默认关闭 = 只读审计）。
  - `--output`（可选；仅 dry-run 审计报告输出路径；解析后必须位于 `project_root.resolve()` 内，复用与 R-43-04 相同的 `normcase + os.sep` 根内校验，越界退出 1）。
- 固定 DB 路径：`project_root / "data" / "liveinsight.db"`（不接受外部任意 DB 路径；不存在 → 退出 1）。
- **只读审计（默认）**：
  1. 记录 DB SHA-256；以 `file:...?mode=ro`（`uri=True`）或只读 SQLAlchemy 连接打开；
  2. `PRAGMA integrity_check`；全量 `PRAGMA foreign_key_check`（格式化表格：表、rowid、父表、fk 序号）；
  3. 对白名单逐项执行同一 `NOT EXISTS` 计数与明细查询：表名、主键/rowid、缺失父 ID、摘要字段（`run_chunks`: `run_id, chunk_no, from_at, to_at, status, attempts, started_at, finished_at`；`snapshot_comments`: `snapshot_id, selection_key, comment_id, author_name_masked, occurred_at` 与内容截断 ≤20 字符摘要，不打印长原文）；
  4. 其他曾盘点关系（`comments/import_batches/runs/snapshots/conclusions/reports/citations/import_rejections/compare_*` 缺父）计数作为信息项；白名单外若 `foreign_key_check` 非空但不在白名单 → 标注“白名单外，拒绝自动处理”；
  5. 业务表行数快照（`deletions` 相关表全集或关键表 + 目标表）；输出摘要到 stdout；可选写 `--output` JSON/MD；不创建备份目录、不写 DB；写输出前先校验路径；结束时再次核对 DB SHA-256 与开始时一致（不一致则退出 1 并报错）。
- **`--execute`**：
  1. 先做只读审计得到清单；若白名单两类总数 = 0 且外键检查无白名单外项：打印“无需处理”，退出 0（不创建备份目录、不写 dump）；
  2. 若存在白名单外外键违规：打印明细并**拒绝执行**（退出 1 或按规格 EX-43-20 “非 0 明确人工评估”；建议退出 1），不备份、不删除；测试明确该退出码；
  3. 备份目录：`project_root / "backup" / "cleanup-orphans" / <YYYYMMDD-HHMMSS>/`；写前确认目录在项目根内（内部生成）；
  4. **强制备份**：`sqlite3` 源只读连接执行 `src.backup(dst)` 到 `backup/liveinsight.db`（若存在 `-wal/-shm` 由 SQLite 在线备份 API 一致性处理）；校验备份：`PRAGMA integrity_check == ok`、计算备份 SHA-256；失败 → 退出 3，零删除；
  5. **导出孤儿原始行** `orphans_dump.json`：白名单内待删行的全部列原值（`run_chunks` 全列；`snapshot_comments` 全列含 `content`），加元信息（时间、表、主键、DB/备份 SHA-256、行数）；**该文件含用户评论原文，只存本地工作区 `backup/`，报告与 stdout 不打印原文**；
  6. **事务删除**：`PRAGMA busy_timeout=5000; PRAGMA foreign_keys=ON`；`BEGIN IMMEDIATE`；事务内重新读取白名单目标行（使用 `NOT EXISTS` 谓词）并与审计计数比较（包含被删主键集合）；按 `WHITELIST` 顺序逐表按主键精确删除（每行参数化 `DELETE` 或 `IN` 批量）；`rowcount` 必须等于事务内确认数；任何不一致 → `ROLLBACK` 退出 2；
  7. **同事务复核**：重跑 `PRAGMA foreign_key_check`（期望仅余白名单外项，当前基线为 0 条）；`PRAGMA integrity_check` 为 `ok`；目标表非孤儿行计数 = 删除前行数 − 删除行数；非目标表行数不变（对照审计快照）；失败 → `ROLLBACK` 退出 2；
  8. `COMMIT`；计算 DB 删除后 SHA-256；写 `cleanup_report.json` 与 `cleanup_report.md`（时间、DB 路径、前后 SHA-256、备份路径/SHA-256/完整性、删除表/行数/主键列表、前后外键检查计数与明细摘要、表计数前后对比、退出码、`orphans_dump.json` 路径）；stdout 摘要；退出 0；
  9. 备份/报告/ dump 均位于工作区 `backup/`，不写 C 盘；不执行 `VACUUM`。
- **退出码**：0 成功或无需处理；1 参数/路径/环境/白名单外违规/DB 不存在；2 删除或复核失败（已回滚）；3 备份失败（零删除）。
- **幂等**：重复 `--execute` 第二次审计为 0 孤儿 → 退出 0，无新备份、无删除。

#### 3.8.3 测试（新增 `tests/integration/test_cleanup_orphan_rows_script.py`）
- 使用临时 `project_root` + 临时 SQLite DB（按 `models.metadata.create_all` 建表并关外键写入构造数据，或复制最小表结构后插入）：构造 2 类孤儿 + 正常父子数据 + 白名单外额外外键违规（如 `comments` 缺 session，写入时 `PRAGMA foreign_keys=OFF`）。
- dry-run：DB SHA-256 不变、无备份目录、输出计数/明细正确且不含长评论文本；`--output` 根内成功、根外退出 1。
- `--execute` 正常：先备份（存在、`integrity_check=ok`、SHA-256 与报告一致）、`orphans_dump.json` 含全列、只删白名单行且行数精确、外键违规归零（白名单外场景除外）、`integrity_check=ok`、非目标表行数不变、报告字段齐全、退出 0。
- 失败路径：备份失败（目标目录不可写/模拟异常）→ 退出 3 且零删除；删除后复核不一致（可通过注入/构造并发或修改断言模拟，例如 monkeypatch 复核计数）→ 回滚退出 2、原数据完整；白名单外外键违规 → 拒绝执行、零备份零删除、非 0；DB 不存在/参数错误 → 退出 1。
- 幂等：同库再次 `--execute` → 退出 0、无新增备份/删除。
- 真实库只读审计（T6 执行）：对 `data/liveinsight.db` 默认只读运行，确认 SHA-256 不变、报告 6 条（2+4）明细；**真正 `--execute` 等产品负责人确认后再做**（D-43-7），执行后复核并留档。

---

### 3.9 交互流程与状态说明（仅在确有变化处）

本轮 8 项需求中，只有 R-43-05 与 R-43-06 有用户可见变化；其余为性能优化、脚本安全加固、评估/运维工具，页面结构与用户操作不变。

#### 3.9.1 合规关闭态采集卡（R-43-05，`/data` 首屏与 `#collector-panel` 片段共用）

| 状态 | 条件 | 用户看到的内容 | 与现状差异 |
|---|---|---|---|
| S0 未知场次 | 片段请求的场次不存在 | “场次不存在或已被删除。”200 降级 | 不变 |
| S1 合规关闭 + 已有活跃采集实例 | `active_collector` 非空 | 运行信息（collector_id、状态、评论产出、空档、目标地址、模式）+ 停止采集按钮 | 不变（不因展示收敛隐藏运行信息） |
| S2 合规关闭 + 当前场次已保存地址 | `gate_enabled=False` 且 `session.room_id` 非空 | 合规开关“未开启”、当前场次平台、采集器模式、目标地址（有效则展示规范化地址；非法显示“已配置但格式不合规”）、来源固定为“当前场次”、“真实采集功能未启用” | **变化**：不再回退展示全局 URL；不出现“全局配置”字样与全局地址值 |
| S3 合规关闭 + 当前场次无地址 | `gate_enabled=False` 且 `session.room_id` 为空 | 同上，目标地址显示“未设置”，来源“未设置” | **变化**：不展示全局地址与全局来源 |
| S4 合规开启 | 任意 | 与 DEV-42 完全一致：已保存地址优先，无则全局默认地址提示；平台支持时可输入/保存/开始；`custom` 平台只读+上传引导 | 不变 |

流程：用户打开 `/data?session_id=X` → 服务端用 `_collector_panel_context` 一次性生成上下文 → 首屏模板与 HTMX（前端局部刷新框架）轮询片段共用同一上下文；无新接口、无新状态机、无新增前端请求参数。

#### 3.9.2 `PATCH /api/v1/sessions/{sid}` 的 `room_id` 状态流转（R-43-06）

| 请求值 | 路由处理 | 应用服务 | 落库结果 | 响应 | 用户可感知 |
|---|---|---|---|---|---|
| 缺省（无该字段） | 不处理 | 被过滤 | 原值 | 原值 | 不变 |
| `null` | 不处理 | 被过滤 | 原值 | 原值 | 不变 |
| `""`（空串） | 跳过地址校验 | 标记“显式清空” → `None` | `NULL` | `room_id: null` | **变化**：清空后采集卡显示“未设置”、对比不再归入原房间 |
| `"   "`（纯空白） | `normalize_room_if_address_like` 抛错 | 不调用 | 原值 | 400 `COLLECTOR_ROOM_URL_INVALID` | 不变 |
| 普通标签（如 `room_real_live`） | 原样通过 | 原样写入 | 标签原值 | 标签原值 | 不变 |
| 合法直播地址 | 规范化 | 写入规范化地址 | 规范化地址 | 规范化地址 | 不变 |
| 非法地址 | 抛错 | 不调用 | 原值 | 400 `COLLECTOR_ROOM_URL_INVALID` | 不变 |
| `custom` 平台 + 非空标识 | 跳过地址规则 | 原样写入 | 原值 | 原值 | 不变 |
| 附带 `platform` | 进入 patch | 服务层允许但仓储层 `allowed` 不含 `platform` | 不落库 | 原平台 | 不变（Q-42-01 结论保持） |

流程：页面“保存地址”按钮仍调用现有 PATCH；用户清空输入并保存或调用方传 `""` 时，从“有地址”变为“未设置”，DB 与响应统一为 `NULL`，不新增按钮/表单/字段。

#### 3.9.3 无交互变化的项
- R-43-01/03：`/` 页面字段、排序、筛选参数、提示文案、当前场次选择规则不变，仅后台查询方式与 SQL 条数变化。
- R-43-02：`/analysis` 页面内容、选项顺序、筛选结果不变。
- R-43-04：仅命令行脚本越界参数报错（退出 1），正常用法不变。
- R-43-07/08：均为脚本/评估工具，不新增页面与 API 入口；孤儿工具仅命令行运行。

### 3.10 技术选型对比（最小改动优先，不引入新技术）

**结论：本轮不引入新框架、新第三方依赖、新表、新配置项、新前端资源。** 对存在多条路径的点，对比如下：

| 决策点 | 候选方案 | 取舍与理由 |
|---|---|---|
| `/` 批次计数 | A. 一次 `GROUP BY session_id` + `min(count, 200)`（采用）；B. 保留逐场查询只加缓存；C. 冗余计数字段 | A 改动限于仓储一个方法与一处调用，单条 SQL 与现有索引即可；B 引入失效一致性问题且 SQL 次数不降；C 需 schema 迁移与写路径维护，超出最小改动 |
| 筛选收窄 | A. 纯函数前置平台/时间 + 按需统计（采用）；B. 全部下推 SQL `WHERE`（需改仓储查询接口与排序/上限语义）；C. 分页 | A 零 SQL 结构变化、语义对照容易；B 需新增查询方法与排序保证，风险高；C 改变页面行为 |
| `/analysis` 达标 | A. 零 schema 剖析+等价收敛（采用，先做）；B. 新增覆盖索引迁移（仅 D-43-2 门禁后）；C. 物化表/进程缓存（不采用） | A 无 schema 风险；B 是单索引最小迁移，须先有 A 的实测证据与确认；C 一致性/运维成本高且不符合最小改动 |
| 路径边界校验 | A. `resolve()` + `normcase + os.sep` 前缀判断（采用）；B. 只做字符串 `..` 检查；C. 允许配置白名单目录 | A 覆盖相对/绝对/符号链接/大小写；B 可被绝对路径与链接绕过；C 新增配置与语义，超出需求 |
| 评估隔离分块 | A. 评估脚本内 `AnalysisSettings(chunk_target=14)` + 校正夹具键（采用）；B. 改产品默认分块；C. 扩大 demo 数据 | A 不改产品行为与用户可见 demo；B 影响所有历史对比与用户页面；C 改动 demo 生成/多处测试，范围大 |
| 评估报告目录 | A. `Settings(data_dir=临时目录)`（采用）；B. 修改 `ReportAppService` 增加禁用落盘开关 | A 零产品代码改动；B 为测试改生产接口，收益低 |
| 孤儿清理实现 | A. 独立脚本 + SQLite 在线备份 + 单事务 `NOT EXISTS`/主键精确删（采用）；B. 复用 `DataManagementService`；C. ORM/迁移加外键级联 | A 直接操作库、事务与备份可控、不动业务服务；B 面向场次级联删除，语义不匹配；C 需重建表/改 schema，风险高 |
| 孤儿工具退出码扩展 | A. 沿用 0/1/2/3 语义（采用）；B. 新增专用退出码 | A 与 `cleanup_test_sessions.py` 风格一致、运维易记；B 无必要 |

### 3.11 影响分析

| 维度 | 影响 | 说明与验证 |
|---|---|---|
| 功能与页面 | 低 | `/`、`/analysis` 展示与筛选结果不变（对照测试）；`/data` 与采集片段仅合规关闭态不再显示全局地址/“全局配置”来源（集成测试）；未知场次 200 降级、活跃采集卡、开启态、`custom` 引导不变 |
| 接口与契约 | 低 | 无新增/删除端点与字段；唯一响应语义变化：`PATCH {"room_id": ""}` 由 `room_id: ""` 变为 `room_id: null`（D-43-4 已确认），需在决策记录/指引手册标注；其余 PATCH 输入/错误码不变；`platform` 仍不落库 |
| 数据与 schema | 极低（默认零） | 不改表字段与历史数据；默认无迁移；仅当 D-43-2 门禁批准才新增 `0014` 仅索引迁移（可 downgrade）；孤儿清理只删白名单两类无父行，先备份、导 dump、事务删除与复核；评估临时库为内存/临时目录，不写真实 `data/` 与历史产物 |
| 权限与安全 | 正向 | 路径边界限制收紧越界读写（退出 1 零副作用）；合规关闭态收敛配置暴露并清空上下文中的全局地址（纵深防御）；模板继续自动转义、无 `|safe`；清理脚本/孤儿工具不新增网络/页面/API 入口；报告脱敏不输出评论文本与密钥；不写 C 盘；孤儿 dump 仅在本地工作区备份目录 |
| 依赖 | 无变化 | 仅用标准库（`sqlite3`、`pathlib`、`tempfile`、`argparse`、`hashlib`、`time`、`statistics`）与现有 FastAPI/SQLAlchemy/Jinja2/pydantic-settings；不新增第三方包、不新增环境变量 |
| AI 链路与评估 | 无生产变更 | 不改 Prompt/注册表/管线/模型/算法/黄金题集；`FakeModelGateway` 离线评估零真实调用；`eval_golden.py` 装配（`PromptLoader`/`AnalysisSettings`/临时目录）仅影响评估脚本；AI 契约与评估测试保持 ≥247 passed；不宣称效果提升 |
| 性能与成本 | 预期正向、需实测 | `/` SQL 31→3（29 场），与场次数解耦；`/` 筛选与 `/analysis` 按数据集 A 实测门禁（≤31.7 ms、SQL ≤33）；不使用缓存故无一致性成本；零额外付费调用；磁盘增量仅备份（孤儿清理备份约当前 DB 体积、评估/测试临时目录可清理） |
| 可观测性与运维 | 低 | 新增脚本沿用现有 stderr/退出码/报告风格；性能测量与剖析产物统一落 `backup/dev-43-perf/`；孤儿清理报告落 `backup/cleanup-orphans/<时间戳>/`；评估输出默认兼容旧路径，留档运行建议输出到 `backup/dev-43-eval/` |
| 测试与文档 | 增量 | 既有 1785 用例不删不弱化；新增仓储/页面/脚本/评估/孤儿测试；若原有 `PATCH ""` 断言与 D-43-4 冲突按规格更新并注明；同步 `docs/` 与 `README.md` 按实际变更只在交付阶段更新 |

### 3.12 明确不做（防止范围蔓延）
- 不做全局重构、不调整页面信息架构与导航、不新增页面/接口/权限模型。
- 不改 `comments/sessions` 等表字段与数据、不清理除白名单两类外的孤儿、不做 VACUUM。
- 不改 AI 管线/提示词/模型/默认分块/demo 数据/黄金题集/历史评估原始产物。
- 不提交、不推送、不部署、不执行真实库孤儿删除（除获单独确认后）。

---

## 4. 性能测量协议与脚本设计（D-43-8）

### 4.1 脚本 `backup/dev-43-perf/measure_perf_dev43.py`（工作区，不属于产品代码）
- 参数：`--dataset A|B`、`--label baseline|final`、`--project-root` 可选；内部：
  - 数据集 A：源 `backup/cleanup-test-data/20261220-041635/liveinsight.db`（只读），复制到临时工作目录 `<tmp>/data/liveinsight.db`（放在 `backup/dev-43-perf/tmp-<pid>/` 或系统临时目录后立即清理；不写原备份）；数据集 B：源 `data/liveinsight.db` 副本到同法临时根。
  - 为临时副本构造独立 `Settings(project_root=tmp_root, data_dir=tmp_root/data, ...)`？注意 `create_app(get_settings(project_root=...))` 会读取 `.env`（项目根）；为避免修改真实库，需要 `create_app` 指向临时库：`create_app(settings)` 使用 `settings.db_path`；可显式 `Settings(project_root=PROJECT_ROOT, db_path=tmp_db, data_dir=tmp_data, ...)`（`db_path` 绝对路径优先用于 SQLite 连接；如 `create_app` 有迁移/初始化写库行为，均在临时副本上）。测量脚本不调用模型、不启动采集（`IM_CHANNELS=none`）。
  - 通过 SQLAlchemy `event.listen(engine, "before_cursor_execute", ...)` 统计每次请求 SQL 条数；用 `TestClient`（或本地 uvicorn 同轮一致，本轮沿用 DEV-41/42 的 `TestClient` 口径以保持可比）。
- 测量 URL 清单（按数据集确定存在的 session_id/room_id，如不存在则省略并记录）：
  - `/`、`/?session_id=<最新sid>`
  - `/` 筛选组合：`/?platform=bilibili`（数据集若存在）、`/?date_from=2026-12-01&date_to=2026-12-31`、`/?data_type=live`、`/?platform=bilibili&data_type=live`、`/?date_from=...&date_to=...&data_type=upload`、非法参数组合（`?date_from=bad`、`?platform=unknown`）各 1 组；
  - `/analysis`、`/analysis?data_type=live`、`/analysis?platform=bilibili`、`/analysis?session_id=<sid>`；
  - `/compare?room_id=<存在≥2同房间的 room_id>`（无则 `/compare` 并记录）；
  - `/data?session_id=<sid>`、`/sessions/<sid>/collector`。
- 协议：每 URL 1 次预热 + 5 次测量；记录全部样本毫秒、中位数、每次 SQL 条数；输出头部：日期时间、Python/平台、dataset、临时 DB SHA-256、临时 DB 路径（脱敏可留）、脚本版本、gate/provider、是否配置全局地址（布尔，不打印值）。结果写 `backup/dev-43-perf/<label>.txt`（A/B 分节或分文件 `baseline_A.txt` 等；为便于审计，落 `backup/dev-43-perf/baseline.txt` 与 `final.txt` 汇总，含 A/B 两节）。

### 4.2 T0 产出与 T7 复测
- T0（实现前）：备份受影响源码/模板/脚本/夹具到 `backup/dev-43-pre/`（保留相对路径）；SQLite 在线备份当前库到 `backup/dev-43-pre/liveinsight.db` 并记录 SHA-256；运行全量 pytest 与 AI 247 项测试记录基线；运行测量脚本生成 `baseline.txt`（数据集 A 与 B，含筛选组合）。
- 实现后（T1–T6 后）：同协议同脚本生成 `final.txt`；输出前后对比表与达标结论（不达标按 D-43-2 门禁处理）。

### 4.3 目标核对表
| 指标 | 目标（D-43-8） | 硬门禁/判定 |
|---|---|---|
| `/` 批次计数 SQL | 中位 ≤5（预期 3；带 session_id 4），与展示场次数 5/29 无关 | SQL 条数硬门禁；延迟中位 ≤基线 ±10% 噪声内（且给出原始样本） |
| `/` 筛选组合 | SQL 与场次数无关、不高于实现前；延迟不劣化（±10% 噪声内）；结果逐项一致 | 对照测试 + 实测 |
| `/analysis` | 中位 ≤31.7 ms 且 ≤实现前基线；SQL ≤33 | 未达 → D-43-2 报批索引方案；不得调低阈值 |
| `/compare`、`/data`、采集片段 | SQL 不增加；延迟不劣化（±10% 噪声内） | 记录前后值 |

---

## 5. TDD 实施顺序与测试计划

严格逐任务先红后绿；红/绿真实日志落 `backup/dev-43-tdd/`（或 `backup/dev-43-pre/`），未执行不宣称完成。

| 阶段 | 内容 | 先写失败测试（红） | 再实现（绿） | 验收 |
|---|---|---|---|---|
| T0 | 备份/基线 | — | 备份源码+DB 到 `backup/dev-43-pre/`；全量 1785 与 AI 247 基线；`baseline.txt`（A/B） | 备份文件/SHA 记录、基线文件齐全 |
| T1 | R-43-01 批次批量 | 仓储 `count_by_sessions` 单测（含 >200、空集合 0 SQL）；`/` SQL 与逐场对照 | 仓储方法 + `_session_list_rows`/`data_home_page` 接入 | A-43-01～03 |
| T2 | R-43-03 `/` 筛选 | 候选纯函数单测 + 筛选对照矩阵 + SQL 计数 | 前置候选/按需统计 + 批次一次聚合 | A-43-04～06 |
| T3 | R-43-02 `/analysis` | 语义对照测试（主来源/选项/当前场次补偿/SQL ≤33）；剖析脚本 | 零 schema 优化；若不达标 → 提交 D-43-2 索引方案等确认（获批才 0014 + 迁移测试 + 复测） | A-43-07～09 |
| T4 | R-43-04/05/06 加固 | 路径边界单测/CLI；关闭态采集卡集成；PATCH 空串集成（先红） | 分别实现三处改动 | A-43-10～15 |
| T5 | R-43-07 评估基建 + 预算对账 | 夹具静态校验、`_build_client` 装配、4 场景期望/超时/退出码测试；审计脚本可复跑 | 修 `eval_golden.py`、夹具、审计与文档口径说明 | A-43-16～19 |
| T6 | R-43-08 孤儿工具 + 真实库只读审计 | 临时库全路径测试（正常/失败/回滚/幂等/白名单外） | 新增 `scripts/cleanup_orphan_rows.py`；对真实库只读 dry-run 生成清单（不执行） | A-43-20～22（A-43-23 待确认执行） |
| T7 | 回归/性能/交付检查 | — | 全量 pytest（≥1785+新增）、AI 契约 ≥247、`final.txt` 前后对比、独立 QA 复核、文档同步；**经产品负责人确认后**执行真实孤儿清理并复核留档 | A-43-23～25 |
| T8 | 复盘与记录 | — | 更新 progress/decision-log/README/PRD 附录/架构/测试计划/评估报告/指引手册；必要时记录面试难点 | 文档与实际一致；不宣称未验证收益 |

### 5.1 预计新增/修改测试文件
- 新增：`tests/unit/test_import_batch_counts.py`、`tests/unit/test_eval_golden_script.py`（或集成位置）、`tests/integration/test_cleanup_orphan_rows_script.py`、`tests/integration/test_web_home_perf_and_batch_counts.py`（命名实现时定）。
- 扩展：`tests/integration/test_web_session_filters.py`、`tests/integration/test_web_p2_collection_room.py`、`tests/integration/test_sessions_api.py`、`tests/integration/test_web_evidence_and_scope.py`、`tests/unit/test_cleanup_test_sessions_script.py`。
- 迁移测试（仅 D-43-2 批准后）：`tests/integration/test_migration_0014_comments_index.py`。
- 不改/不删既有测试断言（D-43-4 若与旧空串断言冲突，按规格更新并注明）。

---

## 6. 开发前稳定版本、基线确认与回滚

1. **T0 备份**（工作区 `backup/dev-43-pre/`）：受影响源码/模板/脚本/夹具（保留相对路径）、当前 `data/liveinsight.db` 在线备份与 SHA-256、`prompts/registry.yaml` 哈希（仅记录，不改）、测试基线日志、`backup/dev-43-perf/baseline.txt`。
2. **测试基线**：全量 1785 passed / 2 warnings；18 个 AI 评估/契约文件 247 passed；记录命令、耗时与输出文件。
3. **性能基线**：数据集 A（29 场/15,302 评论/233 批次）与 B（5 场/14,997 评论/211 批次）的 `/`、`/` 筛选组合、`/analysis`、`/compare`、`/data`、采集片段；数据集 A 副本 SHA-256 与历史 `backup/dev-42-perf/baseline.txt` 的 31/33 SQL 对照说明。
4. **回滚方案**：
   - 代码/模板/脚本/夹具按 `backup/dev-43-pre/` 覆盖恢复；测试同样恢复（不删除新增验证需求，按需保留）。
   - 若新增 0014 索引（仅获批场景）：`alembic downgrade 0013_prompt_assembled_fingerprint` 仅删索引，不改数据；再复测确认页面行为。
   - 孤儿清理：停止应用后用 `backup/cleanup-orphans/<ts>/liveinsight.db` 替换（或依据 `orphans_dump.json` 人工恢复）；不自动回滚覆盖更高版本数据。
   - 评估夹具改动仅影响评估脚本，不影响产品运行与黄金题集；可按备份恢复旧夹具。
5. **分支/提交**：不提交、不推送、不部署；所有改动仅工作区。

---

## 7. 风险、门禁与待确认事项

| 风险 | 等级 | 缓解/验证 |
|---|---|---|
| 筛选前置改变结果顺序/前 50/当前场次补偿语义 | 中 | 纯函数单测 + 全组合对照矩阵 + 既有筛选测试；`candidate_sessions` 只做与计数无关条件 |
| `/analysis` 零 schema 不达标 | 中 | T3 先剖析实测；未达 ≤31.7 ms 时按 D-43-2 暂停提交索引方案与证据，未批不写迁移 |
| 索引迁移遗漏 downgrade / 与 `create_all` 不一致 | 中 | 仅索引、`IF EXISTS`、迁移升级/降级/重复测试、`models.py` 同步；未批不创建 |
| `PATCH room_id=""` 改动影响调用方/对比分组/采集回退 | 中 | 明确 D-43-4；覆盖响应/DB NULL/下游采集卡与对比断言；更新手册/变更记录 |
| 改夹具造成“假绿” | 中 | 固定期望断言（`ok` 5 块成功/0 invalid/指纹非空/导出；`chunk3_fail` 前两块成功第三块失败；失败场景 0 结论）；先观测再写死实际错误码，不降低断言；异常如实红灯并上报 |
| 评估脚本写真实 `data/` 或残留临时文件 | 中 | `data_dir` 指向临时目录并断言真实 `data/` 无新增；测试输出用临时路径；`TemporaryDirectory` 清理 |
| 预算对账重复计数/口径误判 | 中 | 审计脚本按 JSON 语义去重（`usage_total`/`meta_usage` 同值只计一次）；无法复现标“不可核对”；历史 JSON 哈希不变 |
| 孤儿清理误删有效数据 | 高 | 仅两类白名单 + 事务内复核审计计数 + 按主键精确删 + 强制备份校验 + dump 全列 + 前后外键/完整性/表计数对比 + 回滚 + 真实库执行前再次确认；白名单外拒绝自动删 |
| 性能计时受机器负载影响误判 | 中 | 固定数据集、同机同轮 1 预热 5 次中位、保留全部样本、SQL 条数硬门禁、延迟异常复测并记录环境 |
| 路径边界在 Windows 大小写/联结下失效 | 中 | `resolve()` + `normcase` + `os.sep` 边界；测试覆盖 `..`、根外绝对、兄弟前缀、符号链接/目录联结；所有入口前置校验 |
| 合规关闭态仍有其他入口泄露全局地址 | 中 | 上下文 gate 关闭即清空 `global_room_url`/`collector_room_url`；模板静态/响应断言不含全局值；已检查模板仅 `_collector_panel.html` 引用；`/data` 与片段共用上下文 |
| 新增测试引入慢用例（评估端到端） | 低 | 使用内存库/Fake，测试超时合理设置；如耗时过高拆分/限制场景数但不删断言 |

### 7.1 仍需执行前确认的两个门禁（沿用 D-43-2 / D-43-7）
1. **索引迁移门禁**：T3 零 schema 实测若不达标，先提交剖析数据、索引方案与预期收益，经产品负责人确认后才新增 `0014` 迁移并复测。
2. **真实库孤儿清理门禁**：T6 完成工具与测试后，对真实 `data/liveinsight.db` 只读 dry-run 生成清单并请产品负责人确认，确认后才执行 `--execute`；执行后复核并留档。

---

**技术方案状态**：草稿，待产品负责人确认后进入 T0/T1 实现。确认前不修改任何业务代码、Prompt、模型或数据库。
