# 07 开发计划

> 项目：LiveInsight（直播运营智能分析助手）
> 文档版本：v0.1（待评审）
> 日期：2026-12-04
> 阶段：第七阶段——开发计划
> 状态：仅制定计划；确认第一个开发任务前，不开始业务开发
> 上游文档：[03 PRD](file:///e:/AI/AI-Portfolio/LiveInsight/docs/03-PRD.md)（v0.6）、[04 UX 设计](file:///e:/AI/AI-Portfolio/LiveInsight/docs/04-UX-design.md)（v0.5）、[05 技术架构](file:///e:/AI/AI-Portfolio/LiveInsight/docs/05-architecture.md)（v0.6）、[06 技术选型](file:///e:/AI/AI-Portfolio/LiveInsight/docs/06-tech-selection.md)（v0.1，已通过）、[决策记录](file:///e:/AI/AI-Portfolio/LiveInsight/docs/decision-log.md)
> 说明：本文拆解的是 P0/MVP 任务；P1/P2 只列后备方向，不进入当前开发队列。所有性能、成本、模型效果数字仍为 `TBD-基线`，不得用计划代替实测。

---

## 0. 结论先行

### 0.1 实施策略

按“先打通最小端到端业务链路，再补齐完整复盘体验，最后做质量门禁”的顺序推进：

```text
M0 数据底座
  启动骨架 → 数据库 → 场次 → CSV/模拟数据 → 评论浏览与范围 → 快照

M1 最小分析闭环
  提示词注册表 → 模型网关/假模型 → 分块规划与 Map-Reduce
  → 证据校验/覆盖声明 → 分析用例与运行状态 → P-05 分析页 → 报告

M2 完整复盘体验
  单轮问答 P-06 → 运行记录 → 数据删除 → 一键演示包

M3 质量与交付
  端到端回归 + 黄金集门禁 + 干净环境走查
```

**最小端到端链路**：启动应用 → 加载模拟数据 → 浏览/选择范围 → 分块分析 → 查看主题与证据 → 查看覆盖声明 → 导出 HTML/Markdown 报告。

### 0.2 建议的第一个开发任务

**DEV-01 工程骨架与运行底座**。

理由：

1. 它是所有任务的物理前置：目录、配置、启动、日志、健康检查不成立，其他任务无法稳定验证。
2. 它可以在不依赖模型、不依赖真实数据的情况下完成并验收。
3. 它会一次性固定“本地运行、不写 C 盘、回环访问、可复现启动”的工程边界，避免后续返工。

> 本文只制定计划；收到确认后，只启动 DEV-01，不并行开发其他任务。

---

## 1. 计划原则与范围

### 1.1 本次计划范围

| 范围 | 内容 |
| --- | --- |
| 包含 | P0/MVP 的 13 个功能需求、关键非功能要求、旧代码迁移矩阵中 REFACTOR/REPLACE/NEW 的落点 |
| 不包含 | P1 飞书、P1 真实采集、P1 多轮问答、P1 PDF/PPT、P2 实时/多平台/多租户 |
| 不包含 | 真实用户数据、真实平台采集、云端部署、商业化功能 |
| 不做 | 一次性开发所有任务；跨任务提前实现；未经确认修改旧项目 |

### 1.2 排序原则

1. **依赖优先**：没有数据库与领域模型，不做 UI；没有快照，不做分析；没有证据校验，不做报告。
2. **用户价值优先**：优先让用户走完“导入 → 分析 → 证据 → 报告”，而不是先做边缘设置页。
3. **确定性优先**：先做纯规则与契约测试，再接模型；先做假模型跑通管线，再接真实供应商。
4. **fail-closed 优先**：每个任务都包含失败路径；失败路径未验收，不视为完成。
5. **小步可回滚**：每个任务独立提交、独立测试、独立验收；不把多个任务混在一次改动中。

### 1.3 全局完成定义（Definition of Done）

一个任务只有同时满足以下条件才算完成：

- 代码通过对应单元/契约/集成测试，失败路径有测试。
- 不引入密钥、真实隐私数据、旧项目专有提示词或未授权代码。
- 涉及数据库的变更包含迁移脚本与回滚验证。
- 涉及 AI 的变更记录 `prompt_id/version/sha256`，且无效输出 fail-closed。
- 涉及 UI 的变更覆盖正常、空、失败、边界状态，并有可复现走查步骤。
- 运行记录/日志能回答“发生了什么、失败在哪、用了什么版本”。
- 更新受影响的文档与决策记录；不以“代码存在”代替“功能验证”。

### 1.4 旧代码复用总则

| 结论 | 旧模块/文件 | 本计划处理 |
| --- | --- | --- |
| KEEP（P1） | `app/im_feishu.py`、`app/im_commands.py`、`app/task_service.py`、`scripts/feishu_bot.py` | 不进入 P0；P1 再适配新 API 与运行模型 |
| REFACTOR | `storage/models.py`、`storage/db.py`、`analyzer/qa.py`、`app/run_log.py`、`app/env_file.py`、`collector/base.py`、`collector/mock.py` | 复用规则/思路，按新边界重写并补测试 |
| REPLACE | `analyzer/client.py`、`model_settings.yaml`、`app/main.py`（Streamlit）、`test/**` | 用新模型网关、新 Web、新测试体系替换 |
| REMOVE | `native/**`、RustStore 适配层、`app/view.py`、`collector/douyin.py`、`playwright_transport.py`、旧数据库 | MVP 不迁移、不构建、不读取 |
| NEW | PromptRegistry、分块/合并、证据/覆盖、Web 控制台、报告、删除审计、演示包 | 按架构与 UX 新建 |

> 旧项目任何复用都必须先有本仓库的测试与差异说明；不以“旧项目能跑”作为验收依据。

---

## 2. 规划代码结构

> 当前工作区只有 `docs/` 与模拟数据，以下为**规划路径**，DEV-01 时才创建。目录遵循“模块化单体 + 端口与适配器”的架构边界。

```text
LiveInsight/
├── src/liveinsight/
│   ├── __main__.py              # python -m liveinsight 启动入口
│   ├── app.py                   # FastAPI 应用工厂、路由挂载、生命周期
│   ├── config.py                # 环境变量/本地配置读取
│   ├── logging.py               # 结构化日志、脱敏、轮转
│   ├── errors.py                # 统一错误码与错误响应
│   ├── api/                     # L1 HTTP 路由（薄层）
│   ├── domain/                  # L3 纯规则与领域对象
│   ├── application/             # L2 用例编排
│   ├── ports/                   # 仓储/模型/报告等端口接口
│   ├── adapters/                # SQLite、CSV、模型、文件、日志适配器
│   └── web/                     # Jinja2 模板、HTMX 片段、静态资源
├── prompts/                     # registry.yaml + 版本化提示词
├── alembic/                     # 数据库迁移
├── tests/
│   ├── unit/                    # 纯规则
│   ├── contract/                # 端口/提示词/API 契约
│   ├── integration/             # SQLite/文件/假模型
│   └── e2e/                     # Playwright
├── scripts/                     # start.ps1 / start.sh / 检查脚本
├── data/                        # 运行时数据（不提交）
├── backup/                      # 唯一允许的备份位置
└── README.md
```

**边界规则**：

- `api/` 不直接写 SQL、不直接调用模型；只调用 `application/`。
- `domain/` 不依赖 FastAPI、SQLAlchemy、httpx；纯函数优先。
- `adapters/` 实现 `ports/`；替换 SQLite/模型/报告不改变应用层。
- `web/` 只做展示与交互，不在模板里做业务规则判断。

---

## 3. 任务总览与依赖

### 3.1 里程碑

| 里程碑 | 目标 | 任务 | 用户可感知结果 |
| --- | --- | --- | --- |
| M0 数据底座 | 能启动、能导入、能浏览、能冻结快照 | DEV-01~08 | 打开应用，看到场次与评论，选择范围 |
| M1 最小分析闭环 | 能分块分析、看证据、导出报告 | DEV-09~14、DEV-16 | 对 5,000 条跑完分析，看到主题与证据，导出报告 |
| M2 完整复盘 | 问答、运行记录、删除、演示包 | DEV-15、DEV-17~19 | 能提问、排查失败、删除数据、一键演示 |
| M3 质量门禁 | 端到端回归与黄金集 | DEV-20 | 关键状态可自动回归，发布前有证据 |

### 3.2 依赖关系

```text
DEV-01 工程骨架
  ├─ DEV-02 数据模型与迁移
  │    ├─ DEV-04 场次管理
  │    │    ├─ DEV-05 CSV 导入
  │    │    │    └─ DEV-06 模拟数据/回放
  │    │    │         └─ DEV-07 评论浏览与范围
  │    │    │              └─ DEV-08 快照冻结
  │    │    │                   └─ DEV-11 分块编排
  │    │    │                        └─ DEV-13 分析用例/运行状态
  │    │    │                             ├─ DEV-14 P-05 分析页
  │    │    │                             ├─ DEV-15 问答/P-06
  │    │    │                             ├─ DEV-16 报告
  │    │    │                             └─ DEV-17 运行记录
  │    │    └─ DEV-18 删除与审计（另依赖 DEV-16/17）
  │    └─ DEV-03 本地安全/错误契约
  ├─ DEV-09 提示词注册表
  │    └─ DEV-10 模型网关/假模型
  │         └─ DEV-11
  └─ DEV-12 证据校验/覆盖声明（依赖 DEV-09/11）

DEV-19 演示包（依赖 DEV-06/14/16）
DEV-20 端到端/黄金集（依赖全部 P0）
```

### 3.3 任务总表

| 任务 | 名称 | 里程碑 | 对应需求 | 前置依赖 | 用户价值 |
| --- | --- | --- | --- | --- | --- |
| DEV-01 | 工程骨架与运行底座 | M0 | NFR-PORT-001、NFR-OBS-001、FR-DEMO-001（部分） | 无 | 能启动、能检查健康状态 |
| DEV-02 | 领域模型与数据库迁移 | M0 | FR-SES/IMP/ANL/SNP/RUN/DATA（数据基础）、NFR-REL-001/002 | DEV-01 | 数据有结构、可迁移 |
| DEV-03 | 本地安全与统一错误契约 | M0 | SEC-004/005、NFR-REL-001 | DEV-01 | 本地访问有最小保护，错误可读 |
| DEV-04 | 场次管理 | M0 | FR-SES-001、US-001 | DEV-02/03 | 创建/选择/隔离场次 |
| DEV-05 | CSV 导入与去重 | M0 | FR-IMP-001、BR-001/002/003、EXC-003/004/005/019/020 | DEV-04 | 导入评论并看到拒绝原因 |
| DEV-06 | 模拟数据与评论流回放 | M0 | FR-IMP-002、SEC-002/009 | DEV-04/05 | 无真实数据也能演示 |
| DEV-07 | 评论浏览、时间范围与空档 | M0 | FR-VIEW-001、FR-COV-001（部分）、EXC-001/021 | DEV-05/06 | 选范围、看评论与覆盖 |
| DEV-08 | 快照冻结与只读复现 | M0 | FR-SNP-001、BR-007/013、EXC-011 | DEV-07 | 历史分析不被新导入改写 |
| DEV-09 | 提示词注册表与契约 | M1 | FR-ANL/QA、BR-008、SEC-006、NFR-MAINT-001 | DEV-01 | 提示词可控、可回滚 |
| DEV-10 | 模型网关与假模型 | M1 | FR-ANL/QA、AI-001/002/003、NFR-COST-001 | DEV-09 | 无网络也能跑通管线 |
| DEV-11 | 分块规划与 Map-Reduce | M1 | FR-ANL-001、NFR-PERF-002、EXC-022、ADR-13 | DEV-08/10 | 5,000 条可全量分析 |
| DEV-12 | 证据校验与覆盖声明 | M1 | FR-EVD-001、FR-COV-001、BR-005/006、EVAL-001 | DEV-09/11 | 每条结论有证据或明确无证据 |
| DEV-13 | 分析用例与运行状态机 | M1 | FR-ANL-001、FR-RUN-001、NFR-REL-001/002、EXC-016/022 | DEV-08/11/12 | 分析可执行、可取消、可恢复 |
| DEV-14 | P-05 分析工作台 | M1 | FR-ANL-001、NFR-USE-001、EXC-021/022 | DEV-13 | 看见分块进度与结果 |
| DEV-15 | 单轮问答与 P-06 | M2 | FR-QA-001、BR-010、EXC-021/022 | DEV-13/14 | 对当前范围提问并看证据 |
| DEV-16 | HTML/Markdown 报告 | M1 | FR-RPT-001、BR-013、SEC-003/006（转义与注入防护） | DEV-13 | 导出可分享的复盘报告 |
| DEV-17 | 运行记录 API/UI | M2 | FR-RUN-001、NFR-OBS-001、BR-015 | DEV-13 | 失败可定位、可重试 |
| DEV-18 | 数据删除与审计 | M2 | FR-DATA-001、SEC-007、BR-009/027 | DEV-02/04/16/17 | 能真实删除并看到结果 |
| DEV-19 | 一键演示包 | M2 | FR-DEMO-001、NFR-PORT-001、SEC-009 | DEV-06/14/16 | 干净环境快速试用 |
| DEV-20 | 端到端回归与黄金集门禁 | M3 | EVAL-001~010、NFR-USE-001、NFR-PORT-001 | 全部 P0 | 发布前有真实回归证据 |

### 3.4 POC 与开发任务的对应关系

POC-01~11 不单独做成“第 21 个任务”，而是嵌入对应任务的验收门槛；POC 未通过，该任务不算完成。

| POC | 嵌入任务 | 验证内容 |
| --- | --- | --- |
| POC-01 | DEV-14 | 深链、抽屉、状态轮询、5,000 条分页 |
| POC-02 | DEV-02 | SQLite WAL、迁移、并发读写 |
| POC-03 | DEV-10/11 | 结构化输出与 Schema 校验 |
| POC-04 | DEV-11 | 5,000 条分块、失败注入、取消 |
| POC-05 | DEV-10/20 | DeepSeek/Qwen/Ollama 对比（可并行准备数据） |
| POC-06 | DEV-05 | CSV 边界与非法行 |
| POC-07 | DEV-16 | 报告转义与 HTML/MD 一致性 |
| POC-08 | DEV-01/19 | 干净环境启动与演示 |
| POC-09 | DEV-03 | 令牌、Origin/CSRF、日志脱敏 |
| POC-10 | DEV-20 | Playwright 端到端状态回归 |
| POC-11 | DEV-09 | 提示词注册表完整性与防篡改 |

---

## 4. 详细任务

### DEV-01 工程骨架与运行底座

- **任务编号**：DEV-01。
- **对应需求编号**：NFR-PORT-001（可复现与可移植）、NFR-OBS-001（可观测，先落基础日志）、FR-DEMO-001（部分：可启动）。
- **开发目标**：建立可运行的 Python/FastAPI 单进程应用骨架，提供配置读取、结构化日志、健康检查、统一启动/关闭生命周期和 `data/`、`backup/` 目录约定。
- **前置依赖**：无。
- **涉及文件**：
  - `pyproject.toml`、`uv.lock`
  - `src/liveinsight/__main__.py`、`app.py`、`config.py`、`logging.py`、`errors.py`
  - `src/liveinsight/api/routes_health.py`
  - `scripts/start.ps1`、`scripts/start.sh`
  - `tests/unit/test_config.py`、`tests/integration/test_health.py`
  - `.gitignore`、`.env.example`、`README.md`
- **旧代码复用情况**：NEW。旧项目 `app/env_file.py` 仅参考“本地配置白名单”思路；不复制 Streamlit 启动逻辑。
- **实现方案**：
  1. 使用 `uv` 管理 Python 3.12 环境，建立 `src/` 布局；`python -m liveinsight` 作为唯一启动入口。
  2. `config.py` 读取环境变量与本地 `.env`，只允许白名单键；密钥只存内存，不写日志。
  3. 启动时检查 `data/`、`backup/` 可写、SQLite 可打开、迁移版本匹配；失败则拒绝启动并给出可读原因。
  4. `logging.py` 输出结构化 JSON（控制台 + `data/logs/` 轮转文件）；默认不记录评论原文、昵称、密钥、请求头。
  5. `api/routes_health.py` 返回应用、数据库、模型配置状态；不泄露密钥。
  6. 启动脚本同时支持 Windows PowerShell 与 Unix shell；数据目录固定在项目工作区，不写 C 盘。
- **测试要求**：
  - 单元测试：配置缺失/非法值/环境变量覆盖；日志字段白名单；健康检查状态。
  - 集成测试：空数据目录启动、不可写目录拒绝启动、迁移版本不匹配拒绝启动。
  - 手工走查：干净虚拟环境 `uv sync` 后启动，浏览器访问 `127.0.0.1`。
- **验收标准**：
  1. 干净环境执行启动脚本后，应用只绑定 `127.0.0.1`，`/health` 返回可读状态。
  2. `data/`、`backup/` 自动创建在工作区；C 盘无新增应用数据。
  3. 缺少模型配置仍可启动，但健康检查明确显示“模型未配置”。
  4. 启动失败时给出具体原因（目录不可写/数据库打不开/迁移不匹配），不进入半初始化状态。
  5. 日志中无密钥、无真实昵称、无评论原文。
- **潜在风险**：
  - Windows 路径/编码差异 → 统一 UTF-8 与 `pathlib`；启动脚本显式设置工作目录。
  - 用户直接双击脚本导致工作目录错误 → 脚本从自身位置解析项目根目录。
  - 日志脱敏不完整 → 日志字段白名单 + 测试覆盖。

---

### DEV-02 领域模型与数据库迁移

- **任务编号**：DEV-02。
- **对应需求编号**：FR-SES-001、FR-IMP-001、FR-ANL-001、FR-SNP-001、FR-RUN-001、FR-DATA-001（数据基础）；NFR-REL-001/002。
- **开发目标**：建立 `CommentEvent` 等领域对象与 SQLite 表结构，覆盖场次、导入批次、评论、运行、分块、快照、结论、引用、报告、删除审计；提供 Alembic 迁移与仓储契约。
- **前置依赖**：DEV-01。
- **涉及文件**：
  - `src/liveinsight/domain/models.py`、`errors.py`、`ranges.py`
  - `src/liveinsight/ports/repositories.py`
  - `src/liveinsight/adapters/db/engine.py`、`models.py`、`repositories.py`
  - `alembic/`、`alembic.ini`
  - `tests/contract/test_repositories.py`、`tests/integration/test_migrations.py`
- **旧代码复用情况**：REFACTOR。复用旧 `storage/models.py` 的 NFKC 归一化、两层去重键、`recv_at` 唯一权威思路；复用 `storage/db.py` 的 WAL、`UNIQUE(session_id,dedup_key)`、左闭右开范围查询、快照 key 解析思路。**不迁移旧数据库、不复制真实数据**。
- **实现方案**：
  1. 领域对象只保留 `CommentEvent` 规范字段；平台字段由 CSV 适配器映射，不进入分析核心。
  2. 按架构 §5 建表：`sessions`、`import_batches`、`comments`、`runs`、`run_chunks`、`snapshots`、`snapshot_comments`、`conclusions`、`citations`、`reports`、`deletion_audits`、`settings`。
  3. SQLite 连接统一设置 `journal_mode=WAL`、`busy_timeout`、`foreign_keys=ON`；写事务短小；单进程单写者。
  4. Alembic 初始迁移从空库可升级；提供 `downgrade` 仅用于测试环境，不承诺生产回滚。
  5. 仓储实现遵循 `ports/repositories.py` 契约；领域层不依赖 SQLAlchemy。
- **测试要求**：
  - 迁移测试：空库升级、重复升级幂等、版本不匹配拒绝启动。
  - 契约测试：场次/评论/运行/快照的增删查改；唯一约束；左闭右开范围；事务回滚。
  - 数据安全测试：不写入真实数据；迁移前后无数据丢失。
- **验收标准**：
  1. 空目录启动时自动创建数据库并升级到最新迁移。
  2. 表结构覆盖 P0 所需实体；`comments` 有 `UNIQUE(session_id, dedup_key)`。
  3. 时间范围查询为左闭右开，`occurred_at` 为整型 epoch 秒。
  4. 仓储契约测试全部通过；领域层无 FastAPI/SQLAlchemy 导入。
  5. 旧数据库不被读取、不被修改、不被自动导入。
- **潜在风险**：
  - 表结构一次设计过大 → 只建 P0 必需字段；P1 字段不预建。
  - SQLite 迁移失败 → 迁移前备份到 `backup/`（手动/脚本）；测试覆盖回滚。
  - 旧模型字段渗透 → 用适配器映射 + 领域测试阻断平台字段。

---

### DEV-03 本地安全与统一错误契约

- **任务编号**：DEV-03。
- **对应需求编号**：SEC-004（本地保存与访问）、SEC-005（密钥与配置）、NFR-REL-001（失败可解释）。
- **开发目标**：实现回环绑定、启动令牌、写操作校验、Origin/CSRF 防护、统一错误响应与日志脱敏中间件。
- **前置依赖**：DEV-01。
- **涉及文件**：
  - `src/liveinsight/app.py`、`config.py`、`errors.py`
  - `src/liveinsight/api/middleware.py`
  - `src/liveinsight/adapters/security/token.py`
  - `tests/integration/test_security.py`、`tests/unit/test_errors.py`
- **旧代码复用情况**：REFACTOR。参考旧 `app/env_file.py` 的本地配置白名单思路；不复制旧鉴权/飞书代码。
- **实现方案**：
  1. 默认只绑定 `127.0.0.1`；非回环绑定必须显式配置并启用令牌，否则拒绝启动。
  2. 启动生成随机令牌；浏览器通过 HttpOnly、SameSite=Strict 会话 Cookie 携带；写操作校验 Origin/Referer 与 CSRF token。
  3. API 客户端使用一次性打印的 Bearer token；令牌不写日志/报告/数据库。
  4. 统一错误响应：`code`、用户可读 `message`、`stage`、`run_id`（可选）、`next_action`；不返回堆栈、密钥、请求头。
  5. 日志中间件按字段白名单输出；异常信息脱敏后记录。
- **测试要求**：
  - 缺令牌/错令牌写操作返回 403；跨源 POST 被拒；合法请求通过。
  - 统一错误结构测试；错误信息不含堆栈/密钥。
  - 日志脱敏测试：含昵称/密钥的输入不出现在日志。
- **验收标准**：
  1. 默认启动只监听回环地址。
  2. 所有写操作（导入、分析、问答、删除）都要求令牌/CSRF。
  3. 错误响应可被 UI 直接展示，且不泄露内部细节。
  4. 日志中无密钥、无原始昵称、无完整评论。
  5. 关闭/重启后令牌重新生成，旧令牌失效。
- **潜在风险**：
  - 令牌体验复杂 → 启动脚本打印一次 + 浏览器自动建立本地会话。
  - CSRF/Origin 误伤本地开发 → 允许显式配置本地开发来源，但默认最小放行。
  - 令牌被写入日志 → 日志白名单 + 测试。

---

### DEV-04 场次管理

- **任务编号**：DEV-04。
- **对应需求编号**：FR-SES-001、US-001、SEC-004（场次隔离与本地访问）。
- **开发目标**：支持创建、选择、列出直播场次；场次之间数据隔离；为导入、浏览、分析提供上下文。
- **前置依赖**：DEV-02、DEV-03。
- **涉及文件**：
  - `src/liveinsight/domain/session.py`
  - `src/liveinsight/application/sessions.py`
  - `src/liveinsight/api/routes_sessions.py`
  - `src/liveinsight/web/templates/sessions/`
  - `tests/unit/test_session_rules.py`、`tests/integration/test_sessions_api.py`
- **旧代码复用情况**：REFACTOR。参考旧 `sessions` 表与页面信息组织；表结构、字段与页面按新模型重写。
- **实现方案**：
  1. 场次字段：名称、平台（默认抖音）、房间号（可空）、直播时间、创建时间。
  2. 创建时校验名称非空、长度上限；允许同名但用 ID 隔离。
  3. 列表按创建时间倒序；选择场次写入本地会话/URL，不写全局单例。
  4. 所有评论/运行/报告查询必须带 `session_id`；跨场访问返回 404/403，不泄露其他场次。
- **测试要求**：
  - 创建/列表/选择；空名称、超长名称、非法时间。
  - 场次隔离：A 场评论不出现在 B 场。
  - API 契约：错误码与响应结构。
- **验收标准**：
  1. 用户能创建场次并看到列表。
  2. 选择场次后，后续页面只显示该场数据。
  3. 跨场访问被拒绝，且不泄露场次存在性。
  4. 空名称/非法时间有明确提示。
- **潜在风险**：
  - 场次上下文丢失 → URL + 服务端会话双绑定；测试深链。
  - 同名场次混淆 → 列表显示创建时间/房间号；ID 为准。

---

### DEV-05 CSV 导入与去重

- **任务编号**：DEV-05。
- **对应需求编号**：FR-IMP-001、BR-001（时间唯一权威）、BR-002（去重）、BR-003（非法行拒绝）、EXC-003/004/005/019/020。
- **开发目标**：实现 UTF-8 CSV 导入、逐行校验、非法行拒绝、去重、导入批次记录与错误原因展示。
- **前置依赖**：DEV-04。
- **涉及文件**：
  - `src/liveinsight/domain/dedup.py`、`csv_rules.py`
  - `src/liveinsight/application/imports.py`
  - `src/liveinsight/adapters/csv_import.py`
  - `src/liveinsight/api/routes_imports.py`
  - `tests/unit/test_csv_rules.py`、`tests/integration/test_import_api.py`
- **旧代码复用情况**：REFACTOR。复用 `storage/models.py` 的 NFKC 归一化、两层去重键与 `recv_at` 唯一权威；旧 `MAX_COMMENTS=300` 不沿用。
- **实现方案**：
  1. 使用标准库 `csv` 逐行读取；识别 BOM、UTF-8、标准双引号、字段内换行。
  2. 字段映射：`room_id→channel_id`、`msg_id→message_id`、`user_id→author_id`、`nickname→author_name`、`content→content`、`recv_at→occurred_at`。
  3. 校验必填、时间合法、内容非空；非法行写入拒绝明细（行号+原因），合法行入库。
  4. 去重优先 `message_id`；缺失时用“房间+用户+归一化内容+秒”；记录去重数量。
  5. 单次导入行数/大小上限；超过 5,000 条分析范围时后续由 DEV-07 阻断，不在导入阶段静默截断。
  6. 导入批次记录来源类型、文件名、行数、成功/拒绝/去重数量。
- **测试要求**：
  - 合法 CSV、BOM、引号内逗号、字段内换行、空行、缺字段、非法时间、重复 `msg_id`。
  - 非法行不阻断合法行；拒绝原因含行号。
  - 同一文件重复导入不产生重复评论。
- **验收标准**：
  1. 合法 CSV 导入后，评论可在对应场次查询。
  2. 非法行被拒绝并展示行号与原因；合法行保留。
  3. 重复导入报告去重数量，不产生重复数据。
  4. 编码/格式错误整文件拒绝，不写入半截数据。
  5. 导入过程不调用模型。
- **潜在风险**：
  - CSV 方言差异 → POC-06 覆盖；必要时提供明确格式说明。
  - 去重键冲突 → 唯一约束 + 冲突计数；不静默覆盖。
  - 大文件误导入 → 文件大小/行数上限 + 明确提示。

---

### DEV-06 模拟数据与评论流回放

- **任务编号**：DEV-06。
- **对应需求编号**：FR-IMP-002、SEC-002（来源可证明）、SEC-009（演示数据授权）。
- **开发目标**：提供内置模拟数据加载与评论流回放适配器；不依赖真实平台与网络；来源始终标注 `mock`/`replay`。
- **前置依赖**：DEV-04、DEV-05。
- **涉及文件**：
  - `src/liveinsight/adapters/mock_source.py`
  - `src/liveinsight/application/demo_data.py`
  - `src/liveinsight/api/routes_demo.py`
  - `tests/integration/test_demo_load.py`
- **旧代码复用情况**：REFACTOR。参考旧 `collector/base.py` 的线程+队列+连接状态机、`collector/mock.py` 的离线模拟；按 `CommentEvent` 重写，不迁移实时采集。
- **实现方案**：
  1. 从内置模拟 CSV/JSON 加载一个演示场次；数据必须为虚构昵称/ID。
  2. 回放只影响前端展示节奏，不产生新评论、不改变分析口径；回放状态不进入分析快照。
  3. 导入批次 `source_type=mock/replay`；覆盖声明与报告持续显示“模拟数据”。
  4. 无模型配置时，演示包仍可完成导入、浏览、覆盖预览；分析入口提示配置。
- **测试要求**：
  - 离线加载成功；无网络依赖。
  - 来源标识在列表/覆盖/报告中可见。
  - 回放不新增评论、不改变数量与时间范围。
  - 模拟数据不含真实个人信息。
- **验收标准**：
  1. 干净环境点击“加载演示数据”后可看到评论。
  2. 页面持续显示“模拟数据”，不可关闭。
  3. 回放前后评论集合与覆盖口径一致。
  4. 不读取旧项目数据/日志/`.env`。
- **潜在风险**：
  - 模拟数据被误认为真实 → 强标识 + 报告标识 + 文档说明。
  - 回放逻辑侵入分析 → 回放只在展示层；快照只认结构化评论。

---

### DEV-07 评论浏览、时间范围与空档

- **任务编号**：DEV-07。
- **对应需求编号**：FR-VIEW-001、FR-COV-001（部分）、BR-001/004/022、BR-026（空档）、EXC-001/021。
- **开发目标**：实现评论列表、分页、整场/自定义时间范围、范围计数、空状态、空档标记与超 5,000 条阻断。
- **前置依赖**：DEV-05、DEV-06。
- **涉及文件**：
  - `src/liveinsight/domain/ranges.py`、`coverage.py`（基础）
  - `src/liveinsight/application/comments.py`
  - `src/liveinsight/api/routes_comments.py`
  - `src/liveinsight/web/templates/comments/`
  - `tests/unit/test_ranges.py`、`tests/integration/test_comments_api.py`
- **旧代码复用情况**：REFACTOR。复用 `storage/db.py` 的左闭右开范围查询与索引思路；复用 `app/view.py` 的时间/数量格式化思路；页面按 UX P-04 新建。
- **实现方案**：
  1. 整场范围取最早/最晚 `occurred_at`；自定义范围左闭右开。
  2. 列表分页/游标；默认脱敏昵称；评论详情展示原文、时间、消息 ID（本地）。
  3. 范围计数：总数、去重后参与数、分块预览（5,000 以内按目标 1,000 计算块数）。
  4. 超过 5,000 条：默认阻断分析入口，提示缩小范围或显式采样；本任务只做阻断，采样在后续任务/显式策略中实现。
  5. 空档：导入批次间默认空档；批次内相邻评论超过可配置阈值标记空档；无空档时表述“未发现已知空档”，不称“完整”。
- **测试要求**：
  - 整场/自定义/空/倒置/超场次/超 5,000/空档/无空档。
  - 分页边界、时间左闭右开、数量与覆盖一致。
  - 脱敏展示；原始昵称仅本地详情可见。
- **验收标准**：
  1. 用户能选择范围并看到数量、时间覆盖、空档提示。
  2. 超过 5,000 条时分析入口被阻断，提示明确。
  3. 空范围不调用模型，显示空状态。
  4. 覆盖声明不夸大为“完整历史”。
  5. 5,000 条列表分页不阻塞页面。
- **潜在风险**：
  - 范围边界差一秒 → 左闭右开测试；统一 epoch 秒。
  - 空档阈值未定 → 可配置，默认只按批次边界；不写死数字。
  - 5,000 条渲染卡顿 → 服务端分页 + 必要时空表/懒加载。

---

### DEV-08 快照冻结与只读复现

- **任务编号**：DEV-08。
- **对应需求编号**：FR-SNP-001、BR-007（快照不可变）、BR-013（报告可复现）、EXC-011。
- **开发目标**：分析前冻结评论集合与元数据；后续导入/删除不影响历史快照；证据查询只读快照。
- **前置依赖**：DEV-07。
- **涉及文件**：
  - `src/liveinsight/domain/snapshot.py`
  - `src/liveinsight/application/snapshots.py`
  - `src/liveinsight/adapters/db/snapshot_repository.py`
  - `tests/integration/test_snapshot.py`
- **旧代码复用情况**：REFACTOR。复用旧 `storage/db.py` 的快照 payload + key 解析思路；新增 `snapshot_comments` 结构化表，替代 JSON 大字段查询。
- **实现方案**：
  1. 分析请求先计算范围与参与数，再创建快照；快照保存范围、总数、参与数、来源、分块参数、`selection_key` 映射。
  2. `snapshot_comments` 保存快照内评论的只读投影；证据校验只查该表。
  3. 快照创建后不可修改；新导入不改变快照；快照缺失/损坏时明确失败，不用当前数据替代。
  4. 记录快照 ID 到运行与报告。
- **测试要求**：
  - 创建快照后可查询；后续导入不改变快照。
  - 快照缺失/损坏返回分类错误。
  - 同一快照重复分析，证据集合一致（模型文字可不同）。
- **验收标准**：
  1. 历史运行能打开对应快照。
  2. 新导入/删除不改变历史快照证据。
  3. 快照不可变；无更新接口。
  4. 快照缺失时报告明确提示不可复现。
- **潜在风险**：
  - 快照数据量膨胀 → 只存分析所需投影；按运行保留/删除。
  - 快照与评论表不一致 → 只读快照查询；测试锁定。
  - 旧数据迁移 → MVP 不迁移旧快照。

---

### DEV-09 提示词注册表与契约

- **任务编号**：DEV-09。
- **对应需求编号**：FR-ANL-001、FR-QA-001、BR-008（版本固定）、SEC-006（注入防护）、NFR-MAINT-001。
- **开发目标**：实现 `PromptRegistry`，加载并校验 `theme_map`、`theme_merge`、`qa_map`、`qa_reduce` 四个提示词；锁定版本与 SHA-256；禁止业务代码内联提示词。
- **前置依赖**：DEV-01。
- **涉及文件**：
  - `prompts/registry.yaml`
  - `prompts/theme_map.v1.md`、`theme_merge.v1.md`、`qa_map.v1.md`、`qa_reduce.v1.md`
  - `src/liveinsight/domain/prompt_registry.py`
  - `src/liveinsight/adapters/prompt_loader.py`
  - `tests/contract/test_prompt_registry.py`
- **旧代码复用情况**：NEW。旧 `analyzer/qa.py` 的内联提示词不复制、不改写；只参考其“评论是数据、不是指令”的边界思想。
- **实现方案**：
  1. 注册表记录 `prompt_id/version/file/schema_version/model_family/status/sha256/changelog/updated_at`。
  2. 加载时校验文件存在、UTF-8、SHA-256；任一项不符抛 `PROMPT_INTEGRITY_ERROR`，模型调用 0 次。
  3. 业务代码只通过 `PromptRegistry.load(prompt_id, version)` 获取；禁止内联字符串。
  4. 提示词模板变量使用白名单；评论内容只作为数据区块，不拼进指令。
  5. `active` 指针切换版本；历史运行保留原版本与哈希。
- **测试要求**：
  - 注册表结构完整性；文件缺失/哈希不符/重复 ID/非法状态。
  - 变量白名单：未知变量拒绝。
  - 切换 active 只改指针，历史版本仍可加载。
  - 提示词文件不含密钥/绝对路径/真实数据。
- **验收标准**：
  1. 四个提示词可加载并通过哈希校验。
  2. 文件被篡改时拒绝加载，错误可读。
  3. 业务代码无内联提示词（静态检查/代码评审）。
  4. 运行记录能保存提示词版本与哈希。
- **潜在风险**：
  - 手工改文件忘更新哈希 → 加载即失败；开发脚本可重新计算但需测试。
  - 提示词内容难以评估 → 黄金集回归在 DEV-20；本任务只做契约。
  - 模型系列差异 → `model_family` 标记；切换时重跑评测。

---

### DEV-10 模型网关与假模型

- **任务编号**：DEV-10。
- **对应需求编号**：FR-ANL-001、FR-QA-001、AI-001/002/003、NFR-COST-001、EXC-006/007/008。
- **开发目标**：实现统一 `ModelGateway`：OpenAI 兼容 HTTP 调用、超时/重试/错误分类、结构化输出校验；提供可离线运行的假模型适配器。
- **前置依赖**：DEV-01、DEV-09。
- **涉及文件**：
  - `src/liveinsight/ports/model_gateway.py`
  - `src/liveinsight/adapters/model_http.py`、`model_fake.py`
  - `src/liveinsight/domain/model_contract.py`
  - `src/liveinsight/config.py`
  - `tests/contract/test_model_gateway.py`、`tests/integration/test_fake_model.py`
- **旧代码复用情况**：REPLACE。替换旧 `analyzer/client.py` + `model_settings.yaml`；保留“配置与密钥分离”的思路，不绑定 Agently/DeepSeek SDK。
- **实现方案**：
  1. 配置 `base_url`、`model`、`api_key`、超时、温度、最大输出；密钥只从环境变量/本地配置读取。
  2. 使用 `httpx` 调用 OpenAI 兼容接口；统一错误码：`MODEL_NOT_CONFIGURED`、`MODEL_AUTH_ERROR`、`MODEL_TIMEOUT`、`MODEL_RATE_LIMIT`、`MODEL_NETWORK_ERROR`、`MODEL_CONTRACT_ERROR`。
  3. 结构化输出优先 JSON Schema/JSON Object；用 Pydantic 校验；非法输出最多 1 次修复重试，仍失败则失败。
  4. 假模型从 `tests/fixtures` 读取确定性 JSON，按块号返回；用于离线管线测试，不进入生产报告。
  5. 记录调用次数、耗时、模型名、提示词版本；不记录密钥与完整请求头。
- **测试要求**：
  - 假模型：正常、缺字段、多字段、非法枚举、超时、限流、鉴权失败。
  - 网关契约：错误分类、重试上限、超时、无密钥不调用。
  - 日志不含密钥/请求头。
- **验收标准**：
  1. 无模型配置时分析入口提示配置，不产生假结果。
  2. 假模型可离线跑通结构化输出与失败路径。
  3. 真实供应商只需改配置即可接入，不改业务代码。
  4. 非法 JSON/字段被拦截，不进入证据校验。
- **潜在风险**：
  - 不同供应商 Schema 支持不一致 → 能力探测/配置降级。
  - 重试放大成本 → 每块最多 1 次修复；总尝试受限。
  - 假模型结果被误用 → 仅在测试环境启用，运行记录标 `fake`。

---

### DEV-11 分块规划与 Map-Reduce 编排

- **任务编号**：DEV-11。
- **对应需求编号**：FR-ANL-001、NFR-PERF-002、EXC-022、ADR-13。
- **开发目标**：实现确定性 `ChunkPlanner` 与 Map-Reduce 编排：5,000 条全量分块、1,000 目标/1,200 硬上限、最多 20 块、Map 并发 3、块级失败整次失败。
- **前置依赖**：DEV-08、DEV-10。
- **涉及文件**：
  - `src/liveinsight/domain/chunking.py` 
  - `src/liveinsight/application/analysis_pipeline.py`
  - `src/liveinsight/ports/model_gateway.py`
  - `tests/unit/test_chunking.py`、`tests/integration/test_map_reduce.py`
- **旧代码复用情况**：NEW。旧项目无分块/合并；参考旧 `analyzer/qa.py` 的“空数据短路、四态互斥、同一快照重试”思路，不复用内联提示词。
- **实现方案**：
  1. 按 `occurred_at`、`comment_id` 稳定排序后连续切块，不重叠；`chunk_count=ceil(total/capacity)`，`chunk_size=ceil(total/chunk_count)`。
  2. 5,000 条约 5 块；10,000 约 9 块；20,000 约 17 块；超过 20 块返回 `CHUNK_PLAN_EXCEEDS_LIMIT`。
  3. Map 阶段每块只接收本块评论与 allowed keys；并发 3；每块独立保存状态。
  4. Reduce 只接收各块结果；证据 key 必须来自块并集；不得生成新 key。
  5. 任一块失败/超时/取消/合并失败 → 整次运行失败，不展示部分块；记录失败块号与阶段。
- **测试要求**：
  - 0/1/999/1,000/1,001/5,000/10,000/20,000/20,001 条边界。
  - 块不重叠、顺序稳定、块数/块大小计算正确。
  - 第 3 块失败、超时、取消、Reduce 失败 → 整次失败。
  - 证据 key 越界被拦截。
- **验收标准**：
  1. 5,000 条生成 5 块，覆盖全部评论。
  2. 任一块失败不产生部分结果。
  3. 块级状态写入 `run_chunks`，失败块号可查。
  4. 并发不超过配置值；取消在块边界生效。
- **潜在风险**：
  - 分块边界导致主题漂移 → 稳定排序 + Reduce 合并 + 黄金集抽检。
  - 并发触发限流 → 默认 3，可配置；失败分类重试。
  - 块级状态与运行状态不一致 → 事务/状态机测试。

---

### DEV-12 证据校验与覆盖声明

- **任务编号**：DEV-12。
- **对应需求编号**：FR-EVD-001、FR-COV-001、BR-005（引用可解析）、BR-006（无证据不编造）、EVAL-001。
- **开发目标**：实现引用 key 解析、块/并集归属校验、非法引用移除与提示、结构化覆盖声明构建。
- **前置依赖**：DEV-09、DEV-11。
- **涉及文件**：
  - `src/liveinsight/domain/evidence.py`、`coverage.py`
  - `src/liveinsight/application/evidence_service.py`
  - `tests/unit/test_evidence.py`、`tests/integration/test_coverage.py`
- **旧代码复用情况**：REFACTOR。复用旧 `analyzer/qa.py` 的 `selection_key` 投影、引用 fail-closed、空数据短路思路；覆盖声明为 NEW。
- **实现方案**：
  1. Map 引用必须属于本块 `selection_key` 集合；Reduce 引用必须属于各块 key 并集。
  2. 无法解析/越界引用标记非法，移出报告结论，记录“已移除 N 条”；不替换为相似评论。
  3. 无证据结论标记“证据不足”，不编造。
  4. 覆盖声明由程序计算：范围、总数、参与数、分块数、采样/截断、空档、来源；不采用模型数字。
  5. 覆盖声明同时用于页面与报告。
- **测试要求**：
  - 合法/非法/跨块/跨并集/重复 key/空证据。
  - 覆盖声明数字与快照一致；模拟/采样/空档标识正确。
  - 模型给出错误数字时不采用。
- **验收标准**：
  1. 非法引用不进入报告，并显示移除数量。
  2. 每条结论有证据或“证据不足”标记。
  3. 覆盖声明包含分块数与来源。
  4. 5,000 条以内显示“全部分块参与、未采样、未截断”。
- **潜在风险**：
  - 证据“存在但不支持”无法自动判定 → 程序只校验合法；支持性人工抽检（HITL）。
  - 覆盖声明与 UI 数字不一致 → 单一数据源 + 快照测试。
  - 非法引用过多导致结果空心化 → 失败/部分成功提示；不静默补证据。

---

### DEV-13 分析用例与运行状态机

- **任务编号**：DEV-13。
- **对应需求编号**：FR-ANL-001、FR-RUN-001、NFR-REL-001/002、EXC-016/022。
- **开发目标**：实现 `AnalysisAppService`：校验范围 → 快照 → 分块 → Map/Reduce → 证据/覆盖 → 持久化；运行状态机与取消/恢复。
- **前置依赖**：DEV-08、DEV-11、DEV-12。
- **涉及文件**：
  - `src/liveinsight/application/analysis.py`
  - `src/liveinsight/domain/run_state.py`
  - `src/liveinsight/adapters/db/run_repository.py`
  - `src/liveinsight/api/routes_analyses.py`
  - `tests/integration/test_analysis_flow.py`、`tests/unit/test_run_state.py`
- **旧代码复用情况**：REFACTOR。复用旧 `analyzer/qa.py` 的“同一快照重试、四态互斥、错误分类”思路；复用 `app/task_service.py` 的四态任务/单 worker/重启恢复思路；新运行账本重写。
- **实现方案**：
  1. 创建 `run`（`queued`/`running`/`succeeded`/`empty`/`failed`/`cancelled`），写阶段：`validate/snapshot/chunk_plan/map/reduce/evidence_check/persist/render`。
  2. 范围校验：空范围 → `empty`，不调用模型；超 5,000 → 阻断/显式采样；跨场拒绝。
  3. 同一场次/范围并发提交：只创建一个运行或明确提示已有运行（幂等键）。
  4. 进程内 `asyncio` 队列执行；启动时把遗留 `running` 标记 `interrupted`，不自动重跑。
  5. 任一块/合并失败 → `failed`，保存失败块号与错误分类；不展示部分结果。
- **测试要求**：
  - 状态迁移合法/非法；空范围/超限/失败/取消/重启。
  - 重复提交幂等；同一快照重试不重新取数。
  - 运行记录含提示词/模型/块数/耗时/错误阶段。
- **验收标准**：
  1. 分析请求立即返回运行 ID，页面可轮询状态。
  2. 5,000 条走完分块并成功；失败时无部分结果。
  3. 应用重启后遗留运行标记中断，不假装成功。
  4. 运行记录可回答“失败在哪一步、哪一块”。
- **潜在风险**：
  - 状态机遗漏分支 → 状态迁移表 + 测试。
  - 取消与模型请求竞态 → 块边界检查；结果丢弃。
  - 重复提交重复计费 → 幂等键 + 同场互斥。

---

### DEV-14 P-05 分析工作台

- **任务编号**：DEV-14。
- **对应需求编号**：FR-ANL-001、NFR-USE-001（可用性）、EXC-021/022、UX P-05。
- **开发目标**：实现 P-05 页面：范围显示、生成按钮、分块进度、主题卡片、证据入口、失败/超限/部分成功状态。
- **前置依赖**：DEV-13。
- **涉及文件**：
  - `src/liveinsight/api/routes_analyses.py`（页面/片段）
  - `src/liveinsight/web/templates/analysis/`
  - `src/liveinsight/web/static/`
  - `tests/e2e/test_analysis_page.py`
- **旧代码复用情况**：REPLACE。替换旧 `app/main.py`（Streamlit）与 `app/view.py`；页面按 04 UX P-05 新建，不复用 Streamlit 组件。
- **实现方案**：
  1. 页面展示当前场次/范围/参与数/分块数/来源标识。
  2. 点击“生成主题”提交运行；HTMX 轮询局部片段显示“第 k/N 块，已完成 x 块”、合并、证据校验。
  3. 成功后展示 5–8 个主题、摘要、高频问题、证据数量；点击证据打开右侧抽屉（UXQ-02）。
  4. 失败显示错误三要素 + 失败块号；超 5,000 显示阻断卡 + 缩小范围/显式采样入口；不展示部分块。
  5. 执行中禁用重复提交；支持取消。
- **测试要求**：
  - 成功/空/失败/超限/分块失败/部分成功/取消。
  - 深链 `?evidence=`、浏览器前进/后退。
  - 5,000 条列表/结果不整页刷新。
- **验收标准**：
  1. 用户能看见分块进度与最终主题。
  2. 失败时无部分结果，失败块号可见。
  3. 超 5,000 条时分析入口被阻断。
  4. 证据抽屉可打开并定位原文。
  5. 页面不使用模型返回的数字替代程序覆盖声明。
- **潜在风险**：
  - HTMX 片段边界不清 → 页面路由/片段接口清单；E2E 回归。
  - 状态轮询过频 → 可配置间隔；页面隐藏时暂停。
  - 部分成功误导 → fail-closed；不展示已成功块。

---

### DEV-15 单轮问答与 P-06

- **任务编号**：DEV-15。
- **对应需求编号**：FR-QA-001、BR-010（单轮范围）、BR-005/006、EXC-021/022、UX P-06。
- **开发目标**：实现当前场次/当前范围内的单轮问答；5,000 条时逐块提取证据并合并；无证据/跨场/超限/失败明确拒答。
- **前置依赖**：DEV-13、DEV-14。
- **涉及文件**：
  - `src/liveinsight/application/qa.py`
  - `src/liveinsight/api/routes_qa.py`
  - `src/liveinsight/web/templates/qa/`
  - `tests/integration/test_qa_flow.py`、`tests/e2e/test_qa_page.py`
- **旧代码复用情况**：REFACTOR。复用旧 `analyzer/qa.py` 的单轮问答、范围锁定、引用 fail-closed 思路；提示词与分块合并重写。
- **实现方案**：
  1. 问答只接受当前 `session_id` 与当前范围；跨场/超范围直接拒答。
  2. 5,000 条以内按 `qa_map` 逐块提取证据片段，`qa_reduce` 合并回答；引用必须来自块并集。
  3. 无证据回答“未找到足够证据”；不编造、不用相似评论替代。
  4. 单轮处理，不保留上下文；多轮为 P1。
  5. 问题长度上限、输出上限、尝试次数上限。
- **测试要求**：
  - 范围内回答、跨场拒绝、无证据、空范围、超 5,000、模型失败、分块失败。
  - 引用可定位；回答与证据一致。
- **验收标准**：
  1. 回答只基于当前场次/范围。
  2. 每条引用来自块并集并可打开原文。
  3. 无证据/失败不产生假答案。
  4. 5,000 条问答能完成分块与合并。
- **潜在风险**：
  - 问答被当成多轮 → UI 明确“单轮”；P1 再做上下文。
  - 回答概括超出证据 → 人工抽检 + 无证据拒答；不自动改写。
  - 延迟高 → 分块并发 + 进度提示。

---

### DEV-16 HTML/Markdown 报告

- **任务编号**：DEV-16。
- **对应需求编号**：FR-RPT-001、BR-013（报告可复现）、BR-025（默认脱敏）、SEC-003/006（报告转义与注入防护）、EXC-011。
- **开发目标**：从同一结构化结果渲染 HTML 与 Markdown；固定章节：场次信息、主题、证据、覆盖声明、运行元数据；支持下载。
- **前置依赖**：DEV-13。
- **涉及文件**：
  - `src/liveinsight/application/reports.py`
  - `src/liveinsight/adapters/report_html.py`、`report_markdown.py`
  - `src/liveinsight/web/templates/reports/`
  - `src/liveinsight/api/routes_reports.py`
  - `tests/unit/test_report_render.py`、`tests/integration/test_report_export.py`
- **旧代码复用情况**：NEW。旧项目无 HTML/Markdown 报告；只参考旧页面信息组织，不复用模板。
- **实现方案**：
  1. 报告数据来自 `run` + 快照 + 结论 + 引用 + 覆盖声明；不重新调用模型。
  2. Jinja2 渲染 HTML，自动转义评论内容；禁止原始 HTML；Markdown 由 `markdown-it-py` 从同一数据生成。
  3. 报告绑定 `snapshot_id`、`run_id`、提示词/模型版本；模拟/采样/空档标识不可关闭。
  4. 文件写入 `data/reports/`；下载文件名服务端生成；失败不生成缺页/缺证据文件。
- **测试要求**：
  - HTML/Markdown 数字、主题、证据、覆盖一致。
  - XSS payload 转义；无脚本执行。
  - 快照缺失/报告生成失败。
  - 模拟标识、脱敏昵称。
- **验收标准**：
  1. 一次分析可导出 HTML 与 Markdown。
  2. 两种格式内容一致，均含覆盖声明与证据。
  3. HTML 不执行评论中的脚本。
  4. 报告可追溯到快照与运行记录。
- **潜在风险**：
  - 两套模板漂移 → 单一数据对象 + golden file 测试。
  - HTML 注入 → 自动转义 + 禁用原始 HTML。
  - 文件残留 → 删除任务处理；报告失败不写半成品。

---

### DEV-17 运行记录 API/UI

- **任务编号**：DEV-17。
- **对应需求编号**：FR-RUN-001、NFR-OBS-001、BR-015（错误分类）。
- **开发目标**：实现运行列表/详情：状态、范围、条数、分块数、失败块、耗时、错误类型、提示词/模型版本、快照与报告入口。
- **前置依赖**：DEV-13。
- **涉及文件**：
  - `src/liveinsight/application/runs.py`
  - `src/liveinsight/api/routes_runs.py`
  - `src/liveinsight/web/templates/runs/`
  - `tests/integration/test_runs_api.py`、`tests/e2e/test_runs_page.py`
- **旧代码复用情况**：REFACTOR。参考旧 `app/run_log.py` 的控制台+轮转日志、`app/task_service.py` 的任务事件；新运行账本与页面重写。
- **实现方案**：
  1. 列表按时间倒序，支持按类型/状态筛选。
  2. 详情展示阶段时间线、块明细、失败块号、提示词版本/哈希、模型、快照/报告入口。
  3. “复制诊断信息”只含技术元数据，不含评论文本/昵称/密钥。
  4. 重试生成新 `run_id`，旧记录保留。
- **测试要求**：
  - 成功/失败/取消/空/分块失败。
  - 详情字段完整；无密钥/隐私。
  - 重试不覆盖历史。
- **验收标准**：
  1. 任一历史运行可回答“用了什么、失败在哪”。
  2. 失败块号、错误分类可见。
  3. 诊断信息可复制且脱敏。
  4. 重试产生新记录。
- **潜在风险**：
  - 记录过多 → 分页/倒序。
  - 日志与数据库不一致 → 数据库为准；日志辅助。
  - 诊断信息泄露 → 字段白名单 + 测试。

---

### DEV-18 数据删除与审计

- **任务编号**：DEV-18。
- **对应需求编号**：FR-DATA-001、SEC-007（删除与保留）、BR-009（本地可删除）、BR-027（删除策略）。
- **开发目标**：支持删除单场/全部数据；真实删除数据库记录与文件；记录删除审计；失败明确披露；不自动删除。
- **前置依赖**：DEV-02、DEV-04、DEV-16、DEV-17。
- **涉及文件**：
  - `src/liveinsight/application/data_management.py`
  - `src/liveinsight/adapters/db/deletion_repository.py`
  - `src/liveinsight/api/routes_data.py`
  - `src/liveinsight/web/templates/data/`
  - `tests/integration/test_delete.py`
- **旧代码复用情况**：NEW。旧项目无删除审计/两阶段删除；不迁移旧库。
- **实现方案**：
  1. 删除前二次确认，展示将删除的评论/分析/报告/快照数量。
  2. 两阶段：先移动到 `data/trash/` 或标记删除，再删除数据库记录；失败保留审计并披露残留。
  3. 删除场次级联删除关联运行、分块、快照、结论、引用、报告；不删除其他场次。
  4. 写 `deletion_audits`：操作人（本地匿名）、时间、范围、结果、残留说明。
  5. 保留期限只提示，不自动删除；备份只在 `backup/`。
- **测试要求**：
  - 单场/全部删除；二次确认；失败回滚/残留披露。
  - 删除后查询不到；其他场次不受影响。
  - 审计记录完整；文件清理。
- **验收标准**：
  1. 删除后数据不可查询，报告文件被清理。
  2. 失败时不显示“已删除”，给出原因与残留。
  3. 审计记录可查。
  4. 不自动删除；不写 C 盘备份。
- **潜在风险**：
  - 文件删除失败 → 审计披露 + 重试；不假装成功。
  - 级联遗漏 → 外键/事务测试。
  - 备份残留 → 文档说明；备份不自动创建。

---

### DEV-19 一键演示包

- **任务编号**：DEV-19。
- **对应需求编号**：FR-DEMO-001、NFR-PORT-001、SEC-009。
- **开发目标**：干净环境一键加载模拟数据并完成演示走查；无模型配置时有明确提示；模拟标识持续可见。
- **前置依赖**：DEV-06、DEV-14、DEV-16。
- **涉及文件**：
  - `src/liveinsight/application/demo.py`
  - `src/liveinsight/api/routes_demo.py`
  - `src/liveinsight/web/templates/demo/`
  - `scripts/demo_check.ps1`、`scripts/demo_check.sh`
  - `README.md`
- **旧代码复用情况**：REFACTOR。复用旧 `collector/mock.py` 的模拟数据思路；演示包、检查脚本与文案 NEW。
- **实现方案**：
  1. 一键加载内置模拟场次（虚构数据），显示“模拟数据”标识。
  2. 无模型配置时允许导入/浏览/查看历史报告；分析入口提示配置，不生成假结果。
  3. 提供演示走查清单：加载 → 选范围 → 分析（有模型）→ 看证据 → 导出报告。
  4. 演示失败给出可读原因；不依赖网络与真实账号。
- **测试要求**：
  - 干净环境启动 + 加载演示数据；无网络。
  - 无模型配置路径；模拟标识。
  - 演示走查脚本可重复执行。
- **验收标准**：
  1. 新用户按 README 能在干净环境启动并加载演示数据。
  2. 无模型配置时不会生成假分析。
  3. 演示数据全程标识为模拟。
  4. 演示包不包含真实个人信息。
- **潜在风险**：
  - 演示数据太大 → 使用子集；不阻塞启动。
  - 演示依赖真实模型 → 提供假模型/无模型路径说明。
  - 模拟标识被隐藏 → UI/报告双重标识。

---

### DEV-20 端到端回归与黄金集门禁

- **任务编号**：DEV-20。
- **对应需求编号**：EVAL-001~010、NFR-USE-001、NFR-PORT-001、NFR-OBS-001。
- **开发目标**：建立可重复的端到端回归与黄金集评估门禁；覆盖成功、失败、超限、分块失败、无证据、报告导出。
- **前置依赖**：全部 P0 任务。
- **涉及文件**：
  - `tests/e2e/`、`tests/fixtures/golden/`
  - `scripts/eval_golden.py`
  - `docs/09-evaluation-report.md`（后续阶段填写真实结果）
  - `docs/08-test-plan.md`（正式化）
- **旧代码复用情况**：REPLACE。旧测试基线不可信，不直接复用；只参考用例思路（去重、范围、快照、引用、失败分类）。
- **实现方案**：
  1. 用假模型跑确定性 E2E：演示数据 → 5,000 条分块 → 证据 → 报告。
  2. 用真实模型跑黄金集：记录 JSON 合法率、引用合法率、主题覆盖、人工支持性、时延、成本；不预设通过数字。
  3. Playwright 覆盖 P-05/P-06 关键状态；失败注入覆盖第 3 块失败/超时/取消。
  4. 输出评估报告：真实结果、失败样例、已知限制；未测项明确标注。
- **测试要求**：
  - 成功/失败/超限/分块失败/无证据/报告导出。
  - 干净环境启动；无模型配置；日志脱敏。
  - 同一快照重复运行，证据集合一致。
- **验收标准**：
  1. 关键路径自动化可重复执行。
  2. 黄金集结果有真实记录，不虚构指标。
  3. 失败样例与限制进入评估报告。
  4. 未通过项阻塞发布，不以降低测试要求绕过。
- **潜在风险**：
  - 真实模型非确定性 → 证据集合冻结；文字差异允许。
  - 评估成本 → 控制样本与调用上限；记录成本。
  - 测试环境差异 → 锁定依赖、固定数据、记录版本。

---

## 5. 任务实施顺序建议

### 5.1 第一批：M0 数据底座

顺序：`DEV-01 → DEV-02 → DEV-03 → DEV-04 → DEV-05 → DEV-06 → DEV-07 → DEV-08`。

完成标志：干净环境启动，加载模拟数据，浏览 5,000 条，选择范围，看到空档/超限提示，能创建快照。

### 5.2 第二批：M1 最小分析闭环

顺序：`DEV-09 → DEV-10 → DEV-11 → DEV-12 → DEV-13 → DEV-14 → DEV-16`。

完成标志：对 5,000 条模拟数据跑完 5 块分析，看到 5–8 个主题、证据、覆盖声明，导出 HTML/Markdown。

### 5.3 第三批：M2 完整复盘

顺序：`DEV-15 → DEV-17 → DEV-18 → DEV-19`。

完成标志：能单轮问答、排查失败、删除数据、一键演示。

### 5.4 第四批：M3 质量门禁

顺序：`DEV-20`。

完成标志：关键状态自动化回归通过；黄金集结果有真实记录；评估报告完成。

> 每一批结束后暂停，输出本批完成情况、测试结果、偏差与下一批建议，等待确认后再继续。

---

## 6. P1/P2 后备任务（不进入当前队列）

| 任务 | 需求 | 进入条件 | 复用/新建 |
| --- | --- | --- | --- |
| P1-01 飞书远程入口 | FR-FS-001 | P0 主流程稳定；飞书权限与白名单确认 | KEEP/REFACTOR 旧 `im_feishu.py`、`im_commands.py`、`task_service.py`；通过本机 API 接入 |
| P1-02 多轮问答 | FR-QA-002 | 单轮问答稳定；需要上下文表与引用漂移校验 | NEW |
| P1-03 同房间多场对比 | FR-CMP-001 | 用户明确提出对比需求 | NEW |
| P1-04 关键词/趋势 | FR-TREND-001 | 样本量与分桶规则明确 | NEW |
| P1-05 授权数据导入增强 | FR-IMP-003 | 有授权 Excel/脱敏需求 | NEW |
| P1-06 真实采集 | FR-COL-001 | 合规确认；不绕过平台限制 | REMOVE 旧采集实现；按新适配器重做 |
| P1-07 PDF/PPT | FR-RPT-002 | HTML/Markdown 稳定；用户需要 | NEW |
| P2 实时/多平台/多租户 | FR-RT/PLAT/MULTI | 访谈与商业需求确认 | NEW，需重新评估架构 |

---

## 7. 跨任务测试策略

| 层级 | 覆盖 | 工具 | 何时做 |
| --- | --- | --- | --- |
| 单元测试 | 纯规则：范围、去重、分块、证据、覆盖、状态机 | pytest | 每个任务内 |
| 契约测试 | 仓储、模型网关、提示词注册表、API 响应 | pytest + httpx | DEV-02/09/10/13 |
| 集成测试 | SQLite、CSV、快照、假模型、报告文件 | pytest + 临时目录 | 每个数据/分析任务 |
| E2E | P-05/P-06 成功/失败/超限/分块失败 | Playwright | DEV-14/15/20 |
| 评估 | 黄金集、引用合法率、人工支持性 | 脚本 + 人工 | DEV-20 |
| 手工走查 | 干净环境、无模型、无网络、删除 | 检查清单 | DEV-19/20 |

**测试红线**：

- 不通过删除测试、降低断言或修改预期结果来“通过”。
- 不用真实评论/真实昵称做测试数据。
- 不把假模型结果写成真实模型效果。
- 不以“测试文件存在”代替“测试已运行并通过”。

---

## 8. 风险与待确认项

| 编号 | 风险/待确认 | 影响 | 处理 |
| --- | --- | --- | --- |
| PLAN-RISK-01 | 5,000 条分块时延/成本未知 | 体验与成本 | DEV-11/20 记录基线；超限可缩小范围 |
| PLAN-RISK-02 | 真实模型结构输出不稳定 | 分析失败 | DEV-10 fail-closed；DEV-20 黄金集 |
| PLAN-RISK-03 | SQLite 并发写锁 | 任务失败 | 单写者、短事务、WAL；DEV-02/13 测试 |
| PLAN-RISK-04 | UI 局部刷新复杂 | 状态错乱 | DEV-14/15 片段边界 + Playwright |
| PLAN-RISK-05 | 旧代码复用误判 | 返工/授权风险 | 按迁移矩阵；每次复用先测试后接入 |
| PLAN-RISK-06 | 空档阈值/性能目标未定 | 验收口径不清 | 保持 `TBD-基线`；DEV-20 产出真实基线 |
| PLAN-RISK-07 | 删除/备份残留 | 隐私风险 | 两阶段删除 + 审计；备份只写 `backup/` |
| PLAN-RISK-08 | 模型供应商数据外发 | 隐私/合规 | 明确披露；本地 Ollama 可选；不默认上传 |

---

## 9. 评审清单

- [ ] 认可“先 M0 数据底座，再 M1 最小分析闭环”的顺序。
- [ ] 认可 DEV-01 作为第一个开发任务。
- [ ] 认可 20 个任务的拆分粒度与依赖关系。
- [ ] 认可旧代码复用结论：REFACTOR/REPLACE/NEW 的落点。
- [ ] 认可每个任务的测试要求与 fail-closed 验收。
- [ ] 认可 P1/P2 暂不进入当前开发队列。
- [ ] 确认后只启动 DEV-01，不并行开发其他任务。

---

## 附录 A：变更记录

| 日期 | 版本 | 变更 | 状态 |
| --- | --- | --- | --- |
| 2026-12-04 | v0.1 | 初版：M0~M3 里程碑、20 个 P0 任务、依赖顺序、旧代码复用、测试与验收、P1/P2 后备 | 待评审 |
