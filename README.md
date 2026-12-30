<div align="center">

# LiveInsight · 直播播后复盘证据助手

**导入直播评论 → 快照冻结 → 分块 AI 归纳 → 每条结论挂可核查的原始评论引用 → 导出 HTML / Markdown / PDF / PPTX 复盘报告**

Python 3.12 · FastAPI · Pydantic v2 · SQLAlchemy 2 + Alembic · SQLite · Jinja2 · 提示词注册表 · Map-Reduce 评估体系

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](./LICENSE)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)
![tests: 2024 passed](https://img.shields.io/badge/tests-2024%20passed%20%7C%201%20skipped-brightgreen)

</div>

> **作品真实性声明（请先阅读）**
>
> 1. 这是作者 Qinjinghui 的个人 AI 应用工程作品，定位为「中小直播团队播后复盘」的**证据可信（Evidence-Grounded，指 AI 的每条结论都必须能追溯到真实输入原文）**助手。
> 2. 本仓库截图均来自**离线 FakeModel（假模型网关，返回内置确定性示例结果）+ 程序化构造的演示数据**，不调用真实大模型、不产生 API 费用，也**不是真实直播间数据**。
> 3. 项目尚未部署公网、没有真实用户；AI 效果数字来自开发期在**模拟评论数据集**上的评估，已在[第八节](#八测试与-ai-效果评估)和 [docs/09-evaluation-report.md](./docs/09-evaluation-report.md) 中完整标注条件与局限，请勿理解为线上效果承诺。

---

## 目录

- [一、项目背景与定位](#一项目背景与定位)
- [二、功能一览与界面截图](#二功能一览与界面截图)
- [三、技术栈](#三技术栈)
- [四、系统架构](#四系统架构)
- [五、核心机制：AI 结论的证据链](#五核心机制ai-结论的证据链)
- [六、目录结构](#六目录结构)
- [七、快速开始](#七快速开始)
- [八、测试与 AI 效果评估](#八测试与-ai-效果评估)
- [九、关键技术难点与决策](#九关键技术难点与决策)
- [十、安全与隐私设计](#十安全与隐私设计)
- [十一、资料来源与贡献声明](#十一资料来源与贡献声明)
- [十二、后续迭代计划](#十二后续迭代计划)
- [十三、发布前待补充（作者填写）](#十三发布前待补充作者填写)
- [十四、开源许可](#十四开源许可)

---

## 一、项目背景与定位

### 1.1 要解决的真实问题

直播电商（在直播间通过讲解商品、回答弹幕来带货的零售形态）团队在每场直播后，需要从几千到几万条观众评论里回答这类问题：

- 观众对哪些商品/卖点讨论最多？正负反馈分别是什么？
- 主播承诺过什么、观众追问了什么？哪些问题没有被回答？
- 跟上一场相比，观众关注点发生了什么变化？

人工逐条翻评论耗时且容易漏；直接让通用大模型（LLM，Large Language Model，大语言模型）总结又有两个硬伤：

1. **不可溯源**：模型可能生成评论里根本不存在的内容（即「幻觉 / 过度推断」），运营不敢直接拿去做决策；
2. **边界不清**：抽样了多少、有没有时间空档、哪些数据没覆盖，全靠模型「自觉」说明，无法审计。

### 1.2 产品定位

LiveInsight 把一次播后复盘拆成**概率性任务**（由大模型做语义归纳）与**确定性任务**（由程序做时间过滤、分块、去重、引用校验、覆盖统计、鉴权），并立下核心规矩：

> **AI 只负责理解和组织语言；结论是否有证据、覆盖了多少数据、引用是否合法，全部由程序判定。引用校验失败时标记为「证据不足 / 非法引用」，绝不编造或替换证据。**

目标用户是中小直播团队的运营与技术支持人员。项目立项来自作者在医疗器械外企从事技术支持时对「一线反馈归集与复盘」流程的观察，以及对直播电商公开协作场景的理解；**项目没有真实用户访谈、没有外部试用，属于完整的个人能力演示与工程验证作品**。

### 1.3 MVP 边界（刻意不做的事）

首版聚焦「**单场播后复盘 + 多场对比 + 可核查证据**」，明确不包含：实时直播流分析、多租户（SaaS 里多个相互隔离的客户组织）与角色权限体系、真实平台数据的默认采集。这些增强项在 [docs/03-PRD.md](./docs/03-PRD.md) 中归入 P1/P2 候选。

---

## 二、功能一览与界面截图

> 以下截图由仓库自带的离线演示数据 + FakeModel 生成，复现方式见 [7.3 一键离线演示](#73-一键离线演示零-api-费用)。

### 2.1 场次管理（首页）

统一管理直播场次（一场直播对应一个 Session），支持别名（好记的用户自定义名称）、平台 / 创建时间 / 数据类型筛选、逐行重命名、新建场次引导。

![场次管理](./docs/screenshots/01-session-management.png)

### 2.2 数据与评论

场次信息、评论概览、文件上传、真实采集入口、导入与采集批次历史、最新评论（固定高度内部滚动）。评论作者以匿名化代称展示，如「用户A1B2」。

![数据与评论](./docs/screenshots/02-data-comments.png)

### 2.3 分析工作台：主题卡片 + 原始证据

主题分析采用 Map-Reduce（映射-归约，先分块归纳、再合并总结的两阶段流水线）。每张主题卡片展示结论、置信度、覆盖范围，以及可逐条核查的原始评论引用（编号 + 匿名作者 + 时间 + 原文）。

![主题分析与证据引用](./docs/screenshots/03-analysis-themes.png)

### 2.4 单轮 / 多轮问答：证据校验过程可见

问答（QA，Question & Answer）支持同一场次内的多轮追问。每条回答附带引用；**当模型给出的证据编号不属于本轮快照或无法在原文中匹配时，程序会将其标红为「非法引用」并判为证据不足，而不是放过或偷偷替换**。

![问答证据面板，含非法引用拦截](./docs/screenshots/04-qa-evidence.png)

### 2.5 多场对比

选择同一房间的 2–5 个场次，程序先校验场次归属与数据范围，再生成对比结论；对比报告同样遵循证据引用与覆盖声明规则，支持 HTML / Markdown 导出。

![多场对比的场次选择](./docs/screenshots/05-compare-setup.png)

### 2.6 只读分享

每个场次可生成一个分享令牌（share token，一串不可枚举的随机字符串），外部人员通过 `/s/share/<token>` 访问**只读页面**，页面不提供任何写操作入口；无效令牌统一返回 404，避免被用来探测场次是否存在。

![只读分享页](./docs/screenshots/06-readonly-share.png)

### 2.7 功能清单（与代码一一对应）

| 模块 | 真实能力 |
|---|---|
| 数据导入 | CSV、Excel（`.xlsx`）、JSON 三种格式统一适配器；必需列 `room_id / content / recv_at`（Unix 秒级时间戳）严格匹配，缺列整文件拒绝；单文件 ≤10MB、≤50,000 行；导入预览只解析不入库；按 `session_id + 文件 SHA-256` 幂等去重；`examples/manual/` 提供正常、缺列、行错误、5001 行边界等 9 个样例 |
| 分析流水线 | 单次上限 5,000 条有效评论；以内连续时间分块全量分析、不抽样；超过 5,000 条默认拒绝，仅在用户显式选择后才按 5,000 条采样并披露；Map / Reduce 两阶段，任一块失败则整次运行失败，不展示残缺结果 |
| 证据与快照 | 分析前创建不可变快照（Snapshot，某一时刻评论数据的冻结投影）；每条评论有确定性 `selection_key`（证据编号，如 `c000001`）；Map 层与 Reduce 层两层证据键校验；所有覆盖数字（块数、截断数、采样策略、空档数、来源分布）由程序计算 |
| 问答 | 单轮问答 + 同场次多轮追问；线程归属由确定性程序规则判定；上下文仅携带最近 3 轮摘要且**禁止作为证据来源**；证据编号必须属于本轮快照，越界编号被物理拦截；线程满 10 轮后的重复/新问题有明确语义提示 |
| 多场对比 | 同房间 2–5 场对比；单一数据源聚合；报告原子写入（先临时文件再重命名）；仅在对比成功后允许导出；默认幂等，不重复生成报告 |
| 关键词与趋势 | 纯本地统计（Python 标准库 `collections` + `re`，2-gram 二元词组 + 约 180 条停用词表），**全程不调用大模型、零成本**；趋势按时间范围自动选择 5 / 15 / 30 分钟分桶 |
| 报告导出 | 统一 ReportData 数据源驱动 HTML（Jinja2 自动转义防 XSS）与 Markdown（三重转义）；导出端点另支持 PDF（reportlab）与 PPTX（python-pptx）；原子写入，失败自动清理临时文件 |
| 实时雷达（候选增强） | 采集进行中可开启：前端 15 秒轮询 + 5 分钟滑动窗口，热词纯本地提取；情绪总结默认关闭以避免 API 开销；快照独立落库 |
| 真实采集（默认关闭） | 端口适配器架构：`LiveCollector` 抽象协议 + Fake / Playwright 实现；内置 B 站、抖音、快手三套 WebSocket 弹幕协议解析器（含 protobuf 多层字段解析与 gzip/Brotli 解压、异常静默防御）；合规开关 `LIVEINSIGHT_ALLOW_REAL_COLLECTION` 默认 false；抖音采集要求有头（可见）浏览器窗口 |
| 录屏评论提取（可选依赖组） | OpenCV 每秒 2 帧等间隔抽帧 + 手动框选评论区 + 本地 RapidOCR 识别 + 版面整理（过滤等级徽章/系统提示、合并多行、拆分用户名与正文）+ SimHash（局部敏感哈希）60 秒滚动窗口跨帧去重；全程本地执行，不上传视频 |
| 渠道 | Web 页面 + 飞书机器人（lark-oapi 长连接，仅单用户私聊纯文本）+ 终端命令行，三端共用同一命令层与业务逻辑；飞书白名单 fail-closed（默认全部拒绝）；事件按 `(platform, event_id)` 唯一索引去重；每条任务记录受理/开始/完成/回复四条流水 |
| 安全运维 | 默认仅绑定 `127.0.0.1` 回环地址；启动时生成仅存内存的一次性令牌，写操作需 `X-Session-Token` 请求头；API Key 采用「SHA-256 索引 + 随机盐 + 盐值哈希」三段存储与恒定时间比较；内存滑动窗口限流（默认 100 次/分钟/Key）；CORS 默认仅放行回环来源；结构化日志脱敏；启动就绪检查（目录可写、数据库可打开、迁移版本匹配） |

---

## 三、技术栈

| 分层 | 选型 | 用途 | 选择理由（简要） |
|---|---|---|---|
| 语言 / 运行时 | Python 3.12（`<3.13`） | 全栈主语言 | AI/数据生态成熟；类型注解完善 |
| Web 框架 | FastAPI + Uvicorn | HTTP API 与服务端渲染页面 | 原生异步、Pydantic 校验、OpenAPI 文档；单体部署简单 |
| 数据校验 | Pydantic v2 + pydantic-settings | 请求 Schema、配置与环境变量 | 入口两层拦截（格式 + 业务规则），fail-closed（出错即拒） |
| ORM / 迁移 | SQLAlchemy 2 + Alembic（15 个迁移，0001–0015） | SQLite 持久化与可降级 schema 演进 | 单一模型事实源；迁移脚本随包分发 |
| 数据库 | SQLite（WAL 模式、StaticPool） | 零外部依赖本地库 | 个人作品开箱即用；预留 `DB_URL` 可切 PostgreSQL/MySQL |
| 模板 | Jinja2（`autoescape=True`，25 个模板） | 服务端渲染 Web 页面 | 无独立前端构建链；自动转义防 XSS |
| 提示词工程 | 自建 PromptRegistry + `prompts/registry.yaml` | 版本化提示词、SHA-256 完整性校验、模板变量白名单 | 提示词与代码分离；切版本只改注册表指针；历史版本只读可回滚 |
| 模型接入 | 端口适配器：FakeModelGateway / RealModelGateway（OpenAI 兼容协议，开发期用 qwen3.8-flash） | 离线测试与真实 LLM 可互换 | 业务 Pipeline 不感知模型来源；测试全程零费用、可复现 |
| 评估 | pytest + LLM-as-a-Judge（评审模型按固定量规打分）+ 黄金题集 | 单元 / 集成 / 契约 / E2E 测试与 AI 效果评估 | 质量门禁预登记，不达标不切换 active 提示词 |
| 采集 / OCR（可选） | Playwright、OpenCV、RapidOCR（onnxruntime）、brotli | 三平台弹幕采集、录屏抽帧与本地文字识别 | 真实平台适配与重型 OCR 均隔离在可选依赖组 |
| IM 渠道 | lark-oapi | 飞书私聊机器人 | 官方 SDK 长连接 + 自动重连，仅新增一个渠道依赖 |
| 报告 | Jinja2 / reportlab / python-pptx | HTML / Markdown / PDF / PPTX 导出 | 同一 ReportData 数据源，避免多套解析逻辑 |
| 工程化 | uv（锁文件）、Docker / Docker Compose、PowerShell 脚本 | 依赖锁定、容器化、一键演示 | 干净环境可复现；镜像约 495MB（python:3.12-slim） |

> 说明：本项目**没有使用**自主 Agent 编排、MCP（Model Context Protocol，模型上下文协议）或向量数据库 / RAG 作为主链路（仓库中的 `rag_retriever.py` 是独立的增强实验模块，与主快照证据链区分）。它的工程含量集中在 **LLM 应用的可信输出、评估体系与全栈交付**，而不是框架堆砌。

---

## 四、系统架构

整体采用**模块化单体 + 端口适配器（Ports & Adapters，把业务核心与外部技术细节用接口隔离开）**：

```mermaid
flowchart TB
    subgraph Clients["接入层"]
        Web["Web 浏览器<br/>Jinja2 服务端渲染"]
        Terminal["终端命令行渠道"]
        Lark["飞书机器人渠道<br/>lark-oapi 长连接"]
    end

    subgraph ApiLayer["API 层（src/liveinsight/api）"]
        MW["安全中间件<br/>启动令牌 / API Key / CORS / 限流"]
        Routes["21 个路由模块<br/>会话 / 导入 / 分析 / 问答 / 对比 / 报告 / 分享 / 采集"]
    end

    subgraph AppLayer["应用层（src/liveinsight/application）"]
        Services["用例服务与事务编排<br/>会话 / 导入 / 快照 / 问答 / 对比 / 报告 / 删除审计"]
        Pipeline["AnalysisPipeline<br/>Map-Reduce 分块编排与块状态机"]
        IMGateway["IM 网关 + 命令层<br/>三端共用"]
    end

    subgraph DomainLayer["领域层（src/liveinsight/domain，纯函数）"]
        Rules["分块 / 时间范围 / 去重 / 覆盖统计<br/>证据校验 / 问答规则 / 会话规则 / 限流"]
        Registry["PromptRegistry<br/>SHA-256 校验 + 变量白名单"]
    end

    subgraph Ports["端口（src/liveinsight/ports，抽象协议）"]
        ModelPort["ModelGateway"]
        CollectorPort["LiveCollector"]
        RepoPort["Repository 协议"]
        ExtractorPort["VideoExtractor"]
    end

    subgraph Adapters["适配器层（src/liveinsight/adapters）"]
        FakeGW["FakeModelGateway<br/>离线夹具"]
        RealGW["RealModelGateway<br/>OpenAI 兼容 / 通义千问"]
        DB[("SQLite + Alembic")]
        Files["CSV / XLSX / JSON<br/>HTML / MD / PDF / PPTX"]
        Collector["Playwright 采集器<br/>B站 / 抖音 / 快手解析器"]
        OCR["OpenCV + RapidOCR<br/>本地识别"]
    end

    Web --> MW
    Terminal --> IMGateway
    Lark --> IMGateway
    MW --> Routes --> Services
    IMGateway --> Services
    Services --> Pipeline
    Services --> Rules
    Pipeline --> Rules
    Pipeline --> Registry
    Pipeline --> ModelPort
    Services --> RepoPort
    Services --> CollectorPort
    Services --> ExtractorPort
    ModelPort -.实现.-> FakeGW
    ModelPort -.实现.-> RealGW
    RepoPort -.实现.-> DB
    RepoPort -.实现.-> Files
    CollectorPort -.实现.-> Collector
    ExtractorPort -.实现.-> OCR
```

**依赖方向铁律**：领域层不 import 任何框架 / IO；应用层编排事务与状态；适配器实现端口；API 层只做协议转换与鉴权。因此把真实大模型换成假模型、把 SQLite 换成别的数据库、把采集器换成 Fake，都不需要改动核心分析逻辑。

---

## 五、核心机制：AI 结论的证据链

这是本项目最核心的设计，也是与「套壳聊天机器人」的主要区别。

```mermaid
flowchart TD
    A["导入评论<br/>严格列名校验 + 行数/大小上限"] --> B["创建不可变快照<br/>快照元信息与评论投影单事务写入"]
    B --> C["确定性连续分块<br/>按评论时间升序，不重叠、不随机"]
    C --> D["Map 阶段：块 1..N 并行归纳<br/>模型只能看到本块数据"]
    D --> E{"块证据键校验<br/>键必须属于本块真实 key 集合"}
    E -->|非法| F["该块标记 MODEL/EVIDENCE 错误<br/>按错误类型决定是否可重试（最多 1 次修复）"]
    E -->|合法| G["Reduce 阶段：仅合并主题摘要与证据键<br/>禁止生成新的原始证据"]
    F --> H{"任一块失败？"}
    H -->|是| X["整次运行标记 failed<br/>不向前端展示残缺结论"]
    H -->|否| I["全局证据校验<br/>证据键必须属于全量快照 key 集合"]
    G --> I
    I --> J{"证据是否全部合法且语义匹配？"}
    J -->|是| K["结论标记为有效证据<br/>报告展示编号/作者/时间/原文"]
    J -->|否| L["保留模型结论供参考<br/>但标记「证据不足 / 非法引用」"]
    K --> M["覆盖声明由程序确定性计算<br/>块数 / 截断 / 采样 / 空档 / 来源分布"]
    L --> M
    M --> N["Web 工作台 + HTML/MD/PDF/PPTX 报告<br/>同一 ReportData 单一数据源"]
```

配套的工程约束：

1. **快照可复现**：分析前冻结数据，后续导入新评论不影响历史运行；`selection_key` 由固定格式与排序后的 payload 哈希确定性生成，快照被篡改会抛出 `SnapshotCorruptError`。
2. **两层零信任校验**：Map 层防模型引用别的块，Reduce 层防模型编造全量快照中不存在的键。
3. **数字不信模型**：报告中所有覆盖范围数字来自快照元数据与分块规划的程序计算，模型输出的数字一律不采信。
4. **提示词也是受管资产**：58 个提示词相关文件统一在 `prompts/registry.yaml` 登记 `prompt_id / version / file / schema_version / model_family / status / sha256 / changelog`；加载时校验文件存在、UTF-8 编码与 SHA-256；模板变量走白名单，用户输入不能被拼成指令。
5. **模型输出强 Schema 校验**：不符合 Pydantic 结构的返回直接判为 `MODEL_CONTRACT_ERROR`（模型契约错误），不做模糊正则兜底。

---

## 六、目录结构

```text
LiveInsight-GitHub/
├─ src/liveinsight/
│  ├─ api/                 # FastAPI 路由（21 个模块）+ 安全中间件 + 依赖装配
│  ├─ application/         # 用例服务、AnalysisPipeline、IM 网关与命令层
│  ├─ domain/              # 纯函数：分块/证据/快照/覆盖/规则/PromptRegistry
│  ├─ ports/               # ModelGateway / LiveCollector / Repository 等协议
│  ├─ adapters/            # 模型、数据库、文件格式、报告、采集、OCR、飞书渠道
│  │  └─ db/alembic/versions/   # 0001–0015 数据库迁移
│  ├─ web/templates/       # 25 个 Jinja2 模板（含分析/对比/分享/场次页面）
│  ├─ config.py            # 环境变量配置与安全默认值
│  └─ __main__.py          # python -m liveinsight 入口
├─ tests/                  # 159 个测试文件
│  ├─ unit/                # 纯函数与适配器单测
│  ├─ integration/         # API / 服务 / 数据库 / Web 集成测试
│  ├─ contract/            # 模型契约、提示词注册表、Judge 金标测试
│  ├─ e2e/                 # 真实子进程 + 系统 Edge 的端到端测试
│  └─ fixtures/            # Fake 模型响应与黄金失败场景夹具
├─ prompts/                # 版本化提示词（v1–v18 等）+ registry.yaml
├─ specs/                  # 28 份 SpecDD 增量规格（需求编号/验收标准/决策）
├─ docs/                   # 十阶段研发文档、评估报告、部署文档、截图
│  └─ screenshots/         # README 引用的 6 张界面截图
├─ scripts/                # 一键演示、评估脚本、运维/清理脚本
├─ examples/manual/        # 9 个可直接导入的样例（含边界与错误样例）
├─ data/                   # 运行时数据目录；仅 4 个评估金标 JSON 随仓库提供
├─ pyproject.toml          # 依赖与可选组（dev / video / col）
├─ uv.lock                 # 官方 PyPI 源锁定的完整依赖图
├─ Dockerfile / docker-compose.yml / .dockerignore
├─ .env.example            # 全占位符配置模板（复制为 .env 后填写）
├─ .gitignore / LICENSE / README.md / AGENTS.md
```

代码规模（整理后副本实测）：`src/` 154 个 Python 文件约 **27,200 行**；`tests/` 159 个测试文件约 **29,400 行**；25 个 HTML 模板；`specs/` 28 份规格；`docs/` 23 个文档文件。

---

## 七、快速开始

### 7.1 环境要求

- **Python 3.12.x**（必须是 3.12，`pyproject.toml` 限定 `>=3.12,<3.13`）；
- Windows / macOS / Linux 均可，本文命令以 Windows PowerShell 为例；
- 推荐安装 [uv](https://docs.astral.sh/uv/)（快速 Python 包与虚拟环境管理器）；没有 uv 也可用标准库 `venv + pip`；
- 可选：系统安装 Microsoft Edge（供 E2E 浏览器测试与真实采集使用，也可改用 `playwright install chromium`）。

### 7.2 安装依赖

```powershell
# 方式 A：uv（推荐，自动创建 .venv 并按 uv.lock 安装）
uv sync --extra dev --extra video
#   --extra dev   ：pytest、httpx、playwright、pytest-playwright 等测试依赖
#   --extra video ：opencv-python + rapidocr-onnxruntime（录屏 OCR，体积较大；
#                    不使用视频提取功能可省略，核心功能与大部分测试不受影响）

# 方式 B：标准 pip
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev,video]"
```

> 国内网络较慢时，可给 uv/pip 配置清华镜像源；`uv.lock` 本身记录的是官方 PyPI 源，使用镜像不会改变已锁定的版本与哈希校验。

### 7.3 一键离线演示（零 API 费用）

```powershell
.\.venv\Scripts\python.exe scripts\quick_demo.py
```

该脚本会自动：在 `127.0.0.1:8768` 启动服务（FakeModel 模式、`IM_CHANNELS=none`）→ 加载 69 条构造演示评论并跑完主题分析 → 创建两个对比场次并导入 `examples/manual/comments_a.csv`、`comments_b.csv` → 打开浏览器。脚本会尝试释放 8768 端口上的旧实例。

### 7.4 手动启动与导入自己的样例

```powershell
# 直接用 Python 启动（不依赖 PowerShell 执行策略，不会修改系统设置）
.\.venv\Scripts\python.exe -m liveinsight
# 代码内置默认地址：http://127.0.0.1:8765/health
```

然后：

1. 浏览器打开 <http://127.0.0.1:8765/>，在「场次管理」新建一个场次（平台可选抖音 / 快手 / B 站，或 custom）；
2. 进入「数据与评论」，上传 `examples/manual/comments_a.csv`（也可试 `comments.xlsx`、`comments.json`，或故意上传 `comments_missing_room.csv` 看严格校验如何整文件拒绝）；
3. 进入「分析工作台」发起主题分析与问答；
4. 写操作所需的启动令牌由服务启动时自动生成；页面由服务端注入令牌，**通过浏览器页面操作无需手动复制**。直接调用写 API 时需要在请求头带 `X-Session-Token`（令牌可在启动时通过环境变量 `LITEINSIGHT_BOOT_TOKEN_FILE` 指定的文件中读取，参考 `scripts/quick_demo.py`）。

> **关于端口**：直接运行 `python -m liveinsight` 默认 **8765**；若先 `Copy-Item .env.example .env`，模板内设置的是 **8768**；Docker Compose 固定把宿主机 `127.0.0.1:8768` 映射到容器内 `8765`。可用 `--port 8770` 或环境变量 `LIVEINSIGHT_PORT` 临时改端口。

### 7.5 接入真实大模型（可选，费用自理）

```powershell
Copy-Item .env.example .env
# 用文本编辑器打开 .env，至少填写：
#   MODEL_PROVIDER=dashscope
#   MODEL_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
#   MODEL_API_KEY=sk-你的真实密钥
#   MODEL_NAME=qwen3.8-flash
```

- 不配置 `MODEL_API_KEY` 时**自动使用 FakeModelGateway**：界面、流水线、测试都能跑，但 AI 输出是 `tests/fixtures/fake_responses.json` 等位置的人工构造结果，**不代表真实模型质量**。
- 代码兼容任意 OpenAI 协议端点（含本地 Ollama / vLLM），在 `.env.example` 方案 B 中给出了示例。
- **密钥只允许写进本地 `.env`**（已被 `.gitignore` 忽略），严禁提交到仓库或写入提示词、截图、日志。

### 7.6 Docker 启动

```powershell
docker compose up -d --build
# 访问 http://127.0.0.1:8768/health
# 数据持久化在宿主机 ./data 目录；容器健康检查使用 Python 标准库，镜像内无需 curl
```

默认端口仅绑定宿主机回环地址。如需公网部署，必须同时修改端口映射、`LIVEINSIGHT_HOST=0.0.0.0` 与 `LIVEINSIGHT_ALLOW_NON_LOOPBACK=true` 三项，并先完成反向代理、HTTPS 与鉴权评估（见 [docs/deployment.md](./docs/deployment.md)）。

### 7.7 常见问题（FAQ）

**Q1：`/health` 返回里 `status` 是 `degraded`，模型 `configured=false`，是启动失败了吗？**
不是。数据库检查为 `ok`、HTTP 200 即表示服务可用；未配置真实模型时整体状态显示降级（degraded）是预期行为，此时走 FakeModel。

**Q2：启动提示端口被占用？**
用 `netstat -ano | findstr :8765`（或对应端口）找到占用进程 PID，确认是本项目旧实例后再结束；或直接换端口：`$env:LIVEINSIGHT_PORT="8770"; .\.venv\Scripts\python.exe -m liveinsight`。

**Q3：运行 `.ps1` 脚本被 PowerShell 执行策略拦截？**
无需修改系统执行策略，直接使用上文的 `python.exe -m liveinsight` 或 `python.exe scripts\quick_demo.py` 即可。

**Q4：全量测试里的 E2E 浏览器用例报 `fixture 'page' not found` 或浏览器启动失败？**
`page` 夹具来自 `pytest-playwright`（已在 `dev` 依赖组声明）；浏览器默认使用 `C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe` 的系统 Edge。非 Windows 或无 Edge 环境可执行 `playwright install chromium` 后移除 conftest 中的 `executable_path` 覆盖。

**Q5：不装 `video` 依赖组可以吗？**
可以。录屏 OCR 相关测试在缺少 `cv2` / `rapidocr` 时会跳过；主链路（导入、分析、问答、对比、报告、Web、飞书渠道）不依赖该组。

**Q6：我的评论数据会被上传到哪里？**
默认全程本地：SQLite 文件在 `./data`，视频 OCR 也在本地。只有当你主动配置真实模型 Key 并发起分析时，相关评论快照才会按所选模型服务商的接口发送；真实采集功能默认关闭。

---

## 八、测试与 AI 效果评估

### 8.1 自动化测试

测试分四层：`unit/`（单元测试，纯函数与适配器）、`integration/`（API + 服务 + 真实临时数据库）、`contract/`（模型网关契约、提示词注册表、Judge 金标）、`e2e/`（启动真实子进程 + 系统 Edge 访问页面）。

```powershell
# 在仓库根目录、已激活 .venv 的前提下：
.\.venv\Scripts\python.exe -m pytest -q
# tests/conftest.py 是会话级自动夹具，会强制 LIVEINSIGHT_FORCE_FAKE=1，
# 因此全量 pytest 始终使用 FakeModel，不依赖外部 API Key、不产生费用。
```

**最终复跑结果（2026-12-30，干净副本、Python 3.12.10、pytest 9.2.0、Windows + 系统 Edge，全程 FakeModel）**：

```text
2024 passed, 1 skipped, 5 warnings in 599.77s (0:09:59)
```

- 唯一的 `skipped` 是 `tests/unit/test_dev39_budget_note.py`：DEV-39 历史审计产物按整理策略未随仓库分发，用例按预期跳过；
- 5 条 warnings 中：2 条为 `lark_oapi` 上游 protobuf / asyncio 弃用告警，1 条为测试内部协程未 await 的 RuntimeWarning（仅测试夹具），另 2 条是整理环境沙箱禁止写 `.pytest_cache` 的缓存告警（不影响用例结果，在你自己的机器上通常不会出现）；
- 其中 5 个 Playwright E2E 用例真实启动了服务子进程并驱动系统 Edge 访问页面（含 `/health` 模型降级状态断言），不是仅收集不执行。

**干净环境复跑与依赖卫生修复（如实记录）**：整理为 GitHub 干净副本后，首次在全新虚拟环境复跑全量测试曾得到 `2015 passed, 4 failed, 5 errors, 1 skipped`。定位后确认均为「整理/环境声明」问题而非业务代码缺陷：

1. **4 个失败**：测试与评估脚本依赖 3 个评估金标文件（`data/judge_accuracy_gold.json`、`data/judge_support_gold.json`、`data/golden_questions.json`），副本最初按安全策略整体排除了 `data/`；现已将这 3 个文件连同 `golden_compare_scenarios.json` 复制进仓库，并在 `.gitignore` 中用精确取反规则放行（其余运行时数据库/产物仍忽略）。4 个文件已通过密钥、邮箱、手机号、QQ 号扫描，均为项目自建的虚构评估数据。
2. **5 个 E2E 错误**：`page` 夹具来自 `pytest-playwright`，原开发机为手动安装、未写进 `pyproject.toml`；现已在副本的 `dev` 可选组补声明 `pytest-playwright>=0.10`，与此前补声明的 `openpyxl>=3.1`（Excel 导入适配器的必需依赖）一起，保证「按 README 全新安装」即可复现测试。

> 这两个问题本身也是一次有价值的工程实践：**「在我电脑上能跑」不等于干净环境可复现**；依赖必须显式声明，测试所需资产必须随仓库分发或提供生成方式。

### 8.2 AI 效果评估体系

项目没有用「我觉得效果不错」来描述 AI 质量，而是建立了独立于调优数据的评估集与预登记门禁（评估方案见 [docs/09-evaluation-report.md](./docs/09-evaluation-report.md)，规格见 `specs/dev-39-*.md`）：

- **黄金题集**：`data/golden_questions.json` 100 题，覆盖核心、边界、历史失败与过度推断（Overclaim，把询问/猜测写成确定结论）案例；
- **两把 LLM 评审尺（Judge）**：`judge_support v1`（引用支持度）与 `judge_accuracy v6`（准确性，区分 A 类可证实事实与 B 类意图/疑问），评审温度固定 0.0；
- **配对 A/B 评估**：同一题集、同一快照、同一模型、同一 Judge 比较新旧提示词，避免样本不对齐；评估脚本支持 checkpoint 断点续跑以控制成本。

**已留档的真实结果（模拟数据，非线上效果）**：

| 时间 / 轮次 | 关键结果 | 局限与诚实披露 |
|---|---|---|
| 2026-12-19 DEV-39 门禁与 v18 放行 | Judge 校准：准确性 21/22 = 95.45%、支持率 18/20 = 90%，过度推断召回 7/7 与 8/8 均 100%；v18 干净全量 20 题：严格支持率 20/20 = 100%、准确性 20/20 = 100%、过度推断 0、非法引用 0；成本 prompt 占比 22.12%（门禁 ≤30%）。据此把 `qa_map/qa_reduce` 切换为 active v18，旧 v8 转 deprecated | 同一轮中 v18 小样本准确性门禁 **G3 曾失败（16/18）**，过程与根因（Judge 口径 + 模板变量注释导致数据重复注入、token 翻倍）在报告 §14.3/§14.4 完整保留；修复 Judge 口径并补全量复验后才通过，门禁没有被事后降低 |
| 2026-12-21 新旧 V1.0 配对复测（§15–§16） | 184 次真实调用、共 680,367 tokens；任务完成、Schema、引用合法性、支持率、准确性、过度推断、边界案例全部通过；主题分析 tokens **-66.2%**、耗时 **-24.5%**；历史 full20 准确性 95%→100%、过度推断 1→0 | 新鲜短快照 QA 端到端**中位延迟比 1.253，略高于预登记容差 1.25（差约 0.003）**，严格口径下**不宣称延迟达标**（均值与 P95 新候选更优，旧版含 1 例 207 秒异常）；QA 生成 tokens +5.7%，不能把主题成本下降外推到 QA；12 条人工盲审包仍为 `pending_independent_human_review`，**不得视为已通过人工抽检**；旧版 full20 原始生成产物缺失，旧指标为保守下界；全部基于模拟评论，不代表真实直播效果 |

**复现评估的成本提醒**：普通 `pytest` 全程 Fake、零费用；`scripts/eval_*.py` 真实评估脚本会调用付费模型，运行前需自行准备 API Key、估算 token 预算并获得批准，建议优先使用低成本模型并安排在平台折扣时段。

---

## 九、关键技术难点与决策

1. **把「AI 不可信」做成可执行的证据工程**。难点是模型会自然地补全看似合理的细节；方案是快照冻结 + 确定性证据编号 + Map/Reduce 两层键校验 + 语义匹配规则 + 程序化覆盖声明，让「无证据结论」无法伪装成有效结论。截图 2.4 中的红色「非法引用」就是真实拦截结果（Fake 夹具故意构造了越界键）。

2. **严格区分概率任务与确定性任务**。分块、时间过滤、去重、统计、引用校验、鉴权、删除级联全部由程序完成；LLM 只做主题归纳与回答组织。这样即使模型输出波动，数据边界、安全与审计数字仍然可靠，也让测试可以完全离线、确定性地运行。

3. **用评估体系而不是感觉驱动 Prompt 迭代**。提示词全部版本化、注册表校验、历史只读；每次修改走「金标校准 → 预登记门禁 → 配对回归 → 才切 active」。DEV-39 中门禁真实拦下过未达标候选（G3 失败、重复注入导致成本翻倍），所有失败数据与预算用量（8,925,886 tokens）都如实留档，没有通过删测试、降阈值或挑选样本来掩盖问题。

4. **长上下文的 Map-Reduce 工程细节**。评论按时间升序连续切分、块间不重叠；Map 只能访问本块；Reduce 只合并摘要与证据键、不能发明原文；块级失败状态按真实模型调用结果落库，任一块失败则整 run 失败，避免用户把残缺主题当成完整复盘。同时通过移除冗余字段、数组化 JSON、截断 selection_keys、复用 httpx 连接池等手段显著降低 Prompt 体积（优化前后的同口径对比见报告第十二章）。

5. **一套业务逻辑，多种接入与适配器**。Web、终端、飞书三端共用命令层与应用服务；模型 Fake/Real 双网关、采集 Fake/Playwright 双实现、CSV/XLSX/JSON 三格式分派器、本地 OCR 与视频抽帧全部走端口协议，新增平台或渠道不需要重写分析与证据逻辑。

6. **安全默认值与干净环境可复现**。默认回环绑定、内存令牌、API Key 三段哈希、飞书 fail-closed 白名单、脱敏日志、启动就绪检查；在把项目整理为公开作品集的过程中，用全新虚拟环境真实复跑测试，抓出并补齐了 `openpyxl`、`pytest-playwright` 两个未声明依赖与缺失的测试金标资产，而不是直接把开发机环境一起打包。

### 代码导览（建议面试官阅读的 8 个文件）

| 想看的能力 | 文件 |
|---|---|
| 证据键与引用校验纯函数 | [src/liveinsight/domain/evidence.py](./src/liveinsight/domain/evidence.py) |
| 连续时间分块规则 | [src/liveinsight/domain/chunking.py](./src/liveinsight/domain/chunking.py) |
| Map-Reduce 流水线编排 | [src/liveinsight/application/analysis_pipeline.py](./src/liveinsight/application/analysis_pipeline.py) |
| 提示词注册表与完整性校验 | [src/liveinsight/domain/prompt_registry.py](./src/liveinsight/domain/prompt_registry.py)、[src/liveinsight/adapters/prompt_loader.py](./src/liveinsight/adapters/prompt_loader.py) |
| 写操作鉴权中间件 | [src/liveinsight/api/middleware.py](./src/liveinsight/api/middleware.py) |
| 快照确定性与完整性 | [src/liveinsight/domain/snapshot.py](./src/liveinsight/domain/snapshot.py) |
| 评估报告（含失败与局限） | [docs/09-evaluation-report.md](./docs/09-evaluation-report.md) |
| SpecDD 规格与决策记录 | [specs/](./specs/)、[docs/decision-log.md](./docs/decision-log.md) |

---

## 十、安全与隐私设计

- **本地优先**：数据库、上传文件、备份、日志默认全部落在项目工作区 `data/`、`backup/` 内，不写系统盘其他位置；备份脚本默认 dry-run（只生成候选清单），执行前强制在线备份并校验完整性。
- **密钥管理**：真实密钥只存在于本地 `.env`（gitignore 忽略）；日志对 API Key、昵称、评论原文、令牌做脱敏；提示词文件禁止包含密钥、连接串与真实业务数据。
- **写操作鉴权**：启动令牌仅存内存、重启失效，使用 `secrets` 密码学安全随机源生成、`hmac.compare_digest` 恒定时间比较；非令牌写请求返回 403。对外 API 另支持可吊销的 API Key 与速率限制。
- **跨域与网络**：CORS 默认仅允许回环来源；服务默认拒绝非回环绑定；E2E 健康检查绕过系统代理避免代理干扰。
- **删除安全**：场次删除采用「先预览计数 → 显式 `confirm=true` → 单事务按外键叶子到根清理 → 事务提交后删文件」两阶段流程；删除审计永久保留，文件残留记录到审计字段。
- **分享最小化**：每个场次同一时间仅一个有效只读 share token，无效 token 统一 404，分享页不暴露任何写入口。
- **隐私边界**：仓库不包含真实用户昵称与评论；演示数据为虚构构造，作者以稳定匿名代称展示。数据覆盖范围、采集空档与抽样边界必须在报告中声明，禁止把抽样结果表述为「直播间完整历史」。

---

## 十一、资料来源与贡献声明

- **个人贡献**：作者 Qinjinghui 负责产品定位、用户痛点分析、PRD 与 SpecDD 规格、交互与信息架构、技术选型、评估口径与预登记门禁、测试验收与最终决策。
- **AI 辅助**：代码、测试与文档在 **Trae AI 编程助手**辅助下生成与重构；所有改动均由作者审查、在本地实际运行测试与功能验证，作者对最终代码与数据真实性负责。
- **开源组件**：项目依赖 FastAPI、Pydantic、SQLAlchemy、Alembic、Jinja2、lark-oapi、Playwright、OpenCV、RapidOCR、reportlab、python-pptx 等开源软件（完整版本与许可见 `pyproject.toml` / `uv.lock` 及各项目官方协议）。
- **未纳入仓库的资料**：原工作区中的第三方网课源码与课件、版权不明的约 156MB「评论模拟数据」、网课 PDF、损坏的旧嵌套项目副本、真实 `.env` 与含真实直播房间信息的开发数据库，**均未复制、未提交**；仓库内 `examples/` 与 `data/*.json` 金标均为本项目自建的虚构 / 构造数据。
- 项目中出现的 B 站公开房间号（如测试夹具使用的 `22637261`）仅作为格式合法的测试数据，不代表与该直播间存在关联或数据采集关系。

---

## 十二、后续迭代计划

**待作者完成的验证类事项（不虚构进度）**：

1. 独立人工盲审：完成 12 条人工评审包并回填结论；
2. QA 延迟同机同网络扩大样本复测，确认中位延迟比是否稳定落在门禁内；
3. 上线前用 qwen3.7-plus 做一次最终质量基线复测（会产生费用，需先批预算）；
4. 真实 Playwright 采集的平台合规评估与真机验证（抖音需有头浏览器）；
5. 在线 Demo 部署（建议小规格云主机 + 反向代理 + HTTPS + 严格令牌/API Key）、演示视频与飞书知识库材料。

**候选工程增强（见 PRD P1/P2）**：实时雷达增强、录屏提取准确率优化、历史孤儿数据治理收口、评估脚本旧 full20 产物归档补齐、可选 PostgreSQL 适配验证。

**明确不纳入近期范围**：多租户与完整权限体系、实时直播流分析、未经合规确认的平台数据采集商业化。

---

## 十三、发布前待补充（作者填写）

以下信息在整理时**有意留空**，因为尚未真实发生，不能编造。公开发布前请作者补充：

- [ ] 真实 GitHub 仓库地址（当前 `README` 内的克隆说明待替换为 `https://github.com/<用户名>/liveinsight.git`）；
- [ ] 在线体验地址（若完成部署）；
- [ ] 演示视频链接（若已录制）；
- [ ] 飞书知识库 / 项目说明文档链接（若有）；
- [ ] 联系方式或个人主页（建议使用 GitHub 账号邮箱隐私设置，避免暴露私人 QQ 邮箱）。

---

## 十四、开源许可

本项目基于 [MIT License](./LICENSE) 开源，`Copyright (c) 2026 Qinjinghui`。你可以自由使用、修改与分发，但需保留原始版权与许可声明。

> 许可证仅覆盖本仓库原创代码与文档；第三方依赖遵循其各自的开源许可证，仓库不包含任何未经授权的课程源码或专有素材。
