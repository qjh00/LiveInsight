# SpecDD：DEV-33 基线加固与可信度验证轮（本轮增量 PRD / Spec + 技术方案）

> **规格驱动开发（Specification-Driven Development，先定可评审规格再写业务代码）文档。**
> 适用任务：DEV-33「P0 基线加固 + P1 条件触发式迭代」（V1.1-P1 收尾与校准）。
> 对应需求：FR-DEMO-001（演示一键走查）、FR-ANL-001（分析执行错误语义）、NFR-MAINT-001（可观测性）、NFR-SAFE-001（仓库可恢复性）、AI-EVAL-001（同口径 A/B 评估规范）、RES-USER-001（最小真实用户试用）。
> **状态**：待产品负责人评审。增量规格，未涉及的既有需求（docs/03-PRD.md 全部 P0/P1/P2）保持有效，不重写产品 PRD。
> **本轮流程**：场景快捷流程（目标明确、证据充分、无提示词变更决策前不碰业务逻辑），Phase 2 含一个核心决策闸门。

---

## 0. 本轮问题与用户场景

### 0.1 当前问题（证据来源，优先级已排）

| # | 问题 | 证据 | 归属 | 影响严重度 |
|---|---|---|---|---|
| **P0-1** | **Git 仓库脏变**：DEV-30/31/32 + 关键词/趋势 + Excel/JSON 导入 + PDF/PPT 全部写在工作区未 commit，~29 modified + 40 untracked；可恢复性硬风险 | `git status` 直接可见；progress.md 标记 DEV-32"已完成"但代码未入仓 | DEBT-07 | **高** |
| **P0-2** | **评估基线数字自相矛盾**：09-evaluation-report.md §2.3 当前基线表 E003 仍写 94%（DEV-25 小样本旧基线），§9.2 写 87.62%（DEV-26 大样本终审），§3.9.1 锚定 87%；三处不同数字并存 | 同文档三处值不一致；数码电子 E003 退化只在 plus 口径出现未显式隔离 | DOC-1 | **高** |
| **P0-3** | **一键演示脚本必然失败**：demo_check.ps1 的令牌获取从页面 HTML 正则匹配 + `health.token` 兜底，但 start.ps1 根本没写令牌到文件、health 端点也不返回 token → 写请求 403，演示退出 | `scripts/demo_check.ps1` L84-91 注释自认"令牌获取失败"；demo-script.md P5 已知问题标注 | BUG-1 | **高** |
| **P0-4** | **错误 session_id 返回 500**：submit_theme_analysis / QA submit 端点缺 session 预校验，错误 session_id（别名未解析、ses_ ID 不存在）直接进 service 层 → 未捕获异常 → 500；应为 4xx | progress.md L1827 V1.0-R2-独立QA回归 P4 已知未修待办 | BUG-2 | **中** |
| **P0-5** | **QA 提示词严格支持率方向不明**：qa_map/qa_reduce 从 v5（85%）→ v7（70%），但中间经历**三变量同时变化**：换模型（plus→flash）、换评估集（26 题凑集→20 题固定集）、换 Judge 口径（单判→2 轮保守 grade）。无法区分是真退化还是口径漂移 | `backup/eval_v7_full.log` 显示 20 题 support_rate=100%、strict_full_rate=70%；v5 评估口径和 v7 完全不同 | AI-1 核心决策闸门 | **高（决策依赖）** |
| P1-1 | DEBT-06 错误分类表 + error_detail 透传（**确认已完成**，本轮改为验收确认） | model_contract.py L216-237 已覆盖 400/401/403/404/408/429 + 5xx + 其他 4xx；model_real.py 已用 redact_detail 脱敏 | DEBT-06 | ✅ 已完成 |
| P1-2 | pytest 5 条 deprecation warnings（httpx2 弃用 / lark_oapi datetime.utcfromtimestamp / mark.integration 未注册 / session-scoped fixture） | `regression_after_t11.log` 尾部 | DEBT-09 | 低 |
| P1-3 | 评估基建补全：Judge 逐条判定明细留档 + 生成端 usage 留痕 + 逐题 wall_time 留痕 | 09-evaluation-report §9.5 已登记；eval 脚本当前只写汇总不写逐题 usage | DEBT-08 | 中 |

> **说明**：AI-2（QA 边界题提示词收敛）、AI-3（Compare 引用支持率 Judge）、RES-1（最小真实用户试用）、RES-2（EVAL-007 全量 100 题）均为 **Phase 3 条件分支或暂缓项**，见 §1.3 非目标表。

### 0.2 用户场景

- **面试/演示场景**：按 README 或 demo_check.ps1 一键走查 → 现在必然在 load 步骤 403 退出；被追问 AI 效果数字时前后矛盾；仓库脏变无法展示版本演进轨迹。
- **真机评估/模型调用场景**：如果 AI-1 确认 v7 严格支持率真的劣化，那当前 active 提示词就是次优选择，所有后续功能迭代（多轮稳定性、真机走查）都应该先修提示词再继续。
- **工程可持续性场景**：所有 Git 脏变在仓库里堆成一团，新功能迭代叠加在脏变之上 → 冲突概率递增、可恢复性归零。

### 0.3 本轮目标（Phase 1 + Phase 2 必达；Phase 3 条件分支）

**Phase 1 P0（必达，零模型调用）**：
1. Git 仓库基线清理：拆分 commit 序列（DEV-30 → DEV-31 → DEV-32 → 关键词/趋势/Excel/JSON/PDF），每步可构建、测试通过、有明确 message。
2. 评估基线文档归一化：修正 09-evaluation-report.md 中三处矛盾数字，分列 plus 口径和 flash 口径两个基线，所有评估结果显式标注口径。
3. 一键演示修复：start.ps1 把启动令牌写入 `data/.session_token`，demo_check.ps1 优先从文件读，文件不存在再 fallback 页面正则。
4. 分析提交错误语义修复：routes_analyses.py / routes_qa.py submit 端点先校验 session 可解析 + 存在性，失败返回 404/400 而非 500。
5. DEBT-06 验收确认：执行一遍真实 mock 模型调用，确认 error_detail 透传到 run records 完整可观测。

**Phase 2 核心决策闸门（必达，约 ¥2-3 + 2 小时夜间挂机）**：
6. 同条件复跑 qa v5 vs v7 并排 A/B（同 20 题评估集、同 qwen3.8-flash 生成、同 qwen3.8-flash Judge、同 2 轮保守 grade 口径、零其他变量）。判定：v7 严格支持率 vs v5 基线 85%。

**Phase 3 条件分支**：
- **3A 分支（v7 < 85%，确认真退化）**：qa_map/qa_reduce v8 提示词迭代 + 回归评估。
- **3B 分支（v7 ≥ 85%，确认无退化）**：最小真实用户试用验证 + 评估基建补全 + pytest warnings 清理。

---

## 1. 需求编号与适用范围

### 1.1 功能变更总表

| 事项 | 类型 | 涉及变更物 | 需求映射 | Phase |
|---|---|---|---|---|
| DEBT-07 Git 拆分提交 | 工程流程（零代码改动） | `git commit -m` 序列 + progress.md | NFR-SAFE-001 | P0 |
| DOC-1 评估基线归一化 | 文档修订 | `docs/09-evaluation-report.md`、`prompts/registry.yaml`（加口径注释） | AI-EVAL-001 | P0 |
| BUG-1 令牌持久化 | Bug 修复 | `scripts/start.ps1`（新增写文件行）、`scripts/demo_check.ps1`（优先读文件）、`.gitignore`（确认 data/.session_token 已忽略） | FR-DEMO-001 | P0 |
| BUG-2 分析提交 session 预校验 | Bug 修复 | `api/routes_analyses.py`、`api/routes_qa.py`（submit 端点先查 session 存在性） | FR-ANL-001 | P0 |
| DEBT-06 验收确认 | 验收（零代码改动） | 新建测试用例 + 跑一遍真实模型调用验证 error_detail 透传 | NFR-MAINT-001 | P0 |
| AI-1 同条件 A/B 评估 | 评估脚本执行（零业务代码改动） | `scripts/eval_qa_support.py`（复用，无修改）；运行产物落 `data/` + 结果对比 | AI-EVAL-001 | Phase 2 |
| DEBT-09 pytest warnings 清理 | 技术债 | `pyproject.toml`（markers 注册）、`tests/e2e/test_playwright.py`（fixture 改 @classmethod）、`uv.lock`（httpx2） | NFR-MAINT-001 | P1（Phase 3B） |
| DEBT-08 评估基建补全 | 评估脚本 | `scripts/eval_judge.py`、`scripts/eval_qa_support.py`（输出 usage + 逐题 wall_time） | AI-EVAL-001 | P1（Phase 3B） |
| RES-1 最小真实用户试用 | 产品研究（零代码改动） | 招募 3-5 人、走查、访谈、汇总报告 | RES-USER-001 | P1（Phase 3B） |

### 1.2 移除项

无。本轮零数据库 schema 变更、零提示词变更、零 API 签名破坏。

### 1.3 非目标（本轮明确不做）

| 非目标 | 原因 | 重启条件 | 优先级 |
|---|---|---|---|
| AI-2 QA 边界题提示词收敛 | 需 AI-1 决策先出 | 确认 v7 真退化 → Phase 3A 自动触发 | 条件分支 |
| AI-3 Compare 引用支持率 Judge | compare 功能刚上线无真实使用反馈 | 有真实 compare 任务运行记录后 | P2 |
| AI-4 数码电子 theme 退化定位 | 仅 plus 口径出现、flash 不重现；开发期间用 flash | plus 最终测试时 | P3 |
| RES-2 EVAL-007 全量 100 题 | 约 ¥10-15 高成本；当前 20 题抽样基线已有 | AI-1 完成 + v7 稳定后夜间挂机 | P2 |
| PERF-1 Map 分块并行 | 用户等待时间是否"不可接受"还未验证 | RES-1 完成后用户反馈抱怨 | P2 |
| DEBT-05 真实直播 CSV 验证 | 依赖外部授权样本 | 样本到位 | P2 |
| FEAT-P1-1 PDF/PPT 接线、FEAT-P1-2 真实采集、FEAT-P1-3 关键词效果评估、FEAT-P1-4 多轮 10 线程端到端 | 功能刚完成（PDF/PPT 依赖已加但未接线），无真实使用反馈 | 用户明确需求 + 基线稳定 | P2/P3 |
| 所有 PRD P2 功能（实时/多租户/RAG/私有化...） | PRD 已明确归 P2 | 单独立项 | P3 |

---

## 2. 输入输出

### 2.1 DEBT-07 Git 拆分提交

| 项 | 说明 |
|---|---|
| 输入 | 当前工作区脏变（DEV-30/31/32 + 关键词/趋势/Excel/JSON/PDF/PPT） |
| 输出 | 按 **DEV-30 → DEV-31 → DEV-32 → 杂项增强** 四步提交序列；每步 `git commit -m "DEV-XX: ..."` 含明确 scope；每提交后运行全量 pytest 确认可构建 |
| 副作用 | 仓库进入干净状态；后续所有变更基于最新提交叠加 |

**建议提交序列与校验**：

| 步骤 | Scope | commit message | 提交前校验 |
|---|---|---|---|
| 1 | DEV-30 场次别名 | `feat(alias): 场次别名机制（alias 列 + 统一解析 + IM/API 入口）` | pytest passes on alias-related tests + 全量回归 |
| 2 | DEV-31 多轮追问 | `feat(qa-multiturn): 多轮追问线程归属 + 上下文指代解析 + Web QA 面板` | pytest passes on qa thread tests + 全量回归 |
| 3 | DEV-32 同房间多场对比 | `feat(compare): 同房间 2-5 场主题对比（common/appeared/disappeared/changed）` | pytest passes on compare tests + 全量回归 |
| 4 | 杂项增强 | `feat(misc): 关键词/轻量趋势 + Excel/JSON 导入 + PDF/PPT 依赖` | pytest passes on keyword + xlsx/json tests + 全量回归 |

> **拆 commit 前必须先全量跑一遍 pytest 基线**，确保当前工作区是干净可构建的——如果当前脏变本身导致测试失败，先修再拆。

### 2.2 DOC-1 评估基线归一化

| 项 | 说明 |
|---|---|
| 输入 | `docs/09-evaluation-report.md` 当前文本（含三处 E003 矛盾值） |
| 输出 | 修正后文档；§2.3 基线表显式分列「qwen3.7-plus 口径」和「qwen3.8-flash 口径」两列；数码电子退化信号（仅 plus 出现）在所有引用处标注口径；registry.yaml qa_map/qa_reduce v7 changelog 追加"flash 口径基线"注释 |
| 副作用 | 零业务代码影响；仅文档修订 |

**具体修订清单**：

| 位置 | 当前值 | 修正为 |
|---|---|---|
| §2.3 基线表 EVAL-003 结论支持率 | 94% | 分两列：**plus 口径 87.62%**（DEV-26 大样本终审）/ **flash 口径 85%**（DEV-28 评估） |
| §2.3 基线表 EVAL-004 主题覆盖率 | 89% | 分两列：**plus 口径 90%** / **flash 口径**（待 AI-1 补充） |
| §2.3 基线表 EVAL-007 QA 支持率 | 100% / 严格 90% | 分两列：**plus 口径 100% / 90%**（qa v4）/ **flash 口径 100% / 70%**（qa v7 待 AI-1 复核后定） |
| §9.3 退化信号③（数码电子 E003/E005） | "66.7%/33.3%" | 追加"**仅 qwen3.7-plus 口径出现；flash 口径复测不重现**" |
| registry.yaml qa_map v7 changelog | — | 末尾追加"flash 口径基线（2026-12-11）：20 题评估集、2 轮保守 grade、strict_full_rate=70%；同条件复跑后确认是真退化还是口径漂移（AI-1 决策闸门）" |

### 2.3 BUG-1 令牌持久化

| 项 | 说明 |
|---|---|
| **输入** | 应用启动后生成的一次性 boot_token（内存中） |
| **输出** | 启动完成后 `data/.session_token` 文件被写入（.gitignore 已忽略该路径）；demo_check.ps1 优先从文件读，文件不存在再 fallback 页面 HTML 正则匹配；两种方式都失败时提示手动获取 |
| **副作用** | 零安全边界变化——令牌仍只存在内存 + 临时文件（重启不保留，start.ps1 下次启动会覆盖写入），非持久化；文件权限默认 Windows 本地可读写，不对外暴露 |

**变更清单**：

| 文件 | 改动 |
|---|---|
| `scripts/start.ps1` | 启动脚本最后增加一行 PowerShell，执行 `Set-Content -Path "data/.session_token" -Value "$boot_token"`（应用启动后控制台打印令牌时同步写文件） |
| `src/liveinsight/app.py` | 启动时生成 boot_token 后，除了 `print("X-Session-Token: ...")`，同时写入 `Path("data/.session_token").write_text(boot_token)` |
| `scripts/demo_check.ps1` | §4 令牌获取逻辑调整优先级：① 读 `data/.session_token` 文件 → ② 页面 HTML 正则匹配 → ③ health.token 兜底 → 失败提示 |

> **注意**：token 只写内存 + 临时文件（应用重启重新生成并覆盖写文件），不是持久化存储。`.gitignore` 已包含 `data/` 整目录，不会被提交。

### 2.4 BUG-2 分析提交错误语义

| 项 | 说明 |
|---|---|
| **输入** | 前端/IM 提交分析请求时传入的 `session_id`（可能是错误 ID、不存在的 alias、或格式不合法） |
| **输出** | 提交端点在调用 service 前先做确定性预校验：① session_id/alias 可解析；② session 存在；③ session 有 `room_id`（对比功能需要）。校验失败 → 返回 404（SESSION_NOT_FOUND）或 400（SESSION_ALIAS_INVALID），**不进入 service 层**、**不产生 run**、**不返回 500** |
| **副作用** | 零业务逻辑变化——当前"错误 session_id 直接进 service → 抛异常 → 500"只是路由层缺预校验导致的 uncaught exception，service 层本身不应该被调到不存在的 session |

**变更清单**：

| 文件 | 改动 |
|---|---|
| `api/routes_analyses.py` submit 端点 | 新增预校验：`service.get(session_id)` 或 alias 解析 → None 时 raise AppError("SESSION_NOT_FOUND", status_code=404, ...) |
| `api/routes_qa.py` submit 端点 | 同上；QA submit 还需要校验 session 有已完成的 theme run（QA 依赖主题快照） |
| `tests/integration/` | 新增至少 4 条集成测试：错误 session_id → 404、不存在 alias → 404、格式非法 → 400、正确 session_id → 正常 202 |

### 2.5 DEBT-06 验收确认

| 项 | 说明 |
|---|---|
| **输入** | model_real.py 真实 HTTP 调用的失败响应 |
| **输出** | 执行一遍真实模型调用（或假模型强制注入错误），确认：① classify_http_status 覆盖 400/401/403/404/408/429/5xx/其他 4xx → BAD_REQUEST；② redact_detail 脱敏后的 error_detail 完整透传到 run.error_detail_masked 字段；③ 前端运行记录 API 可观测到脱敏详情 |
| **副作用** | 零业务代码改动（如果现有实现已正确）；仅执行验收测试 + 写测试用例锁定 |

### 2.6 AI-1 同条件复跑 qa v5 vs v7 并排 A/B（核心决策闸门）

| 项 | 说明 |
|---|---|
| **输入** | qa_map/qa_reduce v5 与 v7 提示词（registry 当前 v7 active、v5 deprecated）；固定 20 题评估集（每品类 4 题）；qwen3.8-flash 生成 + Judge；2 轮保守 grade 口径；同一 5000 条评论数据 |
| **输出** | 并排对照结果 JSON（落 `data/eval_ab_v5_v7_{timestamp}.json`），包含每题 full/partial/none 判定汇总 + 严格支持率对比；**决策**：v7 严格支持率 ≥ v5 基线 85% → 确认无退化，走 Phase 3B；v7 < 85% → 确认真退化，走 Phase 3A |
| **副作用** | 零业务代码改动、零提示词切换（active 维持 v7 或 v5 直到决策落地）；仅评估运行 |

**运行条件严格固定**：

| 变量 | 固定值 |
|---|---|
| **生成模型** | qwen3.8-flash（当前开发期间模型，零变量） |
| **Judge 模型** | qwen3.8-flash（同模型保证评分口径一致） |
| **评估集** | 固定 20 题（每品类按 theme_tag 分层轮转 4 题；题号 list 与 v5 评估完全相同，见 backup/eval_v7_full.log 抽样题号） |
| **Judge 口径** | 2 轮保守 grade（两轮取较差档） |
| **数据** | 同 5000 条模拟评论（golden-2026-12-07） |
| **temperature** | 生成 0.0；Judge 0.0 |
| **输出** | full/partial/none 三档 + 每题 2 轮 grade 明细 |
| **预算** | 约 40 题次 × 2 段（qa_map + qa_reduce）× 2 轮生成 + 约 80 次 Judge 判定 ≈ 200 次 qwen3.8-flash 调用 |
| **费用估算** | Token Plan 折算 ≈ ¥2-3；夜间折扣更低 |

**运行脚本调用（复用现有脚本，零修改）**：
```
.\.venv\Scripts\python.exe -B scripts/eval_qa_support.py
  --sample-per-category 4
  --prompt-override qa_map=v5,qa_reduce=v5
  --run-tag v5_baseline
  --judge-model qwen3.8-flash
  --judge-rounds 2
  --judge-policy conservative

.\.venv\Scripts\python.exe -B scripts/eval_qa_support.py
  --sample-per-category 4
  --prompt-override qa_map=v7,qa_reduce=v7
  --run-tag v7_candidate
  --judge-model qwen3.8-flash
  --judge-rounds 2
  --judge-policy conservative
```

> **AI-1 是本轮核心决策闸门**——它的结果直接决定 Phase 3 是修提示词还是进真实用户试用。评估必须安排在**夜间 22:00-08:00 折扣时段**执行，且评估期间**不得启动本地应用**避免与评估并发调用触发 DashScope 限流。**执行前必须获得产品负责人明确预算批准**。

---

## 3. 业务规则（确定性，由程序保证）

### 3.1 Git 拆分（DEBT-07）

1. 每次 commit 必须是「可构建、测试通过、scope 单一」的原子提交——拆分顺序由依赖关系决定：DEV-30 → DEV-31 → DEV-32 → 杂项（DEV-31 依赖 DEV-30 alias，DEV-32 依赖 DEV-30 session 查询）。
2. 每步 commit 后必须跑全量 pytest 确认零回归——如果某步引入回归，停在该步修复后再继续。
3. progress.md 在最后一个 commit 追加一条"DEV-33 Phase 1 基线加固"记录。

### 3.2 评估基线归一化（DOC-1）

1. 所有 EVAL-002/003/004/007 数字都**显式标注口径**（plus / flash），不再省略。
2. 同指标不同口径的数字不得混写在同一格——基线表改为双列结构。
3. registry.yaml prompt 版本 active/deprecated 指针不变；本轮只 changelog 追加注释。

### 3.3 令牌持久化（BUG-1）

1. 启动令牌写入 `data/.session_token`（相对工作区路径，不写 C 盘）。
2. 每次启动覆盖写入——令牌只在内存 + 临时文件，应用重启令牌失效且旧文件被覆盖。
3. `.gitignore` 已包含 `data/` 整目录，文件不会被提交进仓库。
4. demo_check.ps1 令牌获取优先级：文件 → 页面正则 → health.token 兜底 → 提示手动获取。

### 3.4 分析提交 session 预校验（BUG-2）

1. submit 端点在调用 service 前，先做确定性预校验（**路由层，fail-closed**）：
   - session_id 可解析为真实 `ses_` ID（alias 先查 sessions.alias 唯一索引）；
   - session 存在；
   - （QA submit 额外）session 有至少一条 succeeded 的 theme_analysis run。
2. 任一校验失败：返回 404（SESSION_NOT_FOUND 或 SESSION_ALIAS_INVALID）或 400（QA 缺前置分析 → SESSION_NO_THEME_ANALYSIS），**不产生 run**。
3. 成功通过预校验后才进 service 层——service 层本身的 session 不存在检查（比如并发删除窗口）作为第二层防御，仍返回 4xx。
4. 错误响应结构沿用 DEV-01 统一格式（code/message/stage/next_action），不返回 500。

### 3.5 DEBT-06 验收确认

1. 验收测试覆盖：HTTP 400/401/403/404/408/429/500 → 正确分类；其他 4xx → BAD_REQUEST；5xx → SERVER_ERROR；UNKNOWN 仅兜底。
2. error_detail 脱敏规则：sk-/sk-sp- token → `***`、Bearer 后内容 → `***`、邮箱手机号 → `***`、超长截断 ≤200 字符。
3. 脱敏后的 error_detail 必须完整透传到 `runs.error_detail_masked` 和 `run_chunks.error_detail_masked`（应用层落库时不再次处理）。

### 3.6 AI-1 同条件 A/B

1. 生成模型、Judge 模型、评估集、Judge 口径四个变量必须**全部固定**，不得在两次运行中改变其中任何一个。
2. 生成模型 temperature=0.0（保证确定性）；Judge temperature=0.0。
3. 评估集固定为 20 题（每品类按 theme_tag 分层轮转 4 题，题号 list 与 v5 评估完全相同）。
4. Judge 两轮判定取低档（保守 grade），正确拒答不计入支持率分母（沿用 EVAL-007 既有规则）。
5. 结果对比仅统计：严格支持率（full/n_scored）。阈值：v7 ≥ v5 基线 85% → Phase 3B；v7 < 85% → Phase 3A。

---

## 4. 变更后的业务流程

### 4.1 Git 拆分流程

```
Phase 1 Step 1: 全量 pytest 基线跑通（当前脏变 → 确认可构建）
Phase 1 Step 2: git stash 所有脏变 → 逐个 commit
  commit 1: DEV-30（alias）→ pytest 验证
  commit 2: DEV-31（multiturn QA）→ pytest 验证
  commit 3: DEV-32（compare）→ pytest 验证
  commit 4: 杂项增强（keywords + xlsx/json + pdf/pptx）→ pytest 验证
Phase 1 Step 3: 最终全量 pytest 确认与 Step 1 基线一致
Phase 1 Step 4: git log --oneline -10 确认提交序列
```

### 4.2 BUG-1 令牌持久化流程

```
旧：start.ps1 → python -m liveinsight → stdout 打印令牌（唯一获取途径）
新：start.ps1 → python -m liveinsight → stdout 打印令牌
                                      → app.py 同时写入 data/.session_token
demo_check.ps1：启动后先读 data/.session_token → 有 → 直接用；无 → 页面正则 → 有 → 用；无 → health.token → 有 → 用；无 → 提示手动获取
```

### 4.3 BUG-2 分析提交流程

```
旧：POST /api/v1/analyses/theme {session_id: "错误ID"}
    → service.run_theme_analysis("错误ID")
    → service 内部抛未捕获异常 → 500 无信息

新：POST /api/v1/analyses/theme {session_id: "错误ID"}
    → 路由层预校验：service.get("错误ID") → None
    → raise AppError("SESSION_NOT_FOUND", status_code=404, next_action="请检查 session_id 或别名")
    → 不进入 service 层、不产生 run
```

### 4.4 AI-1 决策闸门流程

```
Phase 2 Step 1: 夜间 22:00 后，本地应用暂停（防并发）
Phase 2 Step 2: eval_qa_support.py --prompt-override qa_map=v5,qa_reduce=v5 --run-tag v5_baseline
Phase 2 Step 3: eval_qa_support.py --prompt-override qa_map=v7,qa_reduce=v7 --run-tag v7_candidate
Phase 2 Step 4: 比对严格支持率
  v7 85%+ → Phase 3B（用户验证 + 基建补全）
  v7 < 85% → Phase 3A（v8 提示词迭代 + 回归评估）
Phase 2 Step 5: 产品负责人拍板 Phase 3 方向
```

---

## 5. 异常与安全边界

| 场景 | 处理 | HTTP / 行为 | 归属 |
|---|---|---|---|
| DEBT-07 Git 拆分时某步引入回归 | 停在该步修复 → 修完再继续下一 commit；如果回归来自未提交代码自身（当前脏变），先全量 pytest 修到 0 failed 再拆 | 阻塞拆分流程 | 工程纪律 |
| BUG-1 启动时 data/ 目录不可写 | data/.session_token 写入失败 → 打印警告但不阻断应用启动（令牌仍会 stdout 打印）；demo_check.ps1 自动降级到页面正则 | 警告但应用可用 | fail-soft |
| BUG-1 demo_check.ps1 两种途径都拿不到令牌 | 提示用户手动获取（从启动日志或页面源码 hx-headers）；**不提供无鉴权后门** | 脚本退出，提示手动 | fail-closed |
| BUG-2 session 并发删除窗口：路由层预校验通过但 service 层 session 已被删 | service 层 SessionNotFoundError → 捕获返回 404；不返回 500 | 404 | 双层防御 |
| DEBT-06 验收测试中遇到未覆盖的 HTTP 状态码（如 422/423/424/431/451） | 先查 classify_http_status 当前映射——如果 422/423/424 已归入 BAD_REQUEST（当前实现是 400-500 之间的 4xx 全归 BAD_REQUEST），则验收通过；如果发现任何明确缺口 → 追加映射 + 测试 | fail-closed | DEBT-06 验收 |
| AI-1 评估过程中遇到 DashScope 限流（429） | eval_qa_support.py 内置重试队列（3 轮、120s 冷却）→ 自动恢复；全部重试失败 → checkpoint 续跑 | 自动恢复或续跑 | 评估基建 |
| AI-1 评估遇到 Judge 判定超时（>30s/题） | 跳过该题、标记 excluded；最终判定基于有效题数（≥18 题有效即可，<18 题则重跑该题） | 跳过并留档 | 评估边界 |
| Phase 2 评估完成后产品负责人无法立即拍板 Phase 3 方向 | 评估产物完整留档（run JSON + 对比结果 + 决策建议）；Phase 3 暂停等待拍板；期间 P0 其余项（DEBT-07/DOC-1/BUG-1/BUG-2/DEBT-06 验收）全部完成 | Phase 2 决策阻塞 Phase 3 | 流程约束 |

### 5.1 AI-1 预算风险（单独强调）

> **本轮所有真实模型调用（AI-1 主评估约 ¥2-3，Phase 3A 提示词收敛评估若触发约 ¥5-8）总计不超过 ¥11**。执行前**必须获得产品负责人明确批准**（可在规格评审时一并拍板，或执行前单独确认）。夜间折扣时段执行可进一步降低费用。**产品负责人可随时中途叫停并结算已消耗额度**。

---

## 6. 与现有功能及历史数据的兼容要求

1. **零数据库 schema 变更**：本轮不修改任何表结构、不加列、不迁移；所有改动在应用层/路由层/脚本层。
2. **零 API 签名破坏**：routes_analyses.py / routes_qa.py submit 端点的请求/响应 JSON 结构不变——只是错误 session_id 的响应从 500 变成 404/400。
3. **零提示词切换**：registry.yaml active 指针（theme_map/v4、theme_merge/v4、qa_map/v7、qa_reduce/v7、compare_merge/v2）本轮零改动；AI-1 只是评估，不切换 active。
4. **零运行记录兼容性问题**：既有 run 记录（包括 status=failed 的 500 记录）保持原样，不回填、不修正——BUG-2 修复只影响新提交的请求。
5. **Git 历史只新增不改写**：拆分 commit 全部用 `git commit`，**不使用 git rebase / reset / force push**，保证可回溯。
6. **DEBT-06 验收不改变现有错误处理逻辑**：只验证现有实现是否完整，如发现缺口追加映射但不改已覆盖的映射关系。
7. **AI-1 复跑不污染生产数据**：评估使用假模型数据还是真实模型调用由 eval_qa_support.py 默认配置决定；**生产数据库（data/liveinsight.db）不变**——评估脚本全部用独立的 eval 数据集，不写生产 DB。

---

## 7. 验收标准（GWT + Given-When-Then，逐条可验证）

### 7.1 DEBT-07 Git 拆分（4 条）

| 编号 | 场景 | 预期 |
|---|---|---|
| A-33-07-01 | 拆分后仓库 `git log --oneline -5` | 能看到 DEV-30 alias → DEV-31 multiturn → DEV-32 compare → 杂项 的 4 个 commit；每个 commit message scope 明确 |
| A-33-07-02 | 每步 commit 后跑全量 pytest | 995+ passed、0 failed（基线） |
| A-33-07-03 | 拆分后 `git status` | working tree clean（无脏变） |
| A-33-07-04 | `git diff HEAD~10..HEAD -- tests/` | 能看到每个 DEV 的测试文件集中在各自 commit，不跨 scope |

### 7.2 DOC-1 评估基线归一化（3 条）

| 编号 | 场景 | 预期 |
|---|---|---|
| A-33-01-01 | §2.3 基线表 EVAL-002/003/004/007 | 每项都有 "plus 口径" 和 "flash 口径" 两个数值；数码电子退化信号在 E003/E004/E005 行追加 "仅 plus 口径出现" 注释 |
| A-33-01-02 | 全文本搜索 "94%" | 只出现在 DEV-25 历史旧基线（§3.7 里 2026-12-08 首轮基线 70% 升 90% 的演进轨迹），**不在** §2.3 当前基线表中 |
| A-33-01-03 | registry.yaml qa_map v7 changelog | 末尾追加 flash 口径基线注释 |

### 7.3 BUG-1 令牌持久化（5 条）

| 编号 | 场景 | 预期 |
|---|---|---|
| A-33-02-01 | 应用启动后 `data/.session_token` 文件 | 存在、内容是启动令牌（32+ 字符 alphanumeric）；控制台 stdout 打印的令牌与文件内容一致 |
| A-33-02-02 | 应用重启后再启动 | `data/.session_token` 被覆盖写入新令牌（旧令牌已失效，符合一次性语义） |
| A-33-02-03 | `.gitignore` 包含 `data/` | `git status` 显示 data/ 目录内容全部被忽略，不进入仓库 |
| A-33-02-04 | demo_check.ps1 正常走查 | POST /api/v1/demo/load 返回 200，不 403；整个脚本退出码 0 |
| A-33-02-05 | demo_check.ps1 在 data/.session_token 不存在时（手动删文件） | fallback 到页面正则匹配 → 正常工作（或提示手动获取，退出码非 0 但给出明确指引） |

### 7.4 BUG-2 分析提交错误语义（6 条）

| 编号 | 场景 | 预期 |
|---|---|---|
| A-33-03-01 | POST /analyses/theme {session_id: "ses_fake1234"} | 404 + code=SESSION_NOT_FOUND + next_action 提示检查 session_id；**不产生 run** |
| A-33-03-02 | POST /analyses/theme {session_id: "alias_not_exist"} | 404 + code=SESSION_ALIAS_INVALID |
| A-33-03-03 | POST /analyses/theme {session_id: "格式非法"} | 400（Pydantic 拦截，非 session 预校验） |
| A-33-03-04 | POST /qa submit {session_id: "有 session 但无 theme analysis"} | 400 + code=SESSION_NO_THEME_ANALYSIS + next_action 提示先跑主题分析 |
| A-33-03-05 | POST /analyses/theme 并发窗口：session 刚被删 | 404；不 500；run 不产生 |
| A-33-03-06 | POST /analyses/theme 正确 session_id | 202 + run_id + status=queued；正常进入 service 层 |

### 7.5 DEBT-06 验收确认（3 条）

| 编号 | 场景 | 预期 |
|---|---|---|
| A-33-04-01 | Mock 模型强制注入各种 HTTP 错误 | 400→BAD_REQUEST、401→AUTH_ERROR、403→AUTH_ERROR、404→NOT_FOUND、408→TIMEOUT、429→RATE_LIMIT、500/502/503/504→SERVER_ERROR、422/423/424/431→BAD_REQUEST、UNKNOWN 仅兜底 |
| A-33-04-02 | error_detail 脱敏 | `sk-xxx` → `***`、`Bearer sk-sp-xxx` → `Bearer ***`、邮箱手机号 → `***`、超长截断 ≤200 字符 |
| A-33-04-03 | 失败 run 落库 | `runs.error_detail_masked` 非空且是脱敏后的响应体摘要；前端运行记录 API 可观测 |

### 7.6 AI-1 同条件 A/B（决策闸门，3 条）

| 编号 | 场景 | 预期 |
|---|---|---|
| A-33-05-01 | 运行 v5 基线 + v7 候选后对比 | 并排 JSON 输出；每题有 full/partial/none + 2 轮 grade 明细；汇总含严格支持率 + 支持率 + none + 有效题数 |
| A-33-05-02 | 有效题数 ≥ 18（Judge 超时/跳过不超 2 题） | 判定有效 → Phase 2 流程继续；< 18 → 重跑该题 |
| A-33-05-03 | 严格支持率对比 | v7 ≥ 85% → Phase 3B；v7 < 85% → Phase 3A |

### 7.7 Phase 3 条件分支验收（Phase 3A 或 3B 触发后）

| 编号 | 场景 | 预期 |
|---|---|---|
| A-33-06-01（3A 分支） | qa_map/qa_reduce v8 提示词迭代 | 严格支持率 ≥ v5 基线 85%（消变量同条件复跑）；registry 切 v8 active；全量 pytest 回归 |
| A-33-06-02（3B 分支） | 最小真实用户试用 | 3-5 人、用 mock 数据走完整导入→分析→证据核对→报告→一键演示流程；汇总报告记录：① 是否感知证据核查价值；② 是否真的点击查看证据；③ 对引用失败即拒绝的态度；④ 对 mock 数据 vs 真实数据的区分感知 |
| A-33-06-03（3B 分支） | DEBT-08 评估基建补全 | eval_judge.py 输出 usage + 逐题 wall_time；eval_qa_support.py 每题结果含生成 usage 与 wall_time；Judge 逐条判定（含 theme_tag + grade + notes）完整留档 |
| A-33-06-04（3B 分支） | DEBT-09 pytest warnings 清理 | pytest 全量回归 warnings 降至 0 |

---

## 8. TDD 测试设计（先红后绿，先写测试再写实现）

### 8.1 Phase 1 P0 测试清单

| 用例 | 模块 | 场景 | 预期 | 优先级 |
|---|---|---|---|---|
| UT-33-01 | scripts/start.ps1（集成） | 启动后 data/.session_token 存在且内容等于 stdout 打印 | 红：文件不存在；绿：存在且一致 | 高 |
| UT-33-02 | scripts/demo_check.ps1（集成） | 正常走查 POST /demo/load | 红：403 退出；绿：200 + exit 0 | 高 |
| UT-33-03 | scripts/demo_check.ps1（集成） | data/.session_token 被删文件 | fallback 到页面正则成功 或 明确提示 | 中 |
| UT-33-04 | api/routes_analyses.py（集成） | 错误 session_id submit theme | 红：500；绿：404 | 高 |
| UT-33-05 | api/routes_analyses.py（集成） | 不存在的 alias submit theme | 红：500；绿：404 | 高 |
| UT-33-06 | api/routes_qa.py（集成） | 有 session 但无 theme run 时 submit QA | 红：500/失败状态；绿：400 + SESSION_NO_THEME_ANALYSIS | 高 |
| UT-33-07 | api/routes_analyses.py（集成） | 正确 session_id submit theme | 红：被新增预校验意外拦截；绿：202 + run_id | 高 |
| UT-33-08 | domain/model_contract.py（单元） | classify_http_status 覆盖 400/401/403/404/408/429/500-505/422-424/431/451 | 红：有缺口；绿：全覆盖 | 高（DEBT-06 验收） |
| UT-33-09 | adapters/model_real.py（集成） | 真实错误 → error_detail 脱敏后落 run | 红：error_detail 空；绿：脱敏非空可观测 | 高（DEBT-06 验收） |
| UT-33-10 | 全量回归 | 995 passed 基线在所有改动后保持 | 零 regression | 高 |

### 8.2 Phase 2 AI-1 不需要 TDD（评估不写业务代码）

### 8.3 Phase 3 测试（条件触发后再写，不在本轮规格中承诺）

---

## 9. 影响范围、依赖与风险

### 9.1 影响模块

| 模块 | 改动类型 | 说明 |
|---|---|---|
| `scripts/start.ps1` | 新增 1 行 PowerShell | 写令牌文件 |
| `src/liveinsight/app.py` | 新增 ~5 行 Python | 写令牌文件（备用，start.ps1 通过时 app.py 路径也可写） |
| `scripts/demo_check.ps1` | §4 令牌获取逻辑改写 | 优先文件 → 正则 → health → 提示 |
| `.gitignore` | **不改**（`data/` 已忽略） | 确认即可 |
| `src/liveinsight/api/routes_analyses.py` | submit 端点新增预校验（~10 行） | session 存在性 + alias 解析 |
| `src/liveinsight/api/routes_qa.py` | submit 端点新增预校验（~15 行） | session 存在性 + 有 theme run |
| `src/liveinsight/tests/integration/` | 新增 7+ 条集成测试 | 预校验场景 + demo_check 集成 |
| `docs/09-evaluation-report.md` | 纯文档修订（§2.3 + §9.2 + §3.7 + 数码电子退化注释） | 零代码 |
| `prompts/registry.yaml` | 纯 changelog 注释追加（qa_map v7 末尾） | 零业务逻辑 |
| `src/liveinsight/domain/model_contract.py` | **零改动**（DEBT-06 验收确认已有覆盖） | 只加测试锁定 |

### 9.2 依赖事项

| 依赖 | 说明 | 前置 |
|---|---|---|
| DEBT-07 Git 拆分必须在最前 | BUG-1/BUG-2/DOC-1 全部在当前脏变工作区之上改动 → 必须先拆 commit 基线干净 | 无 |
| AI-1 必须安排在夜间 22:00-08:00 | 利用 DashScope 夜间折扣时段；避免与本地应用并发触发限流 | Git 拆分完成 + 产品负责人预算批准 |
| AI-1 决策决定 Phase 3 方向 | Phase 3A（v8 提示词）和 Phase 3B（用户验证 + 基建）完全不同的工作包 → AI-1 是分叉闸门 | AI-1 完成 + 产品负责人拍板 |
| Phase 3A 或 3B 的预算批准 | Phase 3A 额外 ¥5-8；Phase 3B 零代码开销但需要产品负责人配合用户招募 | AI-1 结果出来后 |

### 9.3 风险与对策

| 风险 | 概率 | 影响 | 对策 |
|---|---|---|---|
| Git 拆分时某步 commit 测试失败（脏变自身已有回归） | 低 | 高（阻塞拆分） | 拆分前先全量 pytest，确认 995 passed 再开始；如有回归先在脏变上修完 |
| AI-1 夜间执行时 DashScope 整体不可用（429/503 集中爆发） | 低（夜间是低峰期） | 中（评估延期） | eval 脚本内置重试队列 + checkpoint 续跑；如果整体不可用改约次日同一时段 |
| Phase 3B 用户招募不到 3-5 人 | 中 | 中（RES-1 延期） | 产品负责人朋友圈/抖音生态朋友先问；实在不行降到 2 人也可，但结论需标注"小样本" |
| BUG-1 start.ps1 路径下写 data/.session_token 失败（PowerShell 执行策略/权限） | 极低（本机正常） | 低（demo_check 降级） | app.py 也写一份（应用启动时 Python 侧兜底）；demo_check 降级到页面正则 |
| BUG-2 预校验引入性能开销 | 极低（一次 db.get 查询） | 极低 | session.get 走 session_id 主键索引，O(1) |

### 9.4 回滚方案

所有改动均为**增量**：DEBT-07 拆分出的 4 个 commit 可以逐个 `git revert`；BUG-1/2 的路由层新增代码可以注释删除；DOC-1 文档修订可以 `git checkout HEAD -- docs/09-evaluation-report.md` 恢复。**本轮不做 schema 变更，零数据迁移风险**。

---

## 10. 预算与时间线（精确到小时级别）

| Phase | 事项 | 耗时 | 预算 | 依赖 |
|---|---|---|---|---|
| **1** | DEBT-07 Git 拆分 + pytest 基线 | 2-3h | 0 | 无 |
| **1** | DOC-1 评估基线归一化 | 1h | 0 | Git 拆分后 |
| **1** | BUG-1 令牌持久化（start.ps1 + demo_check.ps1 + 测试） | 2h | 0 | Git 拆分后 |
| **1** | BUG-2 分析提交预校验（routes + 测试） | 3h | 0 | Git 拆分后 |
| **1** | DEBT-06 验收确认 | 1h | 0 | Git 拆分后 |
| **2** | AI-1 同条件 A/B 评估（夜间挂机 + 人工判定） | 2h（挂机）+ 0.5h（人工比对） | **¥2-3** | Phase 1 全部完成 + 预算批准 |
| **3A**（条件） | qa v8 提示词迭代 + 回归评估 | 1 天开发 + 2h 评估 | **¥5-8** | AI-1 结果 v7<85% |
| **3B**（条件） | RES-1 最小用户试用 + DEBT-08/09 | 2-3 天（用户招募时间不确定） | 0（代码）+ 时间成本 | AI-1 结果 v7≥85% |
| **汇总** | Phase 1 + Phase 2 必达 | 约 **1 个工作日** | **¥2-3** | |
| **汇总** | 含条件分支 Phase 3 | 最多额外 1-3 天 | 最多 **¥11** | |

---

## 11. 尚待产品负责人确认的关键问题

> 以下问题在本轮规格评审后、执行前需要产品负责人明确拍板。不涉及核心业务歧义的小问题可在执行中直接决策。

| 编号 | 问题 | 选项 | 建议 | 影响 |
|---|---|---|---|---|
| **Q1** | AI-1 评估预算 ¥2-3 是否批准？AI-1 + Phase 3A 条件分支总计上限 ¥11 是否批准？ | A) 批准 ¥11 上限 B) 只批准 AI-1 ¥2-3 C) 暂缓 AI-1 先执行 Phase 1 | **建议 A**——¥11 上限可覆盖两种可能（v7 退化 → Phase 3A、v7 稳定 → Phase 3B）；如果选 B 则 Phase 3A 可能临时叫停 | 直接决定 AI-1 是否能执行 |
| **Q2** | Git 拆分后是否需要立即 `git push` 到远程仓库，还是先本地 commit 等 Phase 1+2 全部完成再统一 push？ | A) 每步 commit 后立即 push B) 本地先积累、Phase 2 后统一 push | **建议 A**——每步 commit push 后远程仓库也有备份，避免本地再次脏变时丢轨迹 | 影响仓库安全 |
| **Q3** | Phase 3 RES-1 最小用户试用的最低人数门槛：**3 人**还是 **2 人**？（如果 3 人难招） | A) 3 人（严格） B) 2 人（务实） | **建议 B**——2 人也能验证核心差异化是否被感知；结论需标注"小样本" | 影响 RES-1 能否落地 |
| **Q4** | DEBT-09 pytest warnings 清理（httpx2 / lark_oapi datetime / mark.integration / session-scoped fixture）是否在 Phase 3B 做？还是暂缓？ | A) Phase 3B 做 B) 暂缓到真正升级 pytest 10 或 httpx 主版本时 | **建议 A**——半天工作量，让全量回归真正 0 warning；不影响功能，只影响升级安全 | 影响代码整洁度 |

---

## 12. 本轮明确不做的范围（回顾 PRD）

为防止范围失控，以下 PRD 条目本轮**不改动任何实现、不重写任何逻辑**，仅在 Spec 中登记触发条件：

| PRD 条目 | 本轮状态 | 重启条件 |
|---|---|---|
| FR-FS-001 飞书远程入口 | 已完成（DEV-29） | 触发条件已满足、零后续 |
| FR-QA-002 多轮追问 | 已完成（DEV-31） | 触发条件已满足、零后续 |
| FR-CMP-001 同房间多场对比 | 已完成（DEV-32） | 触发条件已满足、零后续 |
| FR-TREND-001 关键词与轻量趋势 | 已完成 | 触发条件已满足、零后续 |
| FR-IMP-003 授权数据导入增强 | 已完成（CSV+XLSX+JSON） | 触发条件已满足（Excel 已支持）；真实 CSV 验证等 DEBT-05 |
| FR-RPT-002 PDF/PPT 报告 | 依赖已加（reportlab + python-pptx）、API 端点未暴露 | Phase 3B 或 P2 等用户明确对外分享需求 |
| FR-COL-001 真实采集 | **未触发** | 合规确认（OPEN-007）未成立 |
| FR-RT-001 实时雷达 / FR-PLAT-001 多平台 / FR-MULTI-001 多租户 | **P2** | 单独立项 |
| 所有 AI 提示词新版本（v8+） | **Phase 3A 条件触发** | AI-1 确认 v7 真退化后 |
| 所有数据库 schema 变更 | **本轮零** | 无触发 |

---

## 13. 成功判定（本轮验收清单汇总）

| # | 验收项 | 结果 |
|---|---|---|
| 1 | Git 拆分：4 原子 commit、working tree clean、每步全量回归 995 passed | □ |
| 2 | 评估基线归一化：§2.3 双列口径、数码电子退化显式隔离 | □ |
| 3 | BUG-1 修复：start.ps1 写令牌文件 + demo_check.ps1 优先读文件 + 脚本退出码 0 | □ |
| 4 | BUG-2 修复：submit 端点 session 预校验 + 错误 session → 404 + 6 条 GWT 测试 | □ |
| 5 | DEBT-06 验收：分类表全覆盖 + error_detail 脱敏透传 | □ |
| 6 | AI-1 同条件 A/B：v5 vs v7 20 题并排对照 + 产品负责人 Phase 3 方向拍板 | □ |
| 7 | Phase 3A 或 3B 对应验收项（条件触发后勾选） | □ |

---

## 附录 A：AI-1 决策树

```
AI-1 同条件复跑
  │
  ├─ v7 strict_full_rate < 85% ?
  │   YES ──▶ Phase 3A：qa v8 提示词迭代（约 1 天开发 + ¥5-8 评估）
  │            └─ 目标：strict_full_rate ≥ 85% + support_rate 100% + none=0
  │            └─ 达标 → registry 切 qa_map/qa_reduce v8 active
  │
  └─ v7 strict_full_rate ≥ 85% ?
      YES ──▶ Phase 3B：
              1. RES-1 最小真实用户试用（3-5 人，产品研究零代码）
              2. DEBT-08 评估基建补全（usage + wall_time + 逐条判定）
              3. DEBT-09 pytest warnings 清理
              4. 汇总用户反馈 + 进入 P2 规划
```

---

## 附录 B：与历史 Spec 格式对齐说明

本 Spec 沿用 DEV-26/27/28/29/30/31/32 已确立的格式：

1. 增量规格（不重写产品 PRD）
2. 0 本轮问题 → 1 需求编号 → 2 输入输出 → 3 业务规则 → 4 变更流程 → 5 异常边界 → 6 兼容要求 → 7 验收标准（GWT） → 8 TDD 测试设计 → 9 影响/依赖/风险 → 10 预算时间线 → 11 待确认问题

差异：Phase 2 含一个核心决策闸门 → 在 §3.6、§5.1、§10、附录 A 中显式表达条件分支流程。
