# 决策记录（Decision Log）

> 用途：记录影响产品范围、数据边界、架构与交付形态的关键决策，避免后续讨论反复。
> 规则：每条决策记录日期、背景、选项、结论、影响与复议条件；已确认决策不因个人偏好随意推翻。

## 1. 决策清单

| 编号 | 决策 | 结论 | 日期 | 状态 |
| --- | --- | --- | --- | --- |
| D1 | 首版直播类型 | 抖音电商带货，验证后再扩展 | 2026-12-04 | 已确认 |
| D2 | 首版数据来源 | 授权评论文件 + 模拟数据/评论流回放（离线回放）；真实采集为 P1，需合规确认 | 2026-12-04 | 已确认 |
| D3 | 飞书定位 | Web 页面为主管理界面，飞书机器人为远程管理入口 | 2026-12-04 | 已确认（本人开发，可复用） |
| D4 | 实时分析 | 首版只做播后复盘；实时为 P1/P2 | 2026-12-04 | 已确认 |
| D5 | 产品目标 | 个人作品集/演示 | 2026-12-04 | 已确认 |
| D6 | 评论数据保留 | 仅本地保存，提供删除与保留期限 | 2026-12-04 | 已确认 |
| D7 | MVP 技术栈与工程选型 | Python 3.12 + FastAPI + Jinja2/HTMX + SQLite/SQLAlchemy Core + 进程内 asyncio + OpenAI 兼容模型网关；详见 `06-tech-selection.md` | 2026-12-04 | 已确认 |

---

## 2. 决策详情

### D1 首版直播类型：抖音电商带货

- **背景**：直播类型决定评论价值密度。娱乐直播评论以情绪互动为主，电商直播评论常包含尺码、价格、库存、发货、质量等购买相关信息。
- **选项**：A. 抖音电商带货；B. 泛直播；C. 娱乐互动。
- **结论**：先选 A，验证后再扩展。
- **影响**：用户画像、演示数据、评论分类口径、复盘报告模板均以电商带货为准。
- **复议条件**：若访谈发现目标团队几乎不复盘评论，或评论主要由客服系统处理，则重新评估细分。
- **关联**：[01-user-research.md](file:///e:/AI/AI-Portfolio/LiveInsight/docs/01-user-research.md) 第 2.1 节。

### D2 首版数据来源：授权文件 + 模拟/评论流回放

- **背景**：真实采集涉及平台条款、访问控制、隐私与稳定性风险；公开演示不能依赖第三方直播网站可用性。
- **选项**：A. 真实采集；B. 授权评论文件；C. 模拟数据/评论流回放。
- **结论**：首版采用 B+C；真实采集列为 P1，且必须先完成合规确认。
- **影响**：P0 的演示与测试全部使用可授权、可脱敏、可复现的数据；采集模块只做保留与合规评估，不作为首版卖点。
- **复议条件**：取得明确的平台授权或法务确认后，再评估真实采集进入 P1。
- **关联**：01 文档第 3.6、5.1、6.5 节。

### D3 飞书定位：Web 主界面 + 飞书远程入口

- **背景**：旧项目是“Streamlit 管理页面 + 飞书机器人”的双入口形态。飞书机器人便于远程发起分析、接收结果。
- **结论**：Web 页面作为主管理界面（P0）；飞书机器人作为远程管理入口（P1，作品集演示亮点）。
- **核查记录（2026-12-04，已更正）**：
  - **更正说明**：此前检索的两个路径不是完整源码；实际源码位于 `E:\AI\资料\20-课件\douyin_assistant`。
  - 已确认仓库内存在完整飞书接入：`app/im_feishu.py`（`lark-oapi` 长连接、私聊、白名单、`event_id` 去重）、`app/im_commands.py`（`/help`、`/sessions`、`/analyze`、`/task`）、`app/task_service.py`（四态任务）、`scripts/feishu_bot.py`（启动入口）。
  - 离线测试：`test_im_feishu.py`（20 例）、`test_im_commands.py`（15 例）、`test_im_business_flow.py`（4 例）；真机验证记录为 2026-11-15（长连接、`ping` 回显、四条命令、任务成功）。
  - 旧进度文档记录全量 458 collected / 447 passed / 7 skipped / 4 deselected，但部分测试标注“重建中”，迁移前需重跑。
  - 产品负责人于 2026-12-04 确认：该目录代码为本人开发，授权成立，可复用/重构。
- **Q4 已确认**：P1 复用旧实现；仍需做适配、网页与任务服务的一致性收敛、新仓库入库与全量回归。
- **影响**：飞书不作为 P0 的阻塞项；P1 可复用旧实现，不必从零重写，但仍需适配与回归。
- **复议条件**：若复用成本高于重写，则改为参考设计思路重写；若用户明确飞书是唯一工作入口，则提升为 P0。

### D4 实时分析：首版只做播后复盘

- **背景**：实时采集与分析需要持续连接、稳定性保障、合规确认和更高的工程复杂度；播后复盘已能验证核心价值。
- **结论**：首版只做播后复盘；实时评论采集、实时告警列为 P1/P2。
- **影响**：P0 不承诺“实时”；演示脚本不依赖直播进行中；数据导入/回放是主路径。
- **复议条件**：若访谈显示播中问题发现是最高频痛点，且合规与稳定性可保障，则提升实时能力优先级。

### D5 产品目标：真实可用产品（兼作个人能力作品集）

- **背景**：项目同时存在“真实用户价值”和“求职作品集”两种目标，容易导致范围膨胀。
- **结论**：按真实可用产品标准开发，同时作为个人能力作品集；不按商业产品承诺 SLA。
- **影响**：
  - 验收重点转为“问题真实 + 闭环完整 + 证据可信 + 工程可复现”。
  - 不要求证明市场规模或付费转化；付费意愿验证降级为可选。
  - 必须保留真实用户研究证据，不能用“演示效果好”替代“问题真实”。
  - 每项技术选择都要能解释“解决了什么问题、代价是什么”，不为技术标签堆叠。
- **关联**：01 文档第 5.3 节“作品集目标对首版范围的约束”。

### D6 评论数据保留：仅本地，可删除

- **背景**：评论可能包含昵称、订单、联系方式等个人信息；公开演示需要脱敏。
- **结论**：默认仅本地保存（SQLite/本地文件），提供删除与保留期限说明。
- **影响**：不默认上传云端；演示数据必须脱敏或使用模拟数据；导出报告需检查是否包含敏感信息。
- **复议条件**：若未来需要多人协作或云端部署，必须重新评估加密、权限、保留期限与合规。

### 2.7 第二阶段定位决策（Q1–Q8）

| 编号 | 决策 | 确认结果 |
| --- | --- | --- |
| Q1 | 最终定位 | A 播后复盘证据助手 |
| Q2 | MVP 报告格式 | HTML + Markdown 两者 |
| Q3 | 导入格式 | CSV |
| Q4 | 飞书 P1 复用方式 | 复用旧项目实现 |
| Q5 | 真实采集是否进入 P1 | 是，需合规确认 |
| Q6 | MVP 是否包含单轮自然语言提问 | 包含 |
| Q7 | 产品名 | 沿用 LiveInsight |
| Q8 | 演示/试用受众 | 真实用户自助体验与离线复现；不为面试受众特化（2026-12-04 修订，见 §2.8） |

> 来源：[02-product-positioning.md](file:///e:/AI/AI-Portfolio/LiveInsight/docs/02-product-positioning.md) 第 10 节。定位决策已确认，但用户需求假设仍需访谈验证。

### 2.8 第三阶段 PRD 评审决策（2026-12-04：Q8 修订 + OPEN-001~018 确认）

| 编号 | 决策 | 确认结果 |
| --- | --- | --- |
| Q8（修订） | 演示/试用受众 | 由“面试官”修订为“真实用户自助体验与离线复现”；产品按真实可用项目标准开发，删除面试相关表述；演示包改为新用户自助试用入口 |
| OPEN-001 | 默认保留期限 | 默认手动删除，可配置保留期限 |
| OPEN-002 | 主题体系 | 5–8 个主题，电商通用分类，可配置 |
| OPEN-003 | 报告固定章节 | 场次信息、主题、证据、覆盖、运行元数据 |
| OPEN-004 | 单次分析上限 | 5,000 条；5,000 条以内全量分块、不抽样；超过 5,000 默认拒绝，用户显式选择后可采样并披露（2026-12-04 架构阶段修订，原 10000 条口径作废） |
| OPEN-005 | 单轮问答范围 | 仅当前场次/范围；允许总结型问题 |
| OPEN-006 | 飞书 P1 复用 | 复用旧实现，先审计（KEEP/REFACTOR/REPLACE/REMOVE/NEW） |
| OPEN-007 | 真实采集 | 合规确认后再设计 |
| OPEN-008 | 多用户/权限 | MVP 单用户本地；P2 再做 |
| OPEN-009 | 删除策略 | 手动删除为主、到期仅提示不自动删除；备份策略待定 |
| OPEN-010 | 模型与缓存演示 | 模型无关；缓存演示需明确标注 |
| OPEN-011 | 语言范围 | 中文为主，英语等放 P2 |
| OPEN-012 | 性能目标值 | 先测基线再定，标 TBD-基线 |
| OPEN-013 | 演示数据来源 | 模拟数据 + 自建样例（产品负责人已生成）；真实授权样例待补充 |
| OPEN-014 | 昵称展示 | 默认脱敏；原始昵称仅本地可见 |
| OPEN-015 | 引用校验 | MVP 自动校验合法性（零容忍），支持性人工抽检 |
| OPEN-016 | 场次平台/房间号 | 平台默认抖音；房间号用户输入、默认为空（非必填）；平台扩展放 P2 |
| OPEN-017 | CSV 规范 | UTF-8、逗号、标准双引号；Excel 兼容放 P1 |
| OPEN-018 | 空档判定 | 按导入批次/时间间隔标记（阈值可配置） |

> 来源：[03-PRD.md](file:///e:/AI/AI-Portfolio/LiveInsight/docs/03-PRD.md) §16（v0.2）。OPEN-009 的备份策略、OPEN-018 的阈值默认值仍为 TBD，不阻塞 P0 开发，在对应模块实现时细化。

### 2.9 第四阶段 UX 设计评审决策（2026-12-04）

> 产品负责人确认“按建议方案一次通过”，04-UX-design.md 升至 v0.4。

| 编号 | 决策 | 结论 |
| --- | --- | --- |
| UXQ-01 | P-05 分析与 P-06 问答的页面关系 | 同页分栏：分析为主、问答在右；窄屏切换标签页 |
| UXQ-02 | 证据面板形态 | 右侧抽屉，支持 `?evidence=` 深链，保留结论上下文 |
| UXQ-03 | 昵称脱敏格式 | “用户A3F2（脱敏）”，保留后缀便于区分同一人 |
| UXQ-04 | 独立复核中心页 | MVP 不设独立页，用页面内提示 + 运行记录标记；P1 升级为队列 |
| UXQ-05 | 缓存演示是否纳入 MVP | 不纳入 MVP，仅保留“若未来提供必须标注”规则（同步 OPEN-010） |
| UXQ-06 | 空档判定阈值 | 做成可配置，默认值测基线后定，不写死数字（同步 OPEN-018） |

### 2.10 第六阶段技术选型决策（2026-12-04，已确认）

> 来源：[06-tech-selection.md](file:///e:/AI/AI-Portfolio/LiveInsight/docs/06-tech-selection.md) v0.1（已通过）。以下结论已由产品负责人确认；进入第七阶段开发计划，但 POC 未通过前不开始全面业务开发。

| 编号 | 决策 | 结论 | 主要放弃方案 |
| --- | --- | --- | --- |
| TS-01 | Web 技术栈 | FastAPI + Jinja2 + HTMX + Alpine.js；前后端不分离 | React/Vite SPA、Streamlit |
| TS-02 | API 契约与校验 | Pydantic v2 + FastAPI | dataclasses 手写校验、SQLModel |
| TS-03 | 持久化与迁移 | SQLite（WAL）+ SQLAlchemy 2.0 Core + Alembic | 标准库 `sqlite3` 手写迁移、重量级 ORM |
| TS-04 | 后台任务 | 进程内 `asyncio` 队列 + 数据库运行状态 | FastAPI BackgroundTasks、Celery + Redis |
| TS-05 | 模型供应商 | 默认 DeepSeek API；Qwen 备选；Ollama 可选 | 单一供应商锁定、OpenAI 作为默认 |
| TS-06 | 模型接入 | `httpx` + OpenAI 兼容 HTTP + JSON Schema + Pydantic | 官方 SDK 多套接入、自由文本正则解析 |
| TS-07 | 提示词注册表 | YAML + Markdown + SHA-256 | 数据库热更新、硬编码字符串 |
| TS-08 | 分块编排 | 自研确定性 Map-Reduce 编排器 | LangGraph/LangChain、同步串行 |
| TS-09 | CSV 导入 | 标准库 `csv` + Pydantic | pandas、polars |
| TS-10 | 报告渲染 | Jinja2 HTML + markdown-it-py | React SSR、WeasyPrint |
| TS-11 | 打包启动 | `uv` + 虚拟环境 + `python -m liveinsight` | Docker Compose 作为唯一方式、PyInstaller |
| TS-12 | 测试 | pytest + pytest-asyncio + httpx + Playwright | unittest + Selenium、纯手工 |
| TS-13 | 日志观测 | 标准库 logging + SQLite 运行账本 | OpenTelemetry + Jaeger、Langfuse |
| TS-14 | 本地安全与配置 | 回环绑定 + 启动令牌 + Origin/CSRF + 环境变量 | 不做鉴权、完整账号登录 |
| POC-GATE | 开发前验证门槛 | POC-01~11 通过后再进入全面开发 | 跳过 POC 直接开发 |

> 架构侧默认项：`05-architecture.md` §19.2 的 OPEN-ARCH-01/04~11 已于 2026-12-04 按建议默认执行；其中具体数值仍为 `TBD-基线`，由 POC 产出真实基线后再定。

### 2.11 DEV-26 可信度补强轮决策（2026-12-08，已确认）

> 来源：specs/dev-26-credibility-round.md §10（Q1~Q6）与 §14.2（D1~D2）。DEV-26 范围由该增量规格扩展（吸收迭代事项 AI-01/02/03 + DEBT-01~04），旧计划文字保留不改写。

| 编号 | 决策 | 结论 |
| --- | --- | --- |
| Q1 | Git 范围 | 仅本地仓库（不推远端）；`评论模拟数据/` 与 PDF 授权状态不明，不入库 |
| Q2 | v4 切 active 门槛 | EVAL-005 < 15%（不劣化底线，期望 ≤ 10%）且其余三指标不劣化，四条全过才切换 |
| Q3 | EVAL-007 验收口径 | 本轮只测不设阈值（遵循 PRD §12.1，测得基线后下轮设目标） |
| Q4→D1 | EVAL-007 评估规模 | ~~全量 100 题~~ → **2026-12-08 执行中修订：每品类抽 4 题共 20 题建立首轮基线**（全量 5000 条数据跑 QA，≈1.5 小时、≈¥0.2、断点续跑；抽样按 theme_tag 分层轮转并在报告披露口径）。100 题全量留下轮或夜间挂机。修订原因：全量跑遭遇上游瞬时拒绝大面积失败（见错题本），先以小样本建立可信首轮基线 |
| Q5 | 补档范围 | 只补 DEV-21~25 事实 + 记录"DEV-26 范围由本规格扩展"，旧计划文字不改写 |
| Q6 | 正确拒答口径 | 单独统计"正确拒答率"，支持率分母只含有证据支持需求的题目 |
| D2 | `_smoke_judge.py` 处置 | 删除（临时调试脚本，AGENTS.md 五.9 禁留类） |
| — | v4 实验期注册表状态 | status="deprecated" 表示"已登记未激活"（注册表仅 active/deprecated 两态，不扩枚举） |
| — | DEBT-04 修复选型 | pyproject `pythonpath=["."]`（一行、无新依赖、双命令等效），弃 tests/__init__.py 与"只改文档"两案 |
| — | demo 幂等偶发缺陷修复（T8 发现，产品负责人确认方案 A） | demo 加载改固定基准时间 `MOCK_DEMO_BASE_TIME`（mock_source/demo_data 各 1 处），跨秒重复加载零插入的幂等承诺确定性成立；弃"测试冻结时间"（掩盖真实场景）与"去重键去秒桶"（改变核心去重语义）两案 |
| DEV-26 后续 1 | theme v4 门槛判定方式（2026-12-08 产品负责人确认） | **加大 Judge 样本量再判**：eval_judge 的 EVAL-002 当前每主题只评前 2 条证据，重判时评全部证据；A/B themes_detail 已留档，重判只需 Judge 调用、无需重跑主题生成。v4 在大样本重判全过前保持实验版 |
| DEV-26 后续 2 | EVAL-007 全量 100 题（2026-12-08 产品负责人确认） | **不强制再测**（成本顾虑）：20 题抽样基线已满足"先测基线"目标；100 题全量降级为可选，待 qa 提示词改版回归或下轮设阈值需要更小抽样误差时再夜间挂机 |
| DEV-26 后续 3 | QA 回答细节词溢出收敛（2026-12-08 产品负责人确认执行） | qa_map.v4 / qa_reduce.v4 落地（v3 只增不减 + 细节增补禁令/评价性转述禁令/多数暗示禁令），registry 登记 deprecated=未激活；EVAL-007 20 题复测对照 v3 基线（支持率 100%/严格 70%），不劣化且有改善才切 active |
| DEV-26 后续 4 | 技术债登记 DEBT-06（2026-12-08 产品负责人确认） | `model_contract.classify_http_status` 仅映射 401/403/429，其余 4xx 归 UNKNOWN 黑盒；`RealModelGateway.call_structured` 返回时丢弃 `error_detail` → 长时评估排障困难（本次全量 EVAL-007 大面积失败即受此所累）。缓解：评估脚本层失败重试队列已兜底；根治：扩展错误分类表 + error_detail 透传，下轮处理 |
| DEV-26 后续 5 | 成本事故修正（2026-12-09） | 实际消费 ¥67.13（当月账单）vs 估算 ¥2，差 30 倍。根因：①EVAL-009 单价假设误用 DeepSeek 美元单价（$0.27/$1.10）当人民币，真实账单价 qwen3.7-plus ¥2/M 输入 + ¥8/M 输出；②DEV-24 调试期 6 轮全量评估无成本刹车。09 报告 4 处成本数字已修正（保留原值标注作废）。新红线：评估先报预算经批准才跑、脚本补 usage 真实留痕（待办）、单价以账单为准 |
| DEV-26 后续 6 | 模型与订阅策略（2026-12-09 产品负责人确认） | 订阅百炼 Token Plan Lite（¥39/月，sk-sp- 专属 Key + 专属网关，Credits 计费约按量 2~3 折，夜间 22:00-08:00 4 折）。开发/冒烟/放量评估用 **qwen3.8-flash**（订阅内最便宜档）；**正式基线 + Judge 固定 qwen3.7-plus**（评审口径不漂）。qwen-turbo 已于 2026-10-10 下线（替代关系核实）；qwen-flash 不在订阅清单但 5 题契约验证已通过（30/30 调用零 Schema 错误），结论对 flash 档有参考意义 |
| DEV-26 后续 7 | 网关自动配对（2026-12-09） | `RealModelConfig._default_base_url` 增加 sk-sp- 前缀自动配套 Token Plan 网关（MODEL_BASE_URL 显式配置优先），保证"替换 API Key 后按原方式调用"成立；eval_qa_support 的 Judge 网关固定 qwen3.7-plus。注意：IDE 会话沿用启动时的进程环境快照，改环境变量后需重启 IDE 或在命令内从用户级环境读取 |
| DEV-26 后续 8 | qa v4 复测转正（2026-12-09 执行，DEV-26 后续 3 落地） | EVAL-007 20 题复测：支持率 100% 保持、严格支持率 90%（v3 首测 70%，+20pp）、none=0 → 满足"不劣化且有改善"，**qa_map/qa_reduce v4 切 active**、v3 转 deprecated（注册表/契约门禁 62 passed）。细节词溢出 partial 由 6/20 收敛为 2/20 |
| DEV-26 后续 9 | theme v4 大样本终审（2026-12-09 执行，DEV-26 后续 1 落地） | 全证据对称重判（v3 31 主题/385 判定 vs v4 33 主题/418 判定）：E005 30.86%→15.24%、E003 87%→87.62%、E002 100%→99.74%、E004 89%→90%。照旧四指标口径：三条未过（005 差 0.2pp、003 门槛 94% 连 v3 自身都未达、002 差 1 条）→ **不切 active，保留 v3，v4 继续实验版**。门槛锚定与大样本现实脱节，下轮裁决"改锚/加样本"；首次重判曾误用单品类报告致样本不对称，结论作废重跑（评估脚本缺"应含全部品类"输入校验，入需求池） |
| DEV-27-1 | DEV-27 范围与 K1~K4 默认项（2026-12-09 产品负责人"全部按建议执行"） | V1.0-R1 执行体验与可靠性轮 = UX-01 + BUG-01 + DEBT-06 + 评估基建小改；K1 API 响应改 run_id+状态（破坏性小变更，前端唯一调用方同版本改造）、K2 重试 3 次退避 1→4→16s ±20% jitter、K3 600s 启动恢复、K4 评估单轮调用上限 1500 超限中断留档。规格：specs/dev-27-execution-reliability-round.md |
| DEV-27-2 | 启动恢复终态语义（2026-12-09 实现偏离备案） | 规格 §8.1.5 字面写标记 FAILED(PROCESS_INTERRUPTED)，实现采用 `RunStatus.INTERRUPTED` + `RunErrorKind.RUN_INTERRUPTED` + `RunStage.STARTUP_RECOVERY`——§8.1.5 语义等同（终态、不阻塞新任务、可重新分析），沿用既有状态机避免终态定义分叉；前端展示"上次运行中断，可重新分析" |
| DEV-27-3 | 既有断言变更 2 处（2026-12-09，规格 §6.5 预告范围内逐条记录） | ① `test_error_kind_enum_values` 期望 8→10 类（MODEL_BAD_REQUEST/MODEL_NOT_FOUND，§8.3.1 要求）；② e2e `_setup_full_flow` 提交后轮询 `GET /api/v1/runs/{run_id}` 至终态（后台化后同步假设失效）。均未降低验收标准 |
| theme-v4-门槛-1 | theme v4 门槛方向裁决（2026-12-09 产品负责人选定方案 A） | **门槛重校：以同口径 v3 大样本为锚 + 绝对线按大样本重校**。旧门槛锚定 DEV-25 小样本旧基线（E003≥94%、E005<15%）失真——E003 94% 连 v3 自身大样本（87%）都不可达。新门槛：E005 ≤16% 且显著优于 v3、E003 ≥v3 同口径、E002 ≥99.5%、E004 ≥v3 同口径。按新门槛大样本终审四项全过 → **theme_map/theme_merge v4 切 active，v3 转 deprecated**（注册表指针切换，契约门禁 62 passed，提示词文件零改动）。弃方案 B（维持绝对线+加样本，94% 不可达问题绕不开且多花评估费）与方案 C（维持现状，v4 幻觉率减半的改善不落地） |
| V1.0-R2-1 | DEBT-05 真实 CSV 验证口径（2026-12-09 产品负责人拍板） | **先用模拟 CSV 走通链路**：用与"评论模拟数据/"同表头的模拟 CSV 验证导入→分析链路连通性，明确标注"模拟数据、非真实直播验证"，不声称真实验证完成；真实直播 CSV 样本到位后补验出结论（PRD SEC-002/009 数据来源可证明，不把未授权数据当真实验证） |
| V1.0-R2-2 | 演示脚本交付位置（2026-12-09 产品负责人拍板） | 新建 `docs/demo-script.md`（FR-DEMO-001 交付物：新用户完整链路 + 每步预期结果 + GWT 验收对照），README 链接，不并入 deployment.md |
| V1.0-R2-3 | SEC-004/007 界面化补齐（2026-12-09 产品负责人"两项都补上"） | SEC-004：分析工作台外发横幅 + 首次提交 confirm 确认（egress_ack 仅一次），按实际生效网关判定（Fake 时显示"数据不出本机"）；SEC-007：preview/delete 响应附 retention_notice（backup/logs 位置+保留原因+文件计数）。6 用例先红后绿，全量 638 passed，安全清单 SEC-004/007 转 ✅ |
| 模型策略-1 | 开发期模型使用策略收紧（2026-12-09 产品负责人定） | 项目后续开发一律使用 **qwen3.8-flash**（通义千问 Flash 档，订阅内最便宜档）；**开发期间禁止使用 qwen3.7-plus**；历史文档/评估基线记录仍保留 qwen3.7-plus 口径不改写；产品负责人认为足够上线前，再用 qwen3.7-plus 做一次最终测试（正式基线口径）。本决策收紧并替代 DEV-26 后续 6/7 中"开发期评估/Judge 固定 qwen3.7-plus"的用法——开发期一切模型调用（含评估与 Judge）一律 qwen3.8-flash，qwen3.7-plus 仅保留给上线前最终测试与历史记录口径。**2026-12-09 产品负责人确认：上述理解正确（Judge 亦随开发期切 flash）** |
| V1.0-R2-4 | V1.0-R2 交付检查结论（2026-12-09） | 本轮目标全部达成（theme/qa v4 转正、收口交付物、SEC-004/007 界面化、QA 回归修复 P1/P2/P3/P6、AI Evals 对比通过带 3 项改进项）；双命令全量 642 passed ×2 + 真实服务全链路走通 → **具备版本交付条件（可打版本候选）**；遗留 P4/P5（minor）与 3 项评估改进项入需求池下轮处理；无上线数据，**实际用户价值=待验证**。git 提交/推送/发布待产品负责人授权，未授权前只备交付材料不执行发布 |
| V1.0-R3-1 | 走查暂缓 + DEV-28 启动 + P1/P2 顺序落 PRD（2026-12-09 产品负责人定） | ① V1.0 退出条件"新用户独立走查"**暂缓执行**（先不实现），过渡期以自走查 + demo-script 走查记录为证据；影响：V1.0 正式定版时点顺延；回滚：产品负责人随时可恢复该退出条件。② **DEV-28 可信度收尾轮启动**（规格 specs/dev-28-trustworthiness-closing-round.md 已认可）；开发期模型一律 qwen3.8-flash（模型策略-1），评估跑量前按 DEV-26 成本红线报预算批准。③ P1/P2 功能实施顺序写入 PRD §15.2（P1：FS→QA-002→CMP→TREND→IMP-003→RPT-002→COL-001） |

---

## 3. 待补充信息

| 编号 | 待补充 | 影响 | 责任方 |
| --- | --- | --- | --- |
| I1 | Q4 已确认复用；完成 P1 飞书适配、新仓库入库与全量回归 | D3 的 P1 范围与可复现性 | 产品负责人/研发 |
| I2 | 可授权/可脱敏的评论数据样本 | D2 的演示与评估质量 | 产品负责人 |
| I3 | 可访谈的直播运营/主播资源 | 用户假设验证（E3） | 产品负责人 |

---

## 4. 变更记录

| 日期 | 变更 | 说明 |
| --- | --- | --- |
| 2026-12-04 | 建立决策记录，确认 D1–D6 | 第一阶段用户研究后的产品决策 |
| 2026-12-04 | 更正 D3 核查结论 | 实际源码位于 `E:\AI\资料\20-课件\douyin_assistant`，飞书接入代码完整存在；前一版“代码缺失”的结论作废 |
| 2026-12-04 | 确认 D3 代码授权 | 产品负责人确认该目录代码为本人开发，可复用/重构；P1 复用方式待阶段五审计后决定 |
| 2026-12-04 | 确认第二阶段定位 Q1–Q8 | 定位 A、报告 HTML+Markdown、导入 CSV、飞书复用、真实采集 P1、MVP 含单轮问答、沿用 LiveInsight、演示面向面试官（注：Q8 已于当日修订，见 §2.8） |
| 2026-12-04 | 修订 Q8 + 确认 OPEN-001~018 | Q8 演示受众由“面试官”修订为“真实用户自助体验”，产品按真实可用项目标准开发，删除面试相关表述；OPEN-001~018 全部确认并回填 03-PRD v0.2（含单次上限 10000 条、主题 5–8 个、默认脱敏、手动删除为主、平台默认抖音房间号可选等） |
| 2026-12-04 | 术语澄清 + 新增 P2 候选 | “离线回放”统一明确为“评论流回放”（播放已导入的结构化评论，不涉及录屏/视频/VLM/OCR）；新增 FR-IMP-004 录屏评论提取为 P2 候选（需授权录屏 + 人工标注评估集 + POC 验证），不纳入 MVP |
| 2026-12-04 | 范围边界表化 | §1.4 改为“本期不做 + 后续归属”表：实时告警归 FR-RT-001、多平台归 FR-PLAT-001（新增）、多租户/多直播间归 FR-MULTI-001、协作权限归 FR-TEAM-001、私有化/API 归 FR-ENT-001；每项标注评估触发条件。MVP 范围不变 |
| 2026-12-04 | 第四阶段 UX 评审通过 | UXQ-01~06 按建议方案确认（见 §2.9）：同页分栏、证据抽屉、脱敏格式、MVP 无独立复核页、缓存演示不进 MVP、空档阈值可配置；04-UX-design.md 升至 v0.4 |
| 2026-12-04 | 架构默认项确认 | `05-architecture.md` §19.2 的 OPEN-ARCH-01/04~11 按建议默认执行；OPEN-004 修订为 5,000 条（5,000 以内全量分块，超过默认拒绝、可显式采样） |
| 2026-12-04 | 第六阶段技术选型 | 新增 D7 与 §2.10：推荐 Python/FastAPI/Jinja2/HTMX/SQLite/SQLAlchemy/进程内 asyncio/OpenAI 兼容网关；POC-01~11 作为开发前门槛；经产品负责人确认，状态转为已确认 |
| 2026-12-08 | DEV-26 范围确认 | 新增 §2.11：可信度补强轮（AI-01/02/03 + DEBT-01~04）；Q1~Q6、D1（EVAL-007 全量 100 题）、D2（删除临时调试脚本）全部确认 |
| 2026-12-09 | DEV-27 执行与决策备案 | V1.0-R1 执行体验与可靠性轮 T1~T6 全部完成（DEV-27-1/2/3）；双命令回归 629 passed 等效全绿 |
| 2026-12-09 | theme v4 门槛裁决（theme-v4-门槛-1） | 方案 A 门槛重校（以同口径 v3 大样本为锚 + 绝对线按大样本重校）；按新门槛四项全过，theme v4 切 active、v3 转 deprecated |
| 2026-12-09 | V1.0-R2 收口轮（V1.0-R2-1/2） | 演示脚本 docs/demo-script.md、安全清单 docs/security-checklist.md、DEBT-05 模拟 CSV 链路验证（真实 CSV 待授权样本）；全量回归 632 passed |
| 2026-12-09 | SEC-004/007 界面化（V1.0-R2-3） | 外发首次确认提示 + 删除保留声明补齐；6 用例先红后绿，全量 638 passed |
| 2026-12-09 | V1.0-R2 修复轮 + AI Evals 对比评估 | QA 回归问题 P1/P2/P3 + 新发现 P6 修复（先红后绿），双命令全量 642 passed ×2 + 真实服务全链路走通；AI Evals 旧 v3 vs 新 v4 同口径对比**通过（带 3 项改进项）**，结果见 09 报告第九章 |
| 2026-12-09 | 模型策略收紧 + V1.0-R2 交付检查（模型策略-1 / V1.0-R2-4） | 开发一律 qwen3.8-flash、开发期禁用 qwen3.7-plus（历史文档口径保留，上线前用 qwen3.7-plus 最终测试）；交付判定：具备版本交付条件，发布/提交待产品负责人授权 |
| 2026-12-09 | V1.0-R3-1：走查暂缓 + DEV-28 启动 + P1/P2 顺序落 PRD | 新用户独立走查暂缓（过渡期自走查）；DEV-28 可信度收尾轮按已认可规格执行（开发期 qwen3.8-flash，评估跑量先报预算）；PRD §15.2 新增 P1/P2 功能实施顺序 |
| 2026-12-10 | DEV-28-1 评估放量与预算（试点→夜间挂机） | 试点实测：QA 单题 45.3 万 tokens / 主题单品类 40.8 万 tokens（估算曾低 6 倍，试点拦住成本事故）；批准夜间挂机放量（22:00-08:00 时段 4 折），**上限 ¥12**，超限即停；E002 每主题评 2 条（转正条件不含 E002），全证据口径留待终审需要时加测 |
| 2026-12-10 | DEV-28-2 Token Plan 新调用方法落地（弃用旧 Key） | 按产品负责人指令：sk-sp- 专属 Key + Token Plan 网关（https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1）写入项目 `.env`（gitignored）；评估脚本统一改走 `get_settings()` 读 `.env`（此前直接构造 Settings 不读 `.env`）；`RealModelConfig` 支持 base URL 自动补全 `/chat/completions`；`.env` 中 MODEL_API_KEY 优先级屏蔽旧 DASHSCOPE_API_KEY，开发期默认 MODEL_NAME=qwen3.8-flash |
| 2026-12-10 | DEV-28-3 判分口径与断点隔离（2 轮保守 grade） | 发现判分断点只按提示词版本分文件 → 旧判分被新答案静默复用（flash/plus 口径互污染）；修复为 提示词版本+生成模型+评分规则 三键（`judge_checkpoint_path`，规则版本 gr2）；QA 判分改"每题 2 轮保守 grade"（两轮取低档、rounds 明细留痕、不足 2 有效轮 → judge_failures 留档不给分）；e2e 启动夹具显式清空模型配置（空环境变量覆盖 `.env`），degraded 用例与开发机配置密闭隔离 |
| 2026-12-10 | DEV-28-4：theme v5 不做（产品负责人裁决 A） | v4-flash 基线实测：数码电子 E003=100%、E005=0% 顶格（"数码电子退化"是 plus 口径历史现象，flash 口径不复现），原 §3.3 转正条件"较 flash v4 改善"数学上无法达成 → **theme v5 不做，theme v4 保持 active**；plus 口径退化现象在评估报告留档不混比；本轮只做 qa v5（4 个 partial 有明确改进空间） |
| 2026-12-10 | DEV-28-5：qa v5 评估集口径修正 + 达标转正 | 执行前发现原计划 `--limit 20` 在全新断点下只跑黄金集前 20 题（全女装），覆盖不到食品零食-01/02，§3.3 判定无法成立 → 改用规格 REQ-28-04 点名的"20 题评估集"（每品类 4 题确定性抽样，含全部 4 个待收敛 partial），题量与获批预算口径不变。v5 臂结果：full=17/partial=3/none=0，strict_full=85%≥84.6%、食品零食-01 收敛 full（数码电子-01/家用电器-01 亦收敛，食品零食-02 仍 partial），20 题零失败 → 按 §3.3 达标，**qa_map/qa_reduce v5 切 active、v4 转 deprecated**（指针切换，契约门禁通过）。新见女装-02/美妆护肤-02 partial（生成随机性单题翻转）如实留档 |
| 2026-12-10 | DEV-28-6：DEV-28 收官 | 全量回归双命令串行等效全绿（`uv run pytest` = `uv run python -m pytest` = 664 passed，+22 = 评估基建/断点隔离/保守 grade 单测 19 + 会话预校验 3）；无既有断言改动。执行注意：双回归进程并行会互抢资源产生假错误（661+3 errors），等效验证必须串行。DEV-28 全部需求闭环（REQ-28-03 按裁决不做）；git 提交/发布仍待产品负责人授权 |
| 2026-12-10 | OPEN-006-1：旧代码审计补全 + 网页/任务服务一致性核对 | 只读补审 `task_server.py`、`view.py`、`channel*.py`、`task_trace.py` 等，迁移矩阵补齐至全模块覆盖（05-architecture §17.3）；网页/任务服务一致性核对完成（§17.6）：分析核心与业务库一致，定位 7 项结构性割裂（双库双写、结果双轨、校验严格度不一等），收敛方向已被 ADR-05/RISK-04/OPEN-ARCH-10 覆盖，无需额外架构改动。**OPEN-006 三项前置中"旧代码审计""一致性核对"已完成，"飞书权限范围确认"仍待办** |
| 2026-12-10 | DEV-29-1：D01 方案三项决策（服务化封装 + IM 接入） | 产品负责人确认：①整体方案（服务/消息接入/业务能力三层分工、单进程、复用 run_id 作任务号、新增依赖仅 lark-oapi）；②IM 业务触发 = 命令式引用场次（`/analyze <场次ID> + 时间范围 + 处理要求`，不做聊天粘贴导入）；③命令集五个 `/help /sessions /analyze /ask /task`（含单轮问答）。规格：`specs/dev-29-im-service-round.md`（REQ-29-01~06） |
| 2026-12-10 | DEV-29-2：ADR-05 解释性调整（同进程直调） | IM/任务层与主应用同进程、直调应用服务层（课程"一个程序"要求 + 产品负责人"单进程"指令），替代 OPEN-ARCH-10 原"飞书仅调本机 API"的双进程形态；ADR-05"主应用唯一写者"内核不变且更严格；`channel_tasks` 只存事件↔任务↔回复位置关联，不复制分析结果（结果单一事实源仍在 runs/conclusions） |
| 2026-12-10 | DEV-29-3：REQ-29-01 测试层级微调 | 规格 §六 `test_get_task_items_and_reply` 由 unit 提升至 integration（全栈假模型覆盖真实结论/引用组装），层级只升不降，不降低标准；其余用例按规格执行。S1 结果：新增 10 用例先红后绿，全量回归双命令串行等效全绿 **674 passed**（基线 664 + 10），零既有断言改动 |
| 2026-12-10 | DEV-29-4：冒烟暴露并修复两个既有缺陷（网关签名漂移 + 异常裸吞） | 真实模型冒烟（A-29-01-8）首跑 129ms 即败、错误仅 UNKNOWN 黑盒。排查：直连网关探针 200 排除鉴权/网络 → 分步复现（load 提示词→组装→调用）定位 `TypeError: call_structured() unexpected keyword 'chunk_count'`——`RealModelGateway` 签名偏离 ports/model_gateway.py 协议（Fake/Http 对齐，故假模型 675 测试全绿拦不住），且 `_map_chunk`/`_map_chunk_qa` 裸 `except` 吞异常掩盖根因（另发现失败处理分支误访问 `AnalysisResult.attempts`，修复）。修复：Real 签名对齐协议、裸 except 保留异常类型+脱敏细节、失败分支改用 `chunk_failed`；TDD 新增签名契约测试 + 异常细节回归 + 失败分类回归（先红后绿）。修复后真实冒烟 **succeeded**（282s，1197 条评论→6 主题），全量回归双命令等效全绿 **679 passed**（基线 664 + 15），断言口径不降 |
| 2026-12-10 | DEV-29-5：运行记录观测缺口归 S5 处置（不在 S1 扩围） | 冒烟核对发现 runs 表 `model_id`/`prompt_id`/`prompt_version` 从未被任何代码写入（历史遗留），运行记录无法持久化区分真实/模拟模型；`run_chunks.attempts` 落库值与实际不符。判定为既有观测缺口（对应迁移矩阵 AM-20 run_log REFACTOR），归入 REQ-29-05（S5 运行观测）一并修复，S5 验收新增"运行记录可查模型 ID 与提示词版本"。S1 冒烟的真实/模拟区分以启动横幅（RealModelConfig vs FakeModelGateway）、耗时（282s 真实 vs <1s 假）与本次决策记录为证据 |
| 2026-12-10 | DEV-29-6：S3 飞书渠道三步完成 + 证据键管线错位缺陷修复 | S3 三步真机留证（连接 `action=connect`、原样回复 echo、五命令 `action=command` ×5，`/analyze`/`/ask` 真实业务任务回发+mark_reply 记账）。真机复验暴露**证据键管线错位**系统性缺陷：selection_key 只写快照未回填评论字典 → prompt_assembler 回退 comment_id → 引用全判 invalid → 永远"证据不足"（假模型夹具写死 c000001 键故 737 测试拦不住）；修复两处回填 + EchoPipeline 忠实回声回归 4 项先红后绿，主题链路真机复验通过（22/30 引用全 valid）。**/ask 问答链路修复后复验待补做**。全量回归 737 passed ×2 |
| 2026-12-10 | DEV-30-1：场次别名机制四项决策（产品负责人全部按推荐确认） | 场次引用难记（ses_ 12 位随机串），批**别名机制**（不动主键加好记别名）：①编号归属独立 DEV-30（REQ-30-01）；②任务提交入口**统一解析**（IM + HTTP API 别名/编号等价）；③别名撞车 HTTP **409 SESSION_ALIAS_TAKEN**；④别名**统一转小写**（大小写不敏感）。规则：1~32 字符、中文/字母/数字/-/_、禁 `ses_` 前缀、可空（NULL 不受唯一约束）、只在引用瞬间生效（子表落库永远真实 session_id）。规格：`specs/dev-30-session-alias.md` |
| 2026-12-10 | DEV-30-2：别名机制 TDD 先红后绿实现与回归 | 28 项新测试先红（14 failed + 7 errors）→ 实现（迁移 0003 幂等加列+唯一索引、validate_alias、resolve_session_ref 编号优先、TaskService 统一解析、IM /sessions 显示别名、API alias 字段与 409）→ 全绿。全量回归双命令串行 **765 passed ×2**（基线 737 + 28，零既有断言改动）。真机验收 A-30-01-5/9（飞书 /analyze 用别名）预算已批，待执行 |
| 2026-12-10 | DEV-30-3：真机验收通过 + /ask 证据键修复复验通过（预算经批准执行） | 飞书发 `/analyze demo`（别名）→ `run_676c62a85a10` succeeded：6 主题全部证据充分，25 条引用全 valid；`/ask demo 观众最关心什么` → `run_fd263ae0c45e` succeeded：回答证据充分、8 条引用全 valid。DB 核对：两运行 `session_id=ses_ccdc0a138ddd`（别名解析为真实编号，落库无别名污染）。**/ask 问答链路证据键修复复验通过**（修复前 10/10 invalid"证据不足"→ 现 8/8 valid"证据充分"），DEV-29-6 遗留闭环。别名归一真机留证：PATCH 发 `DEMO` 落库 `demo`。验收 A-30-01-1~9 全部达成 |
| 2026-12-10 | DEV-29-7：S4 渠道插件边界三决策（产品负责人全部按推荐确认） | ①`IM_CHANNELS` 默认 `lark`（现状兼容）；②终端渠道固定身份 `terminal` **不过 IM 白名单**（本机即信任边界，Web 写令牌把守）；③终端入口=进程内 stdin 循环线程。实现：`registry.py` 显式注册表（未注册名告警跳过）+ `terminal_channel.py` + 配置选择（未列渠道完全不装配）；两渠道共用 `ChannelContext.build_gateway` 装配（双入口一致性结构保证）。32 项先红后绿，全量 787 passed ×2 |
| 2026-12-10 | DEV-29-8：S5 运行观测三决策（产品负责人全部按推荐确认） + 观测缺口修复 | ①四条流水记**脱敏日志**（不建表）；②真机口径=FORCE_FAKE+终端渠道（零成本，标注模拟）；③HTTP 直提第四条记 `task_reply_skipped`。实现：每任务四条流水（submitted/started/finished/replied|failed|skipped）；runs 落 `model_id`+map/merge 两套提示词版本与 SHA（真实/模拟可区分）；`run_chunks.attempts` 回填真实次数（根因：主题链路外层自管块记录从不回填，恒 0）；幂等终态跳过记流水（真机暴露口径问题，守"恒四条"）。真机两例留证（正常四条流水 + 受控回复失败 `send:OSError` 结果保留可重发）。顺带修复既有 flaky 测试 `test_token.py`（随机令牌末位恰为 X 时误还原，约 1/52 偶发；测试假设缺陷非产品缺陷）。9 项先红后绿，全量 796 passed ×2 |
| 2026-12-10 | DEV-29-9：S6 收口（REQ-29-06） | README/部署文档补渠道接入与扩展指引、progress/decision-log 更新、DEV-29 规格补轮验收记录（A-29-01/03/04/05 全达成）与扩展判断（新增 IM/新增业务/多人/长期在线各自改哪里）；OPEN-006 飞书权限范围随 S2 白名单落位闭环。交接走查可复现（specs/dev-29-im-service-round.md §十二） |
| 2026-12-11 | DEV-31-1：v6 评估未达标 + 根因定位（约束溢出） | EVAL-007 v5+v6 同批 A/B 各 20 题（qwen3.8-flash）：v5 strict 85%、v6 75%，v6 退化 4 题未达标。逐题对比 + Judge 理由 + 渲染器确认：v6 多轮约束区块无条件渲染（渲染器为正则替换 `{var}`，不支持 `{% if %}` 条件），首轮空上下文时保守措辞溢出改变证据键选取；v5 跨天稳定（85%）排除抽样波动。v6 保持实验版不切 active，主链路零影响。 |
| 2026-12-11 | DEV-31-2：v7 修复 + 同批 A/B 坐实抽样噪声 + 切 active | v7 基于 v6 仅改约束区块措辞（加生效闸门"上下文为空时忽略本区块全部规则"+ 各规则"上下文非空时"条件前缀），v6 只读保留。v7 首次评估 70% 疑似退化；因退化题 Judge 两轮自相矛盾（R1 partial/R2 full）+ 20 题规模 v5 自身波动 ±2~3 题，疑噪声。同批并行 A/B（选项 A，预算经批准）：v5/v7 同时间窗口同题集均 90%（18/20），20 题中 18 题判定一致、仅 2 题镜像对消 → 坐实 70% 为抽样噪声，v7 无真实退化。切 active：registry 仅改 status 指针（qa_map/qa_reduce v7 active、v5 deprecated），不动提示词文件，v5/v6 可回滚。全量回归 884 passed / 0 failed。 |
| 2026-12-11 | DEV-31-3：飞书真机走查 A-31-01-9 通过 | 应用启动确认飞书渠道 connected（ws://msg-frontier.feishu.cn）；用户飞书发 /sessions → /ask demo 首轮 → /ask demo 追问。DB 证据：两轮共用 thread_id=thr_d10d7e4571f5、turn_no 1→2、prompt_version=7、均 succeeded（基线 max thread_id=None，首条线程记录）。语义证据：追问回答精准收敛到价格维度并给出具体数字（129/109/159/满200减30），"那"指代第 1 轮上下文解析成功。DEV-31 多轮追问（REQ-31-01）全部闭环。 |
| 2026-12-12 | DEV-33-1：基线加固迭代全部通过（P0+Phase 2+Phase 3B） | 1117 passed / 零回归。核心成果：①Git 4 原子 commit 拆分（DEV-30→31→32→杂项→P0）；②评估基线双列口径归一；③BUG-1 令牌持久化（复用 DEV-27 env 钩子，零 app.py 改动）；④BUG-2 session 预校验三关（存在→alias→theme run）+ HTTP header 中文 latin-1 编码 bug 发现并修复（QA 独立 QA 独有发现，latin-1 违规触发 UnicodeEncodeError 被全局 Exception handler 吞掉 → 500）；⑤DEBT-06/08/09 验收（错误分类+脱敏、评估基建补 usage/wall_time、pytest warnings 169→4）；⑥Phase 2 AI-1 v5 vs v7 同条件 A/B：strict_full_rate 90%=90% ≥ 85% 门槛，逐题一致率 90%（18/20），确认 v7 多轮约束闸门不引入首轮退化 |
| 2026-12-12 | DEV-33-2：registry.yaml v7 changelog 补 Phase 2 证据 + SessionNotFoundError 三处同名不同类统一 | qa_map/qa_reduce v7 changelog 追加 DEV-33 Phase 2 A/B 评估结论（谁/什么条件/什么结果/什么决策），转正决策有真实执行证据。SessionNotFoundError 实际存在 **3 处同名不同类**（sessions.py / comments.py / imports.py 各自独立定义，id 全不同），之前交付复盘只数了 2 个——这是 Python `from module import Name` 隐蔽陷阱：except 类匹配是身份比较（is/isinstance），配对正确不会出错但新人易混淆。统一到 sessions.py（最早+有 docstring+最多引用），其余两处改 re-export import。零业务影响，1117 passed 零回归 |
| 2026-12-12 | DEV-33-3：httpx 2.x 升级受阻 + 方案 C 验证 FR-RPT-002 实际已完成 | httpx 2.x 受 `lark-oapi 1.9.0 锁死 httpx>=0.24,<1.0` 约束无法推进（lark-oapi 2.0.0.dev0 2026-04-23 发布 5 天后被 yanked，无稳定 2.x 版本）。pyproject.toml 加 NOTE 注释说明阻塞原因。**FR-RPT-002 PDF/PPTX 报告端点**——原以为未启动，实际在 DEV-32 做 compare 功能时**完整导出链路已全部就绪**：pyproject.toml 有 reportlab≥4.0 + python-pptx≥0.6.23 依赖；report_pdf.py + report_pptx.py 两个纯函数 adapter（各含独立 unit test 13+12 条 = 25 passed，覆盖 PDF 签名/PPTX zip 签名/中文字体/空结论/纯函数隔离）；reports.py service 层已含 pdf/pptx in _FORMAT_EXT + _BINARY_FORMATS 分支渲染 + 二进制写文件 + sha256 + 幂等；routes_reports.py API 端点 Literal["html","markdown","pdf","pptx"] 已暴露 + download 按格式返回正确 media_type。**零业务代码改动**。PRD P1 顺序表 §15.2 FR-RPT-002 从"未启动"更新为"实际 DEV-32 同期完成"，P1 完成率 4/7 → **5/7** |

| 2026-12-19 | DEV-37-1：信息架构（IA）重构四项决策（产品负责人按建议确认） | ①首屏 `/` 改为「场次与数据」数据源管理中心（场次列表/新建/重命名/上传/批次/最近评论/真实采集/雷达），旧 `/sessions/{sid}` 302 到 `/?session_id=`；②分析工作台迁至 `/analysis`（选择器默认最近场次、取消写死 SessDemo、支持重命名），分享/行动项/热词/情绪洞察从旧详情页迁入；③SEC-004 外发提示只留在分析工作台，测试同步改访问路径；④本轮不加首页录屏导入入口（令牌携带另行立项）。顶栏统一固定三项「场次与数据 / 分析工作台 / 多场对比」，旧 run 书签 302 到 `/analysis`。规格：`specs/dev-37-data-source-session-ia-round.md` |
| 2026-12-19 | DEV-37-2：独立 QA 发现并修复两项高优先级交互缺陷 | QA 发现：①`#global-overview`/`#collector-panel`/`#radar-panel`/`#share-panel` 宿主用 `hx-swap="outerHTML"`，片段根节点无 id，刷新一次后容器与轮询属性被移除，采集/雷达/分享自指向按钮报 `htmx:targetError`；修复为宿主与片段内自指向按钮统一 `hx-swap="innerHTML"`。②分享按钮指向返回 JSON 的 REST 端点，点击后把 JSON 直接换入面板；新增 HTML 片段 `POST /sessions/{sid}/share-panel/start|stop`（保留既有 JSON API 契约与写令牌/Origin 校验）。全量回归修复后 1500 passed，对抗脚本 0 失败，Playwright+Fake 26 项通过。真实模型/真实采集人工走查 A-37-36 可选未执行；超长名称既有输入层返回 422 与规格文字 400 偏差保留。 | 已完成（自动化）；A-37-36 待按需验证 |
| 2026-12-19 | PERF-OPT-AIEVAL：AI Evals 不通过，候选版不标记可发布 | 旧版（3 个 AI 文件回退 HEAD 隔离快照）vs 候选新版配对评估：黄金问题 5 品类核心/历史失败、边界（关键证据后置）、全量 5000 条单题、主题 800 条、Reduce 20 key 边界；每版共 36 次生成调用，Judge 103 次。复用过既有标准：任务完成/schema/引用合法/support_rate 均 100%，strict_full_rate 76.9%→84.6%；全量题 prompt tokens -78.9%、total -77.5%，主题 prompt -70.3%；但 accuracy correct_rate 69.2%→61.5%（-7.7pp，超预登记 5pp 容忍线），且人工复核发现 `家用电器-01` 新版两轮把“询问是否为一级能效”表述为“可回答/为一级能效”，自动 Judge 未检出；Reduce 20 key 边界尾部 16–20 引用 5/5→0/5（证据广度退化）。按“不得事后降低标准”判定不通过。完整证据：`docs/09-evaluation-report.md` §12、`backup/ai-evals-20261219/`；本阶段未修改代码/Prompt。 | **不通过（阻断交付）** |
| 2026-12-19 | DELIVERY-37-1：本轮交付检查结论与返回阶段 | 目标达成情况：DEV-37 功能 IA 重构成效与 QA 通过（A-37-01~35；1500 passed），但候选工作树同时包含未提交的 PERF-OPT AI 变更，整个候选版未通过 AI Evals 必备门禁。**结论：暂不具备版本交付条件，不进入提交/推送/部署；建议返回阶段 7 增量开发 + 阶段 8/9 测试与 AI Evals 复验**。下一轮候选（待产品负责人确认）：AI 质量回归修复与复验轮（准确性、selection_keys/Prompt 措辞对齐、Reduce 15 key 策略、小样本输出变长/延迟），完成后重跑配对 AI Evals 与全量回归，再回交付检查；未上线前实际用户价值标记待验证。 | 待产品负责人确认 |
| 2026-12-19 | DEV-38-1：质量修复四项方案确认 | 产品负责人确认：`selection_keys` 方案 A（保留前 30 预览，新 Prompt 明确完整有效 key 在评论数据块每行第一个元素）；Reduce 方案 A（移除 `_slim_map_output_for_reduce` 15 key 裁剪）；拼装后 Prompt 指纹方案 A（评估产物 + 运行时 `prompt_info` + `runs` 两列 / Alembic 0013）；预算 A（约 350–400 万 tokens，后续因 v9→v14 迭代追加约 60 万已获批准）。规格：`specs/dev-38-ai-quality-repair-round.md`。 | 已确认并执行 |
| 2026-12-19 | DEV-38-2：Judge 准确性校准 v1→v3 | 19 条规则金标（研发协作者标注，待产品负责人抽检）：v1 16/19=84.2% 未过；v2 17/19=89.5% 未过；v3 增加“证据参考为空不因未提及判 overclaim”与“黄金限制性结论遗漏必须判 partial”硬规则后 18/19=94.7%、过度推断 6/6=100% 通过（cal_16 为唯一残余分歧）。v1/v2 文件只读保留，均登记 experimental。 | 校准通过（v3） |
| 2026-12-19 | DEV-38-3：qa_map/qa_reduce 多轮候选迭代与 G2 阻断 | 发现支持率 Judge（EVAL-007）把“评论未提及/不能认定…”限制句判为推断 partial，与准确性 Judge v3 的“遗漏限制判 partial”形成拉扯。v9（strict 61.1%）、v11（16.7%）、v12（38.9%）、v13（72.2%）均因 G2 strict 失败；v10 support 通过但 accuracy 16.7%<旧 27.8%-5pp 失败；**v14** 仅尺码类保留固定限制句、其余诉求类只答询问禁半断言，配对 support 100%/strict 83.3% 与旧持平、accuracy 33.3% vs 旧 27.8%、overclaim 0，进入全量复验。 | 迭代完成，v14 为最终候选 |
| 2026-12-19 | DEV-38-4：全量 20 题与主题/Reduce 复验、总体门禁失败 | v14 全量 20 题：任务的 schema/引用合法 100%、support 100%，但 strict_full_rate 16/20=80% < 预登记 ≥85% 且较旧 90% 下降 10pp（4 例 support partial）；accuracy 5% vs 旧 10%（-5pp 边界）、overclaim 0；主题 800×3 支持/幻觉/非法引用全部通过；Reduce 20/20 key 无裁剪、尾部引用 5/5；全量 prompt tokens 2,290,521（旧 10,857,806，-78.9%），小样本 completion -4.4%、耗时 +1.1%。金标/人工抽检/全量结果见 `docs/09-evaluation-report.md` §13 与 `backup/dev-38-20261219/results/summary.json`。**结论：G2 阻断，总门禁不通过；保持 active qa_map/qa_reduce v8、theme_map/theme_merge v5，新 Prompt 与 judge_accuracy v3 保持 experimental，候选不发布，不提交/推送/部署**。 | **不通过（G2 阻断），不发布** |
| 2026-12-19 | DEV-38-5：测试与用量 | 新增 TDD 测试 6 处（Prompt 契约、指纹/Reduce 20/50 key、配对评估机制、Judge 脚本、DB 0013、可观测落库），先红后绿；最终全量 **1535 passed, 2 warnings in 492.58s**（`backup/dev-38-20261219/pytest_full_final.txt`）。本轮真实模型用量 **4,348,523 tokens**（原预算 A 超出后经产品负责人批准追加约 60 万完成）；费用以平台 Token Plan 账单为准。 | 测试通过；预算在追加批准内 |
| 2026-12-19 | DEV-39-1：产品负责人选择方案 A 与预算审批 | 方向：先对齐支持率/准确性 Judge 对限制性结论的口径并重做金标校准，再收紧全量 4 例 partial，目标全量 strict ≥17/20 且准确性不回归（`specs/dev-39-judge-alignment-and-v15.md`）。预算审批：原约 300 万 → 中途追加约 150 万（总约 450 万）→ 发现 v15–v17 重复注入缺陷并报告后追加约 320 万（总约 900 万）；实际用量 6,107,049 tokens，剩余约 289.3 万未消耗。 | 已批准并记录 |
| 2026-12-19 | DEV-39-2：Judge 口径对齐与金标准入 | `judge_support v1` 外置支持率 Judge（限制性陈述不判 partial、语义等价算支持、正向新增/询问→断言降档），金标 20 条校准 18/20=90%、overclaim 8/8=100% 通过；`judge_accuracy v4` 区分 A/B 类（B 类遗漏边界提醒不自动降档），校准 19/20=95% 但 overclaim 6/7 失败 → `v5` 补未支持具体属性规则后 19/20=95%、overclaim 7/7=100% 通过（残余 cal_10 旧输出旁支细节分歧）。`eval_judge_accuracy.py` 在 judge 模式填入引用评论原文 evidence_refs，修正空证据导致的 overclaim 误报。 | Judge 校准通过（v5/v1） |
| 2026-12-19 | DEV-39-3：候选 v15–v18 迭代与数据重复注入缺陷 | v15 精确性规则（全称概括/跨评论拼接/原词优先/A 类限制 B 类不追加）小样本 accuracy 17/18；v16 定向 4 例 partial 全过；v17 B 类核心意图聚焦后小样本 18/18 full、18/18 correct，但发现 v15–v17 模板头部注释误写 `{comments_block}`/`{qa_summaries}` 导致拼装时数据区块注入两次：v17 全量 20 题 4,491,001 tokens（prompt 4,339,560 vs 旧 v14 2,290,521），按预登记成本门禁无效。**v18 修复头部占位符并新增防复发契约测试**，小样本 support 18/18 full、accuracy 16/18=88.9%、0 wrong/0 overclaim、引用非法 0、边界 3/3。 | 缺陷已修复并留证；v18 为干净候选 |
| 2026-12-19 | DEV-39-4：门禁判定与停止决策 | 同口径旧基线（新 Judge + evidence_refs）小样本 18/18 full/18/18 correct；v18 小样本 accuracy 88.9% < 旧 100%（-11.1pp），**G3 配对准确性不回归失败（阻断）**；G1 通过；G2 小样本 100% 通过但干净全量未跑；G4 小样本通过；G5 未完成。因 G3 已失败，继续补跑全量也不能放行，故停止真实调用、不消耗剩余约 289.3 万预算。**保持 active qa_map/qa_reduce v8、theme_map/theme_merge v5；v15–v18、judge_support v1、judge_accuracy v4–v5 保持 experimental；不发布、不提交、不推送、不部署**。 | **失败（G3 阻断），不发布** |
| 2026-12-19 | DEV-39-5：残余问题、全量回归与下一轮 | 最终全量 pytest **1579 passed, 2 warnings in 284.39s**（`backup/dev-39-20261219/pytest_full_final.txt`）。残余：美妆护肤-02 同义回答 r1 correct/r2-r3 partial（是否必须写“延展表现”口径未明）；cal_10 与 sup_08/sup_11 校准残余；4 例 partial 修复未在干净全量验证；金标仍为研发协作者标注待独立抽检。下一轮先明确 B 类“黄金并列要点”判定口径、同步修订 gold/Judge 并重做校准，再做 v19 小样本+干净全量；真实运行前必须离线检查拼装后 prompt 长度与数据区块次数。 | 已由 DEV-39-6 执行 |
| 2026-12-19 | DEV-39-6：方案 A 续（judge_accuracy v6 + 金标 v3） | 产品负责人确认“继续按方案 A 调整”。新增 `judge_accuracy v6`（从 v5 只增不减）：B 类并列要点口径——覆盖主要意图对象与核心动作即 correct，未展开次要延伸维度不降档；只答次要附加诉求漏核心仍判 partial；头部模板变量去花括号防 Judge 输入重复。金标 `judge_accuracy_gold.v3`（22 条，新增 cal_21 correct、cal_22 partial）；`eval_judge_accuracy.py` 默认 v6；TDD 先红后绿（47 passed）。真实校准 **21/22=95.45%、overclaim 7/7=100% 通过**。 | 校准通过 |
| 2026-12-19 | DEV-39-7：v18 干净全量复验与 G0–G5 放行 | v18 小样本按 v6 重评 accuracy 18/18=100%、overclaim 0（support v1 18/18 full、boundary 3/3）；v18 干净全量 20 题：support 20/20 full（strict 100%）、accuracy 20/20 correct、0 wrong/0 overclaim、成功 20/20、非法引用 0、flags 0；4 例历史 partial（女装-02/03、家电-03、食品-02）全部 full+correct。全量 pytest **1582 passed, 2 warnings in 359.40s**。G1–G5 全部通过（G5 全量 prompt ratio 22.12%≤30%、小样本 completion 1.027≤1.2、耗时 1.206≤1.25）。**按预登记规则切 active：`qa_map v18`、`qa_reduce v18` 为 active，`qa_map/qa_reduce v8` 转 deprecated；theme_map/theme_merge v5 保持 active；judge_support v1/judge_accuracy v6 评估专用 experimental；未提交/推送/部署**。 | **通过并切 active；未发布** |
| 2026-12-19 | DEV-39-8：最终用量与披露 | 实际用量 **8,925,886 tokens**（批准约 900 万内，剩余 74,114 tokens）；因余额不足未再花约 107k 重评旧版 v6，采用“v6 仅放宽 B 类次要延伸维度、不改变旧正确与旧错误”的保守下界比较并记录；费用以平台 Token Plan 账单为准；无上线数据，用户价值待验证；人工金标独立抽检待产品负责人。 | 记录完成 |
| 2026-12-20 | DEV-41-1：场次数据页拆分与证据原文轮（Q1–Q8 确认） | 产品负责人确认 P0+P1 全做：①场次与数据拆为 `/` 场次管理 + `/data` 数据与评论，二级页签；②每行均可重命名、保存后保持当前选中场次，分析页移除重命名；③三处页面统一平台/创建时间/主来源筛选，对比页房间仅保留同房间 ≥2 场已完成主题分析者；④分析页「范围」显示真实评论/快照起止时间、「参与」显示真实条数、来源显示主来源；⑤问答/主题/对比证据显示“编号 + 作者（脱敏）+ 时间 + 评论原文”，非法引用不展示原文、快照缺失显示「原文暂不可用」；⑥来源标签改灰色文本、采集面板去重列为最近评论（采集时每 2s 局部刷新）；⑦旧上传链接 302 `/data`，`/api/v1/**` 零改动、零提示词/模型/费用、零 schema 变更；⑧新建场次概念说明、真实采集地址填写、测试数据清理与列表 N+1 留待下一轮（P2/P3）。规格：`specs/dev-41-session-data-ux-and-evidence-round.md`。 | 已确认并执行 |
| 2026-12-20 | DEV-41-2：实现与验证结果 | 完成 R-41-01～08：新增 `api/session_view_helpers.py` 与只读仓储方法（`source_type_counts`/`sessions_with_succeeded_theme`/`resolve_many`/快照 `min_max_time`）；`/` 改场次管理、`/data` 数据与评论、二级页签、旧上传链接 302；三处统一筛选与对比房间资格过滤；分析页真实范围/参与/来源并移除重命名；问答/主题/对比证据原文（非法不展示、缺快照降级、全自动转义）；来源标签降级与最近评论片段轮询；采集面板去重。新增 57 条测试并通过红灯→绿灯；全量 1643 passed / 2 warnings（503.75s）；Fake 隔离真机走查 8/8 PASS。性能：`/` 36.4ms(+14.1%,63→31 SQL)、`/analysis` 33.7ms(+38.1%,30→33 SQL)、`/compare` 11.6ms(+27.5%,2→3 SQL)、`/data` 9.7ms，其中 `/analysis` 相对基线 ≤30% 目标未达标（15,302 条评论主来源分组约 14ms），已如实记录并列为下一轮优化项。零模型调用、零提示词/API/schema 变更。 | 已完成（性能目标② `/analysis` 未达标已标注） |
| 2026-12-20 | DEV-42-1：P2 轮（场次说明/采集地址/测试清理）Q1–Q10 与 D-42-1～3 确认 | 产品负责人 Q1–Q10 均按建议确认：①就地说明卡 + `created=1` 回执 + 零数据引导，不弹窗不自动生成数据；②`room_id` 复用为“对比分组 + 采集默认地址”，规范化保存到 `sessions.room_id`（零 schema）；③采集地址优先级「本次输入 > 场次已保存 > 全局默认」，仅显式输入回写场次；④池 `auto` 语义不改，页面诚实显示真实 Playwright / 演示 Fake 与警示；⑤仅接受 https 官方直播域名（`live.bilibili.com`/`live.douyin.com`/`live.kuaishou.com`）加纯数字房间号，拒绝 http/内网/其他域名/非常规端口/userinfo；⑥`custom` 平台页面不显示开始并引导上传，API 返回 `COLLECTOR_PLATFORM_UNSUPPORTED`；⑦`POST /start` 可选 `room_url`（表单优先查询），响应仍三字段；⑧清理脚本默认 dry-run + 显式 manifest + 强制备份 + 复用 `DataManagementService`，先只读候选清单后确认；⑨单场失败继续其余并退出非 0；⑩采集卡只显示当前场次平台。实现细节：D-42-1 PATCH 仅对“地址形态” `room_id` 校验规范化（普通标签原样；空白拒绝）；D-42-2 `custom` 可保存房间标识不做官方域名校验；D-42-3 停止采集保留 HTMX。规格：`specs/dev-42-p2-session-clarity-collection-room-and-cleanup-round.md`；技术方案：`specs/dev-42-p2-technical-design.md`。 | 已确认并实施（清理执行 T7 待白名单确认） |
| 2026-12-20 | DEV-42-2：P2 轮 T0–T6 实现、测试、走查与性能复测结果 | 完成 T0–T6：新增 `domain/collection_target.py`、采集服务/路由/PATCH/页面上下文与模板改造、`scripts/cleanup_test_sessions.py`；新增 4 个测试文件共 141 例（T1–T4 先红后绿；T5 曾先写脚本后补测试并如实记录偏差）。验证：最终全量 `pytest -q` → **1784 passed, 2 warnings in 745.48s**；Fake 隔离走查 W-01～W-10 **10/10 PASS**（端口 8770、独立 project_root、未触碰正式库）；正式库仍 `29 场/15302 评论/233 批次/257 运行/240 快照/0 审计`，SHA-256 `d7978a0b…` 未变；真实库仅只读生成 `backup/cleanup-test-data/candidates.md` 与空白 manifest 模板。性能：SQL 次数无退化（`/`31、`/analysis`33、`/compare`3、`/data`6；片段 0→1 为新增主键读取场次），耗时受机器上其他项目 pytest/uvicorn 抢占 CPU 影响，after2 `/` +4.8ms 达标、最终 final `/` +19.8ms 且未改动页面同向波动，标记为需空闲环境复测。额外修复：`SqlSessionRepository.update` 白名单补 `room_id`（初版连带补入 `platform`，已由 DEV-42-4 QA 纠正为仅 `room_id`），修复 PATCH `room_id` 不落库；A-42-17 空白输入按 `COLLECTOR_ROOM_URL_INVALID` 拒绝；Fake 模式保留旧普通房间标签演示兼容。未执行 T7 清理、未提交推送部署。 | 已完成（T7 与性能最终复测见 DEV-42-3） |
| 2026-12-20 | DEV-42-3：T7 白名单清理执行与清理后性能最终复测 | 产品负责人对话确认“推荐：清理 24 个明显测试场”，写入 `backup/cleanup-test-data/manifest.json`；dry-run 退出 0 且 DB 不变；`--execute` 退出 0：强制备份 `backup/cleanup-test-data/20261220-041635/liveinsight.db`（SHA-256 `17c35ee90cb34febd0207f379e73abfa8472fb60bee140b1e0f34c4016466c12`，integrity ok），24/24 场 completed、24 条审计 completed，非白名单 5 场不变、新增孤儿 0、历史孤儿 2/4 前后不变。数据：29→5 场、评论 15302→14997、批次 233→211、运行 257→247、快照 240→234、审计 0→24；保留 5 场（CSV????、SAMPLE-09、LiveInsight Mock Data、真实评论演示场×2）；清理后主库 SHA-256 `11e381b5114dbd60c22d477dcfda04231beb76b283ba632991da8d40597eabb2`。清理后性能最终复测（5 场）：`/` 19.3ms/7 SQL、`/analysis` 28.3ms/33、`/compare` 9.5ms/3、`/data` 9.0ms/6、片段 4.5ms/1；关闭态 `/` 19.3ms/7、`/data` 8.9ms/6；`/` SQL 31→7 因场次数减少（P3 N+1 未改），其余 SQL 无增加，全部耗时低于原始基线。未重跑全量测试（源码未变）。 | 已完成 |
| 2026-12-20 | DEV-42-4：独立 QA 回归与安全检查（发现并修复 PATCH `platform` 越范围落库） | 独立 QA 对照 A-42-01～36 复核并通过定向（397 passed）+ 全量（1784 passed）；检查中发现本轮为修 PATCH `room_id` 不落库而误将 `platform` 加入仓储更新白名单，导致 `PATCH {"platform": ...}` 可真实切换平台，违反非目标“本轮不新增平台切换（避免历史批次与采集器错配）”。已移除 `platform`（仅保留 `room_id`），新增回归用例 `test_patch_platform_not_persisted_in_this_round`；修复后定向 81 passed、全量 **1785 passed, 2 warnings in 440.97s**。其余低风险项（清理脚本路径未限制在项目根、合规关闭态展示全局采集地址、空串 `room_id` 写为空串、T5 缺少真实红灯记录、历史孤儿 2/4）列为后续迭代/不阻断。安全：SSRF 白名单、写令牌、模板转义、无 `|safe`、报告脱敏均通过；主库 SHA-256 `11e381b5…` 前后不变。 | 阻断项已修复并通过终验；低风险项后续处理 |
| 2026-12-20 | DEV-42-5：交付检查与复盘 | 对照 Spec/QA/AI Evals 完成交付检查：A-42-01～36 逐项通过，最终全量 **1785 passed / 2 warnings / 0 失败**（修复 Q-42-01 后）；T7 清理 24 场成功并留备份/审计/报告，开发库 5 场、主库 SHA-256 `11e381b5…`；AI Evals 同源核验通过（无 AI 变更、零真实调用，未宣称提升）；同步 PRD 附录/架构 §25/测试计划 §12/部署 §14/复盘需求池/README/指引手册/进度。**具备交付条件，未提交/未推送/未部署**；发布需授权；无上线数据，实际用户价值待验证。低风险与 P3 性能/评估基建入需求池下一轮（#19～#23）。 | 交付检查通过（未发布） |
| 2026-12-20 | DEV-43-1：性能加固方案与 0014 索引门禁获批（D-43-1/2/8） | `/` 批次计数采用一次 `GROUP BY session_id` 并取 `min(总数,200)`（与旧 `list_by_session(limit=200)` 一致）；筛选采用纯函数 `candidate_sessions` 前置 + 按需来源统计；`/analysis` 先做零 schema 收敛，固定数据集 A 实测中位 33.7ms 仍超 ≤31.7ms 目标，按预授权执行 0014 仅新增覆盖索引 `ix_comments_session_source (session_id, source_type)`，复测 21.2ms、SQL 33 条；性能协议 1 预热+5 次中位、同时记录 SQL 条数，双数据集 A/B。 | 已完成 |
| 2026-12-20 | DEV-43-2：合规关闭态采集卡与 PATCH `room_id=""` 语义修订（D-43-3/4） | 合规关闭态不再读取/展示全局采集地址与“全局配置”来源，仅展示当前场次已保存地址/未设置/非法；`PATCH {"room_id": ""}` 由应用服务显式写 `NULL` 并响应 `null`（`null`/缺省保持不修改、空白串与非法地址仍 400、`platform` 仍不落库）；新增测试先红后绿，语义对照旧实现一致。 | 已完成 |
| 2026-12-20 | DEV-43-3：清理脚本路径边界与评估基建修复（R-43-04/07） | `cleanup_test_sessions.py` 所有用户路径参数强制位于项目根（`resolve(strict=False)`+`normcase`，覆盖符号链接/目录联结），越界退出 1 且零副作用；`eval_golden.py` 重写为隔离内存库 + 真实 `PromptLoader` + 临时 `data_dir` + 终态轮询（`--wait-timeout` 10s）+ 逐项 expectations + 退出码 0/1，夹具证据键校正进 1–69 各自块、`chunk3_fail` 改为缺 chunk 3；实跑 4/4 通过；只读对账 DEV-39 预算：逐文件重算 **8,925,886** 与 `summary.actual_usage_total_tokens` 一致，note/§14.5 的 9,031,915 高出 106,029（恰为两个 v6 结果文件之和，疑似重复计入），统一采用 8,925,886，不改历史产物。 | 已完成 |
| 2026-12-20 | DEV-43-4：孤儿数据治理工具与真实库执行（D-43-7） | 新增 `scripts/cleanup_orphan_rows.py`（白名单仅 `run_chunks` 缺 run 与 `snapshot_comments` 缺 snapshot）：默认只读审计（SHA 前后一致、完整性、全量外键、白名单明细、表计数，不泄露完整原文）；`--execute` 强制在线备份+校验+全量 dump（仅本地 backup）+ 单事务重读核对/按主键精确删除/同事务外键与完整性及表计数复核，失败回滚，退出码 0/1/2/3。真实开发库 dry-run 确认 2+4 行、无白名单外违规且 SHA 不变后执行：删除 6 行、外键违规 6→0、完整性 ok，备份/报告 `backup/cleanup-orphans/20261220-210524/`（含 `orphans_dump.json`）；应用 0014 迁移（前副本 `backup/dev-43-audit/liveinsight.pre-0014.db`）。 | 已完成 |
| 2026-12-20 | DEV-43-5：全量回归、性能复测与交付检查 | 真实执行见 `docs/progress.md` DEV-43 节与 `docs/08-test-plan.md` §13：新增/扩展测试（批量计数、候选筛选、`/analysis` 语义与查询计数、0014 迁移、采集卡与 PATCH、清理脚本边界、评估脚本、孤儿脚本）；全量 pytest 结果见 `backup/dev-43-tdd/full_final_tests.txt`；性能最终复测见 `backup/dev-43-perf/final.txt`；孤儿清理后开发库完整性 ok、外键 0、无未提交推送部署。 | 初步交付检查通过（历史记录，后由 DEV-43-7 更新） |
| 2026-12-21 | DEV-43-6：独立 QA 复审与 QA-43-01/03 修复 | 独立 QA 严格验收未通过（无 P0/P1 运行时/安全缺陷），识别 QA-43-01（eval_golden 缺结论 evidence 状态统计/断言）、QA-43-02（`chunk3_fail` 前两块成功未落库，A-43-16 不满足）、QA-43-03（DEV-39 汇总 note 硬编码）、QA-43-04/05（拼装指纹独立重算、正式单测边界缺口）。已修 QA-43-01：`conclusion_evidence_counts` 字段 + ok/失败场景断言，实测 `{"valid":6}`；已修 QA-43-03：`format_budget_note` 替代硬编码并新增 `tests/unit/test_dev39_budget_note.py`（历史 results 字节不变）。复测定向 15 passed、全量 **1835 passed / 2 warnings / 0 failed / 0 skipped**；QA-43-02 待决策、QA-43-04/05 待补。 | QA-43-01/03 已修复；QA-43-02 阻断待决策 |
| 2026-12-21 | DEV-43-7：交付检查、真实配对 AI Evals 与复盘 | 真实配对 Evals（旧 V1.0 `647a8e2` AI 栈 vs 候选，184 次调用/680,367 tokens）：新鲜 QA 6 案例×3 重复两版 100% 完成/支持/准确、overclaim 0、非法引用 0；历史 full20 旧版 accuracy 95%/overclaim 1 → 候选 100%/0；主题 tokens -66.2%/耗时 -24.5%；语义质量通过、无质量回归；但 QA 短快照中位延迟比 1.314 超 1.25 容差待复测，旧 full20 原始产物缺失/旧评审为单调下界/主题语义与人工金标待补。**因 QA-43-02 使 A-43-16 严格未满足，最终判定暂不具备正式交付/可发布条件，不标记可发布，不提交/推送/部署；建议返回阶段 7（增量开发）修 QA-43-02/04/05 或产品负责人书面豁免并同步规格，再经阶段 8/9 复测重新交付检查。** 同步需求池 #24～#27、推荐下一轮 DEV-44 交付收口与验收闭环轮；相关文档与 `backup/ai-evals-20261221/` 证据已更新。 | 交付检查未通过（暂缓发布，未发布） |
| 2026-12-21 | DEV-44-1：#24 QA-43-02 块状态修复 + #25 测试补强 | TDD 红灯 `backup/dev44_red_chunk_status.txt` 后实现：`AnalysisResult.chunk_outcomes` 记录块级实际 `{status, attempts, error_kind}`，Theme/QA 服务失败路径按实际 upsert（成功块保持 succeeded、失败块真实错误类型，run 仍 `MAP_CHUNK_FAILED`）；`eval_golden.py` 捕获实际提示词哈希独立重算 map/merge 指纹（QA-43-04）；新增 `test_dev44_delivery_closure.py` 覆盖 60 场次截断 50/旧 `session_id` 补偿、`/analysis` 当前场次筛选补偿、空库文案、QA `chunk3_fail`；`test_web_p2_collection_room.py` 补清空后 start 400；孤儿并发插入回滚退出 2。定向 **117 passed**；`eval_golden.py` 4/4（chunk3_fail 1/2/4/5 succeeded、3 failed，独立指纹断言通过）。无 schema/Prompt/模型变更。 | 已完成（代码/测试收口） |
| 2026-12-21 | DEV-44-2：#26 延迟成本复测 + #27 AI Evals 证据补齐 | #26：同条件真实配对 QA 6 案例×5 重复=30 次/版（旧 V1.0 `647a8e2` AI 栈 vs 候选），旧/新全成功、非法引用 0；中位耗时 18.70s vs 23.44s（比值 **1.253**，严格 1.25 仍差 0.003）；均值 26.95s vs 23.49s（0.871）、P95 50.11s vs 32.73s 新优（旧版含 1 例 207s）；生成 tokens +5.7%、completion +26.3%。#27：主题语义覆盖 fresh Judge 复用现有 `eval_004_theme_coverage.py` 提示词（不新增 Prompt），旧 8/20=40% → 新 12/20=60%（+20pp）；旧 full20 原始生成文件缺失，仅归档 3 份评审产物（manifest），无法直接 v6 重评；生成 12 条盲审人工金标包且状态 pending，须外部填写。**QA 阻断项已解除；延迟口径与人工抽检待产品负责人确认，不标记可发布、不提交/推送/部署。** 新增 `specs/dev-44-delivery-closure-round.md`，证据 `backup/ai-evals-20261221/`。 | 执行完成，部分外部项待确认（未发布） |
| 2026-12-24 | DEV-45-1：实点测试 6 项 UI 修复 | 场次管理筛选四控件统一 160×36px 且按钮同高、场次行统一两行格式、新建场次置顶、好记别名改别名、移除列表上下按钮保留原生滚动条；数据页按「场次名称→评论概览→上传→真实采集→采集中概览→实时雷达→批次历史→最近评论」排序，最近评论定高 360px 滚动；采集中概览去重并仅展示当前场次直播间（`/collections/overview-panel?session_id=<sid>`，无跨场次数据、未知场次 200 空态）；删除 `_global_collectors.html`。无 schema/Prompt/模型/API 业务语义变更。新增 `tests/integration/test_dev45_manual_ui_fixes.py` 8 项先红后绿（`backup/dev-45-ui-20261224/red.txt`→`green.txt`）；同步更新旧断言；相关回归 152 passed，全量 **1849 passed / 2 warnings / 321.69s / 0 failed / 0 skipped**。规格 `specs/dev-45-manual-test-ui-polish.md`；未提交/推送/部署。 | 已完成（全量通过，未提交/未发布） |
| 2026-12-28 | DEV-46-1：实点测试 9 项问题修复（R-46-01～09） | 分析/对比筛选四控件统一 `.filter-control` 160×36 + 按钮 36px；只读分享页 QA 展示 `runs.question` 问题原文；对比报告 HTML/MD 输出来源快照评论原文（HTML 转义）并写「报告版本：v2」，旧缓存无标记自动重生成；`TaskService` 可选注入 `snapshot_repo`，默认 `get_task` 保持 IT-41-EVD-06 契约（task JSON 不含评论正文），仅 `get_task_for_im`/`include_citation_evidence=True` 在飞书/IM 回复层附带原文并最多展示 3 条证据评论（旧 Fake 替身经 `_get_task` 回退）；`KeywordsAppService` 支持别名解析（修复 `/keywords real-女装` 误报不存在，对比不删场次）；真实采集地址允许空保存清空；抖音解析器支持真实 `PushFrame(gzip)→Response→Message→ChatMessage` 协议并兼容旧样本；真实采集面板增加平台下拉，`SqlSessionRepository.update` 白名单补 `platform` 实现平台持久化切换。新增 `tests/integration/test_dev46_real_test_fixes.py` 13 项先红（`backup/dev-46/red.txt` 13 failed）后绿（`green_attempt1.txt` 13 passed）；更新被新需求取代的 DEV-42 旧断言为平台持久化；定向 `green_attempt2.txt` 104 passed（含 IT-41-EVD-06 安全契约与采集器）；最终单跑 `green_final.txt` 13 passed；最终全量 **1862 passed, 2 warnings in 485.59s (0:08:05)，0 failed / 0 skipped**（`backup/dev-46/full_pytest_final.txt`）。无 schema/Prompt/模型/外网变更；未提交/推送/部署；抖音真实直播间抓取与飞书客户端往返待本人复测。 | 已完成（未提交/未发布） |
| 2026-12-28 | DEV-46-2：实点复测追加（平台恢复只读、重启教训） | 产品负责人实点截图：真实采集“当前场次平台”下拉为空且平台不能改；只读查库/进程确认应用仍是 12:58 启动的 `quick_demo_real.py` 子进程（`PID=32596`），16:47 修改的 Python 后端未加载，而 Jinja 模板自动重载成新 HTML + 旧上下文 → 空下拉；同一旧进程仍在用旧抖音解析器，导致 17:45/17:49 采集仍 0 评论。按用户要求恢复原样：移除平台下拉/切换 JS/`collector_platform_options`，模板只读展示 `当前场次平台：<中文名>`；`SqlSessionRepository.update` 移除 `platform`（恢复最小授权白名单）；恢复旧测试 `test_patch_platform_not_persisted_in_this_round`，IT-46-09 改为只读断言；新增指引手册“改代码后必须重启服务，浏览器刷新不够”排查条目。追加定向 `backup/dev-46/green_followup.txt` **135 passed in 70.99s**；全量回退前 1862 passed，回退后未重跑全量；未提交/推送/部署。 | 已完成（未提交/未发布） |
| 2026-12-28 | DEV-48：录屏评论提取可视化向导 + RapidOCR 本地识别 + 预览确认入库 | 产品负责人确认：RapidOCR 本地、先预览确认再入库、限制 10 分钟/500MB。新增 `specs/dev-48-video-import-visual-rapidocr.md`；`/data` 增加录屏提取入口卡片；`GET /s/{sid}/video-import` 改为普通浏览器可访问（与 `/data` 同口径，未知场次 404，内嵌令牌），`POST /preview` 与 `/confirm` 仍 `require_boot_token`；新增 `RapidOCRAdapter`（懒加载 `rapidocr_onnxruntime.RapidOCR`，输出 TextBlock，缺依赖 503 `OCR_UNAVAILABLE`）与 `pyproject` `video` 可选依赖；`routes_video_import.py` 重写：500MB/600s/5 种格式校验、分块写临时文件、开始时间支持 epoch 或本地日期时间、多文本块+SimHash 去重、预览不写库不建批次、预览 JSON TTL 1h、确认仅导入选中项并建 `video_extract` done 批次、确认后删预览防重复；`VideoImportService` 新增 `preview_video`/`confirm_preview`；模板重写为可视化 4 步向导（文件/首帧 canvas 拖框/预设选区/日期时间/高级设置/预览勾选/确认导入/成功链接），新增视频解码失败提示；保留旧 `import_video` 兼容。测试：新增 14 项先红（13 failed/1 passed）后绿，含旧测试共 28 passed；定向 208 passed in 98.61s；真实 RapidOCR 合成中文录屏识别 4 候选（置信度 0.9977~0.9995，含界面词“直播互动”）并确认导入；Edge Playwright 全流程验证 4 条预览取消勾选 1 条后导入 3 条成功、DB `video_extract/done/accepted=3`；全量回归 **1892 passed, 3 warnings in 513.14s (0:08:33)，0 failed / 0 skipped**（`backup/dev-48/full_pytest.txt`）；未提交/推送/部署。 | 已完成（未提交/未发布） |
| 2026-12-28 | DEV-47：真实采集三项清晰度/同用户识别/批次状态修复 | 产品负责人确认三项全修：① 最近评论默认只展示最新 15 条，新增摘要 `最新 N 条 / 场次共 M 条` 与加载更多（schema-free 查询参数 `recent_limit`/`limit`，默认 15 最大 1000，next=min(total,max(limit+15,limit*2),1000)，采集中轮询保持当前 limit）；② `mask_author_name(name, author_id)` 对非空 author_id 生成 `用户`+sha256("author_id:"+id) 前 8 位大写十六进制稳定号（同人改昵称不变、不同人同昵称不撞），无 author_id 保持旧 4 位；仓储入库传 author_id；新增 Alembic 0015 数据迁移回填历史有 author_id 评论并支持降级回旧规则；③ `SqlImportBatchRepository.fail_stale_processing()` 启动清理无主 processing 为 failed（原因“采集中断（服务重启，原采集进程已结束）”）；`CollectionAppService._on_gap` 对 BLOCKED 自动 finish 批次 failed；Playwright 导航失败改 BLOCKED；停止按钮改 JS `stopCollection` 成功后 `window.location.reload()` 刷新批次历史。新增 `specs/dev-47-real-collection-clarity.md` 与 `tests/integration/test_dev47_real_collection_clarity.py` 11 项先红（10 failed/1 passed）后全绿；定向 230 passed；全量 **1878 passed, 3 warnings in 671.26s (0:11:11)，0 failed / 0 skipped**（`backup/dev-47/full_pytest.txt`）；重启实测迁移 0015 生效（712 author_id→712 masks、0 碰撞、814 条全 8 位）、5 个历史 processing 批次标记失败且 0 个残留、`/data?recent_limit=30` 200 且摘要“最新 30 条 / 场次共 814 条”+加载更多存在；旧库备份 `backup/dev-47/liveinsight.db.before-0015`；未提交/推送/部署。 | 已完成（未提交/未发布） |
| 2026-12-28 | DEV-46-3：重启后真实采集仍 0 评论与 `/data` 500 修复 | 实点排除旧进程后，只读排查确认四重根因：① `/data` 500 为 `routes_pages.py` 把 `raw["hotwords_json"]` 字符串传给 `parse_hotwords(row: dict)` 触发 `'str' object has no attribute 'get'`；② 采集池未解析浏览器渠道，默认 `chromium` 指向缺失的 `chrome-headless-shell`，启动异常又被 `_thread_main` 吞掉、状态被 finally 覆盖为 STOPPED，导致批次停在 processing 且 0 评论；③ 即使换 Edge，抖音在 HeadlessChrome 无头模式下不建立弹幕 WebSocket、`/webcast/im/fetch/` 返回空体，实测有头 Edge 才出现 `wss://webcast.../webcast/im/push/v2/` 且现有 `DouyinWSParser` 15 秒解析出 58 条真实弹幕；④ 启动/连接过程无日志不可诊断。修复：`parse_hotwords` 兼容 str/dict；`_resolve_browser_channel`（显式优先→系统 Edge→Chrome→chromium）+ `_effective_headless`（抖音强制有头）+ 启动参数/页面/WS 日志 + 启动失败 ERROR 日志/BLOCKED gap/状态保留 ERROR；`.env` `LIVEINSIGHT_COLLECTOR_HEADLESS=false`。新增 5 项 IT-46-10～12 先红后绿；真实 `PlaywrightCollector` 路径 15 秒采到 35 条评论；首次全量 1866 passed / 1 failed（新增用例在全量主线程已有运行中事件循环时直接 `asyncio.run`，改为独立线程后）最终全量 **1867 passed, 3 warnings in 637.38s (0:10:37)，0 failed / 0 skipped**（`backup/dev-46/full_pytest_final3.txt`）；未提交/推送/部署。 | 已完成（未提交/未发布） |
| 2026-12-29 | DEV-49：录屏评论提取版面整理（用户名/正文分字段、等级徽章/界面/系统提示过滤、多行评论合并、颜色辅助用户名切分） | 产品负责人确认四项：① 用户名与评论正文分开存储；② 系统提示默认过滤；③ 同时做颜色辅助用户名切分；④ 只做自动整理 + 复选框。新增 `specs/dev-49-recording-comment-layout.md` 与 `application/video_layout.py`（先过滤纯数字小框等级徽章与界面/系统提示，再同行合并、按行距/徽章/冒号/彩色前缀合并多行气泡，最后合并后跨帧去重；用户名优先冒号，否则用 HSV 像素列分析找到青/蓝色用户名前缀与白色正文边界并在分隔符处分拆，颜色不明确保守保留整行）。`VideoImportService.preview_video` 输出 `author_name/content` 与整理统计；`confirm_preview` 分列写入 `CommentEvent.author_name`/`content`（无用户名为 video_extract 占位）；路由返回 `badge_filtered_count/ui_filtered_count/filtered_count/merged_line_count/comment_count_before_dedup`；预览页展示用户名与正文、摘要展示整理统计，只做自动整理 + 复选框。新增 `tests/integration/test_dev49_video_comment_layout.py` 10 项先红（10 failed）后绿；定向 38 passed in 45.81s；真实 RapidOCR 合成录屏复测界面词自动过滤后候选 3 条并导入 3 条 done；真实截图颜色验证「阿琉琉 新款薄脆」三组选区均拆分为 author=阿琉琉/content=新款薄脆；全量回归 **1902 passed, 0 failed in 865.12s (0:14:25)**（`backup/dev-49/full_pytest.txt`）。服务已重启（新进程监听 8768，GET 录屏页含新摘要/用户名标记）；未提交/推送/部署；真实平台录屏待产品负责人复测。 | 已完成（未提交/未发布） |
| 2026-12-29 | DEV-50：录屏 OCR 可信度加固的两个产品口径（统一占位作者 / 过滤项可恢复） | 产品负责人用 DEV-49 新代码复测真实录屏（377 条预览）后仍有三类问题：等级/粉丝团数字漏网、`XXX来了/点赞了/分享了直播` 等系统消息漏过滤、用户名有无不一致。两个口径由产品负责人拍板：①**无用户名评论尽量补全，仍无法识别的在预览页统一显示灰色占位标签「未识别用户」**，默认勾选、可导入，入库作者仍为 `video_extract`（不伪造昵称）；②**疑似系统消息不静默删除**：自动判定后默认不勾选，移入预览页底部「已自动过滤 N 条」折叠区并展示中文原因，可手动勾选恢复导入；已知权衡是 `主播来了` 这类真实短句会被句式规则判为入场消息，但因可恢复而不丢数据。技术方案沿用 DEV-49 端口/纯函数路线：新增块级 HSV 像素角色（蓝色用户名块 `username_color`、高饱和药丸徽章 `pill_bg`）、孤儿用户名行与紧邻正文配对、集中式 `_classify_system_message` 原因码、预览 JSON 增加 `filtered/filter_reason/author_source/bbox/raw_lines/debug_frames`（诊断帧仅落盘、不进 HTTP 响应），无数据库 schema 变更、无提示词/模型调用/费用。新增 36 项 TDD 用例先红（36 failed）后绿，定向 38 项回归通过，全量 **1938 passed / 0 failed in 754.06s**（`backup/dev-50/full_pytest.txt`）；真实录屏回放与重启冒烟结果见 `docs/progress.md` DEV-50 节。 | 已完成（待产品负责人页面复测；未提交/未推送/未部署） |
| 2026-12-29 | DEV-50 追加（R-50-08～11）：像素门控剥离、跨帧共识、孤儿正文保护、color_ratio 假作者守卫 | 真实录屏多轮回放审计（`backup/dev-50/`，r5009/r5010/r5011/r5012）驱动四项加固，均为纯函数/规则、零 schema/Prompt/模型调用：①R-50-08 粘连徽章前缀（如 `3WoW：…`、`5休恋逝水来了`）只有通过左侧窄条带药丸像素证据才剥离，无 bbox/无像素证据保守不剥离，防止误删真实 ID 首字符；②R-50-09 空冒号残片进折叠区、前导冒号双路径清理、关注消息原因码（结尾锚定防误伤 `关注了主播在哪里看回放`），并新增 `flag_ocr_digit_variants` 跨帧共识：同作者正文 1~2 位数字粘中文开头、10 秒窗口内有去数字同文且置信度不更低的干净帧时，疑似条目移入折叠区 `ocr_digit_artifact`（只降级不删除；`1比1发货吗` 这类无干净重复版本的真实数量评论不触发）；③R-50-10 `orphan_text_content_signal` 让命中句读/疑问/语气尾/规格/交易词/长中文句的彩色孤儿块升级为无作者完整正文，新增 `_same_row_colon_led` 放宽 ≤max(6 行高,240px) 的冒号前导块配对；④R-50-11 审计 r5010 全部 33 条 color_ratio 发现 28 条假作者（`今天有新阻尼吗`→今/…、`Moonlight…`→Moonlig/ht…），新增 `color_ratio_split_guard` 六类拒绝原因（ascii_token_cut/author_is_content/full_text_is_content/single_char_author/short_question/tiny_hard_cut_fragment）与强用户名证据（空格/冒号互证、完整 ASCII 句柄、间隔号互证），被拒切分以 `color_ratio_rejected`+空作者+完整正文进主列表统一显示「未识别用户」；3 条极短残片经抽帧放大证实为商品卡大字/礼物浮层/表情碎片后补规则⑥。DEV-50 测试文件 53→123 项（全程先红后绿，未改弱旧断言），视频定向 159 passed；真实回放 r5011 主列表系统消息/纯数字残留均为 0、27 条假作者降级，最终数字以 r5012 与全量回归为准。 | 已完成（待页面复测与最终全量；未提交/未推送/未部署） |
