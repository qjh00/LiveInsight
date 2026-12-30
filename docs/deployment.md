# LiveInsight 部署文档

> 对应 `AGENTS.md` 标准研发流程第十阶段项目交付部署。
> 更新时间：2026-12-07（DEV-22）

## 一、环境依赖

### 1.1 硬件要求

| 项目 | 最低 | 推荐 |
|---|---|---|
| CPU | 2 核 | 4 核 |
| 内存 | 2 GB | 4 GB |
| 磁盘 | 1 GB | 5 GB（报告缓存 + 日志）|
| 网络 | 可选（真实模型需能访问 DashScope API）| — |

### 1.2 软件要求

| 项目 | 版本 | 说明 |
|---|---|---|
| Python | 3.12+ | `uv sync` 会自动管理 venv |
| OS | Windows 11 / macOS 14+ / Linux（主流发行版）| 开发在 Windows，核心逻辑跨平台 |
| 可选：Edge/Chromium | 系统已装即可 | pytest-playwright 浏览器测试用 |

### 1.3 Python 依赖

```toml
# pyproject.toml（核心）
fastapi>=0.115
uvicorn>=0.32
pydantic>=2.9
pydantic-settings>=2.5
httpx>=0.27
aiosqlite>=0.20
sqlalchemy>=2.0
alembic>=1.13
```

```powershell
# 安装（开发环境）
uv sync --extra dev
# 或
pip install -e ".[dev]"
```

---

## 二、模型服务

### 2.1 两条路径

| 路径 | 何时用 | 说明 |
|---|---|---|
| **FakeModelGateway** | 未配 API Key / pytest 强制 | 离线 fixture JSON，零成本零不稳定 |
| **RealModelGateway** | 配了 API Key | httpx 调真实 LLM |

切换条件（`app.py` gw 创建逻辑，优先级从高到低）：

```
1. LIVEINSIGHT_FORCE_FAKE=1        → 强制 Fake（pytest 自动设）
2. Settings.model_api_key 有值      → Real（MODEL_API_KEY alias）
3. os.environ["DASHSCOPE_API_KEY"] 有值 → Real（fallback）
4. 以上都没有                       → Fake
```

### 2.2 推荐配置

| 模型 | 定位 | 适用场景 |
|---|---|---|
| **qwen3.7-plus** | 质量优先首选 | 主题归纳 / 引用提取 / QA 回答 |
| **qwen3.8-flash** | 速度/成本对照 | 快速验证 / 低成本跑通流程 |

### 2.3 API Key 获取

1. 登录 [阿里云百炼控制台](https://bailian.console.aliyun.com/)
2. 开通 DashScope 服务（新用户有免费额度）
3. 在 API Key 管理页创建 API Key（格式：`sk-xxx...xxx`）
4. **复制到 `.env` 文件或 `DASHSCOPE_API_KEY` 环境变量**

### 2.4 调用成本估算

| 操作 | qwen3.7-plus 估算 | qwen3.8-flash 估算 |
|---|---|---|
| 单次 demo 分析（5k 评论 → 5 Map + 1 Reduce）| ￥0.03-0.05 | ￥0.006-0.010 |
| 100 次全流程 | ￥3-5 | ￥0.6-1 |
| pytest 全量回归（FORCE_FAKE=1，不花一分钱）| ￥0 | ￥0 |

> MVP 阶段 pytest 永远强制 Fake，真实模型调用仅在手动启动 liveinsight 时发生——成本完全可控。

---

## 三、数据库

### 3.1 选型

SQLite（aiosqlite 异步驱动）。**MVP 单用户场景够用**，零运维。

### 3.2 初始化

```powershell
# 首次启动自动创建 data/liveinsight.db + Alembic migration
.\.venv\Scripts\python.exe -m liveinsight
# → 日志：[LIVEINSIGHT INIT] Database initialized
```

### 3.3 目录与备份

| 路径 | 说明 |
|---|---|
| `data/liveinsight.db` | 主库（SQLite 文件）|
| `backup/` | 唯一备份位置（相对项目根，不写 C 盘）|
| `data/logs/` | 运行日志 |
| `data/reports/` | 导出的 HTML/Markdown 报告 |

### 3.4 清空（开发用）

```powershell
Remove-Item data/liveinsight.db* -Force
# 下次启动自动重建
```

---

## 四、环境变量

完整清单（参考 `.env.example`）：

| 变量 | 默认 | 必填 | 说明 |
|---|---|---|---|
| `LIVEINSIGHT_HOST` | `127.0.0.1` | 否 | 监听地址 |
| `LIVEINSIGHT_PORT` | `8765` | 否 | 监听端口 |
| `LIVEINSIGHT_DATA_DIR` | `data` | 否 | 数据目录（相对项目根）|
| `LIVEINSIGHT_BACKUP_DIR` | `backup` | 否 | 备份目录 |
| `LIVEINSIGHT_LOG_LEVEL` | `INFO` | 否 | DEBUG / INFO / WARNING |
| `LIVEINSIGHT_ENV` | `dev` | 否 | dev / test / prod |
| `MODEL_PROVIDER` | `dashscope` | 否 | fake 时忽略 |
| `MODEL_BASE_URL` | DashScope 兼容 | 否 | fake 时忽略 |
| `MODEL_API_KEY` | （空→Fake）| 真实模型必填 | Pydantic SecretStr |
| `DASHSCOPE_API_KEY` | （fallback）| 否 | 百炼 SDK 标准名 |
| `MODEL_NAME` | `qwen3.7-plus` | 否 | fake 时忽略 |
| `MODEL_TEMPERATURE` | `0.0` | 否 | **固定 0.0** 保证可复现 |
| `MODEL_TIMEOUT` | `60` | 否 | 秒 |
| `LIVEINSIGHT_FORCE_FAKE` | `0` | 否 | `1` 强制 Fake（pytest 自动设）|
| `LITEINSIGHT_BOOT_TOKEN_FILE` | （自动生成）| 否 | 跨进程令牌传递（内部用）|

---

## 五、安全配置

### 5.1 必须做

| 项 | 怎么做 |
|---|---|
| **API Key 不进仓库** | `.env` 加 `.gitignore`；Settings 用 SecretStr |
| **生产环境 host 改 `0.0.0.0`** | 反向代理前需认证 |
| **生产环境改端口** | 别用默认 8765 |
| **安全中间件** | SecurityMiddleware 已启用：boot_token + origin 校验 |

### 5.2 默认安全（已实现）

| 层 | 设计 |
|---|---|
| 提示词 | PromptRegistry + 变量白名单 + sha256 |
| 模型错误 | 8 类确定性分类（不依赖 LLM 判断）|
| Jinja2 | autoescape=True + 禁用 `\| safe` |
| 诊断脱敏 | 4 组 ALLOWED_*_FIELDS 白名单 |
| 日志 redact | `sk-xxx` / API Key / Authorization header 自动 mask |
| 删除两阶段 | confirm=true 才真删 + 审计 |

### 5.3 不建议生产直接裸奔

LiveInsight MVP 是**内部工具 / 教学项目**，无认证系统。如果公网部署：

1. 前面加 Nginx / Caddy 反向代理
2. 反向代理层加 HTTP Basic Auth 或 API Key 认证
3. 限制内网访问（只监听 `0.0.0.0:8765` 但防火墙只允许白名单 IP）

---

## 六、部署步骤

### 6.1 本地开发（最常见）

```powershell
# 1. 安装
uv sync --extra dev

# 2. 配置（可选，不配走 Fake）
Copy-Item .env.example .env
# 编辑 .env 填 API Key（DASHSCOPE_API_KEY 也支持）

# 3. 启动
.\.venv\Scripts\python.exe -m liveinsight

# 4. 验证健康检查
Invoke-WebRequest http://127.0.0.1:8765/health | Select-Object -ExpandProperty Content
```

### 6.2 快速验证（FakeModel，零依赖）

```powershell
.\.venv\Scripts\python.exe -m liveinsight
# 另一终端：
Invoke-RestMethod -Uri http://127.0.0.1:8765/api/v1/demo/load -Method Post -Headers @{}
Invoke-RestMethod -Uri http://127.0.0.1:8765/api/v1/analyses/theme -Method Post -Body '{"session_id":"ses_xxx"}' -Headers @{}
# → 成功返回（用 FakeModel 输出）
```

### 6.3 干净环境复现验证

> **结论**：**无法做完整干净环境复现**（当前会话环境已有 venv + 依赖安装）。以下为标准步骤，你可以在另一台机器 / 新 venv 里执行验证。

```powershell
# === 干净环境标准步骤 ===

# 1. 克隆（假设项目已在 GitHub）
git clone <repo_url> LiveInsight
cd LiveInsight

# 2. 装 uv（如果没装）
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"

# 3. 同步依赖（会自动创建 venv + 装所有依赖）
uv sync --extra dev
# 或：.\.venv\Scripts\pip.exe install -e ".[dev]"

# 4. 跑全量回归（FORCE_FAKE=1 自动生效，不需要 API Key）
uv run pytest tests/ --ignore=tests/e2e/test_playwright.py -q
# → 预期：796 passed

# 5. 启动（FakeModel 路径，零配置）
uv run python -m liveinsight

# 6. 健康检查
Invoke-RestMethod http://127.0.0.1:8765/health
# → 预期：{"status":"ok","model":{"configured":false,"fake":true},...}

# 7. 可选：接真实模型
Copy-Item .env.example .env
# 编辑填 MODEL_API_KEY / DASHSCOPE_API_KEY
uv run python -m liveinsight
# → 预期日志：[LIVEINSIGHT INIT] 模型网关: RealModelConfig(...)
```

**无法在当前会话内做干净验证的原因**：

| 限制 | 说明 |
|---|---|
| venv 已创建 | 当前 `.venv` 是在项目目录里，删了重建相当于"干净环境"但依赖下载需要网络 |
| 沙箱限制 | 工作区 venv 路径可能被沙箱保护 |
| 项目未上传 GitHub | clone 步骤无法验证 |
| 需要真实机器 | Playwright 浏览器测试需要系统 Edge/Chromium |

**建议验证方式**：你在自己的另一台机器 / WSL / Docker 里，按上面 7 步执行。任何一步失败都说明文档或代码有问题——欢迎反馈。

---

## 七、故障排查

### 7.1 启动失败

| 现象 | 可能原因 | 排查 |
|---|---|---|
| `ModuleNotFoundError` | 没 `uv sync` | `uv sync --extra dev` |
| `Address already in use` | 8765 端口被占 | `.\.venv\Scripts\python.exe -m liveinsight --port 8766` |
| `SecretStr` 相关报错 | Python 版本过低 | 需 3.12+ |
| 日志打印 `REAL Model API Key ...` | 你设了 MODEL_API_KEY 但可能格式问题 | 检查 `.env` 格式（等号两边不加空格）|

### 7.2 分析功能失败

| 现象 | 可能原因 | 排查 |
|---|---|---|
| `model.configured=false` | 没配 API Key（正常，Fake 模式）| 看 `/health` |
| `Pipeline FAILED + error_kind=UNKNOWN` | fixture 文件缺失 | 检查 `tests/fixtures/fake_responses.json` 是否存在 |
| `Pipeline FAILED + error_kind=TIMEOUT` | RealModel 网络超时 | 检查 `MODEL_TIMEOUT` 值；可能需要增加 |
| `Pipeline FAILED + error_kind=AUTH_ERROR` | RealModel API Key 错 | 复制 DashScope 控制台新 Key |
| `Pipeline FAILED + error_kind=CONTRACT_ERROR` | LLM 输出 schema 不匹配 | FakeModel 场景：fixture JSON 格式错；RealModel 场景：LLM 没按 JSON 输出（加 `response_format` 或 Prompt 里强化）|
| 空范围不分析 | 正常行为 | 空评论集 → 跳过模型调用 → 返回 FAILED + RANGE_EMPTY |
| 评论超 5000 条被拒绝 | 正常行为 | 设计约束（PRD NFR-PERF-002）|

### 7.3 数据库问题

| 现象 | 排查 |
|---|---|
| `database is locked` | 上一个 liveinsight 没完全退出 → 检查 `Get-Process python` 并 stop |
| Alembic migration 冲突 | `Remove-Item data/liveinsight.db* -Force` 重建 |
| 数据目录权限 | 检查 `LIVEINSIGHT_DATA_DIR` 指向的目录是否有写权限 |

### 7.4 pytest 偶发失败

| 现象 | 排查 |
|---|---|
| `test_重复加载跨批dedup_插入为0` 偶发 assert 24==0 | SQLite OR IGNORE 竞态 → 重新跑一次（偶发 flaky，非代码 bug）|
| TestClient 打印 `RealModelConfig` | pytest 环境读到系统 `DASHSCOPE_API_KEY`？**conftest.py 的 FORCE_FAKE fixture 应该覆盖** → 如果还出现，检查 fixture scope |

---

## 八、资源成本估算

| 项 | FakeModel 模式 | RealModel 模式（qwen3.7-plus）|
|---|---|---|
| 启动时间 | ~2 秒 | ~2 秒（API Key 只在调用时用）|
| 单次分析（5k 评论）| 20ms | 10-30 秒（5 Map + 1 Reduce 串行）|
| 单次分析成本 | ￥0 | ￥0.03-0.05 |
| pytest 全量回归 | 28 秒 / ￥0 | 不花（FORCE_FAKE=1）|
| 存储（数据+日志+报告，每月）| ~100 MB | ~100 MB（报告一样大）|

---

## 九、监控（MVP 最简）

| 手段 | 怎么做 |
|---|---|
| 健康检查 | `GET /health`（应用 / DB / 模型配置 三部分）|
| 运行记录 | `GET /api/v1/runs` 列表 + `/runs/{id}/diagnostic` 脱敏详情 |
| 日志文件 | `data/logs/`（`LIVEINSIGHT_LOG_LEVEL=DEBUG` 开详细）|
| 报告落盘 | `data/reports/` 每次成功导出自动保存 |

> MVP 无 Prometheus / Grafana 等监控栈。生产环境可后续接入。

---

## 十、发布验证与回滚步骤（材料已备，未执行发布）

> 状态：仅准备材料，未执行发布。git 提交/打标签/发布均待产品负责人授权（decision-log V1.0-R2-4），授权前不执行。
> **当前候选版（2026-12-19，DEV-37 + PERF-OPT）结论：未通过 AI Evals 准确性门禁，禁止执行发布；需返回增量开发修复/复测并更新本节结论。**

### 10.1 发布前验证清单（版本候选核验，全部通过才可提交发布）

| # | 验证项 | 命令/方式 | 通过标准 |
|---|---|---|---|
| 1 | 全量回归（双命令等效，串行执行） | `uv run pytest` → `uv run python -m pytest` | 均 N passed 零 failed；当前候选版最近全量证据 **1841 passed / 2 warnings / 0 failed / 0 skipped**（2026-12-21 DEV-44 后，`backup/dev44_full_pytest.txt`；DEV-43 QA 修复后 1835 为历史口径；1500 为 DEV-37 口径，不得沿用） |
| 2 | 提示词契约门禁 | `uv run pytest tests/contract` | 全绿（注册表 SHA-256 / 变量白名单一致） |
| 3 | 一键演示走查 | `scripts/demo_check.ps1` | 全流程绿（/health→demo 加载→幂等零插入→自动关服务） |
| 4 | 健康检查 | 启动后 `GET /health` | status=ok，model/database 可读不泄密 |
| 5 | 安全清单 | `docs/security-checklist.md` 复核 | 无未处理高危项 |
| 6 | 评估基线复核 | `docs/09-evaluation-report.md` | 基线数字有真实产出文件佐证；**最新一轮 AI Evals 判定通过且无阻断回归**（2026-12-21 §15 语义质量通过、无质量回归；短快照 QA 延迟比 1.314 超 1.25 容差待复测；当前整体交付仍因 QA-43-02 未满足，见 §14.4） |
| 7 | 密钥与数据边界 | `git status` + `.gitignore` | `.env`/`data/`/`backup/` 不入库；无密钥进源码 |
| 8 | 增量规格与文档同步 | `specs/dev-37-*.md`、`docs/progress.md`、`docs/decision-log.md` | 验收状态与实际一致；未通过检查前不得把候选版标记为可发布 |

### 10.2 发布步骤（授权后执行，顺序固定）

1. 双命令全量回归串行复跑（以最新代码为准）。
2. `git add` 限定清单（不含 `评论模拟数据/`、PDF、`data/`、`.env`）→ `git commit`（信息含 DEV 编号）。
3. 打版本候选标签（如 `v1.0-rc1`）。
4. 更新 `docs/progress.md` 交付状态并通知产品负责人验收。

### 10.3 回滚步骤（按影响面从小到大）

| 层级 | 场景 | 回滚动作 | 验证 |
|---|---|---|---|
| 提示词 | 回答质量劣化 | 只改 `prompts/registry.yaml` 指针回滚到已验证版本（文件只读，不原地修改） | `uv run pytest tests/contract` + 黄金问题集抽测 |
| AI 管线 | PERF-OPT 准确性回归/证据裁剪 | 仅回退 `domain/prompt_assembler.py`、`application/analysis_pipeline.py`、`adapters/model_real.py` 到旧版本（不影响 DEV-37 UI/路由）；同步重跑配对 AI Evals | 配对 AI Evals 门禁通过 + 全量 pytest 绿 |
| 代码 | 功能/安全缺陷 | `git revert <commit>`（或 checkout 上一版本候选标签） | 双命令全量回归全绿 |
| 数据库 | 迁移引发异常 | 停服 → 恢复 `backup/` 对应备份（或 Alembic downgrade 目标版本）→ 启动自检 | 启动迁移校验通过 + `/health` ok |

> 数据库有破坏性迁移前必须先在 `backup/` 留存数据文件副本（备份只写工作区，不写 C 盘）。

### 10.4 本轮候选版（2026-12-19）发布验证与回滚补充

- **发布验证结论**：当前候选版包含 DEV-37（QA 自动化通过，1500 passed）与 PERF-OPT（AI Evals 不通过）；按 `docs/09-evaluation-report.md` 第十二章预登记门禁，**不具备版本交付条件，不标记可发布**，不执行提交/推送/部署。
- **返回阶段**：返回阶段 7（增量开发）修复 AI 准确性回归、`selection_keys` 截断与 Prompt 措辞冲突、Reduce 15 key 证据裁剪风险及“询问→断言”过度推断；随后重跑阶段 8 回归与阶段 9 AI Evals 复验，再回交付检查。
- **发布前验证（授权且复验通过后）**：双命令全量 `pytest` 零失败；提示词契约测试全绿；配对 AI Evals 达到预登记门禁（尤其是 accuracy 门禁与边界用例）；`/health` 检查；真实浏览器/真实模型按 `docs/指引手册.md` 走查 R-01~R-11 与 A-37-36；`git status` 确认 `.env`/`data/`/`backup/` 不入库。
- **回滚准备**：发布前在 `backup/` 留存 SQLite 数据副本与当前候选版本标签；若上线后发现 AI 质量或路由异常，按 §10.3 先回滚 AI 管线三文件或提示词指针，再回退代码提交/版本标签，最后按需恢复数据库备份；每次回滚后必须重跑对应测试与 AI Evals 门禁并留档。
- **实际用户价值**：当前无真实用户上线数据，标记为**待验证**；需发布后在真实直播 CSV 与真实用户场景中验证问题定位效率、引用可信度与使用留存，不以模拟数据评估替代真实价值结论。

## 十一、IM 渠道接入（DEV-29）

### 11.1 渠道配置（IM_CHANNELS）

渠道插件边界：飞书与终端是两个可插拔渠道，共用同一网关（IMGateway）与命令层（CommandRouter）。

| 配置 | 说明 |
|---|---|
| `IM_CHANNELS` | 逗号分隔启用渠道：`lark`（默认）/ `terminal` / `none`；未列出的渠道完全不装配（不读凭证、不起线程） |
| `LARK_APP_ID` / `LARK_APP_SECRET` | 飞书自建应用凭证（缺凭证 fail-closed 只降级 IM，Web 不受影响） |
| `LARK_ALLOWED_USERS` | 飞书白名单（open_id 逗号分隔，空=拒绝一切，fail-closed）；终端渠道固定身份不过此白名单 |

飞书平台操作（自建应用/机器人能力/事件订阅）见 `platforms/` 操作指南（S2 已落位）。

### 11.2 五命令与任务 API

- 飞书/终端统一五命令：`/help` `/sessions` `/analyze <场次/别名> [时间范围]` `/ask <场次/别名> <问题>` `/task <任务号>`。
- 任务 API：`POST /api/v1/tasks`（提交 theme/qa，写令牌 X-Session-Token）、`GET /api/v1/tasks/{task_id}`（查询免令牌）。
- 场次别名：`PATCH /api/v1/sessions/{id}` `{"alias": "..."}`（`null` 清空）；IM 与 API 引用处别名/编号等价，落库永远真实 session_id。

### 11.3 运行观测（每任务四条流水）

`data/logs/` 脱敏日志中 `liveinsight.task` 流水：`task_submitted → task_started → task_finished → task_replied|task_reply_failed|task_reply_skipped`（HTTP 直提无回复位置记 skipped）。运行记录（runs 表）含 `model_id`（真实模型名 / `fake`）与 map/merge 两套提示词版本 + SHA——**真实与模拟运行可从记录区分**；`run_chunks.attempts` 为每块真实模型调用次数。排障：按 task_id 过滤流水即可还原一次任务全程。

## 十二、扩展指引（新增场景改哪里）

| 场景 | 改动点 | 不用动 |
|---|---|---|
| 新增 IM 渠道（企微/钉钉） | 新写渠道适配器（`normalize` + `send_text`）→ `registry.CHANNEL_REGISTRY` 登记 → `IM_CHANNELS` 加名 | 网关/命令层/任务服务/业务层零改动 |
| 新增业务命令 | `application/im_commands.py` 加 handler + `task_service.py` 加任务 kind（需要 API 再加 `routes_tasks`） | 渠道适配器与注册表 |
| 多人/权限 | `IMGateway` 白名单升级为身份体系（PRD P2）；`channel_tasks.user_id` 已留位 | 去重与回复位置机制 |
| 长期在线托管 | 进程守护 + 密钥管理升级；日志轮转、任务恢复（`recover_stale_runs`）、飞书长连接重连已具备 | 业务层 |

## 十三、DEV-38 AI 质量修复复验状态与发布/回滚（2026-12-19）

- **当前状态**：未提交、未发布、未部署。DEV-38 新增 `runs.prompt_assembled_sha256` / `merge_prompt_assembled_sha256`（Alembic 0013）与 `prompt_info` 拼装指纹，但真实复验 G2 支持率门禁失败（全量 20 题 strict 16/20=80% < 85%），按规格保持旧 active `qa_map/qa_reduce v8`、`theme_map/theme_merge v5`；新 Prompt v9–v14、theme_map v6、judge_accuracy v1–v3 均为 experimental，不启用。
- **发布前检查（若后续复验通过）**：切换 `prompts/registry.yaml` active 指针前完成注册表结构/模板契约/金标回归与全部门禁；执行 `alembic upgrade head` 应用 0013（仅新增 nullable 列，向后兼容；历史 run 两列为 NULL）；确认运行记录 prompt_info 与 `runs` 新列回填拼装后 SHA-256；保留旧 Prompt 文件用于回滚。
- **回滚**：只改 `prompts/registry.yaml` active 指针回 v8/v5（不需改业务代码）；如需回退数据库可 `alembic downgrade 0012_api_keys`（会删除两列 nullable 数据；删除前先 `backup/` 备份 SQLite 文件，不向 C 盘写备份）；回退代码后仍保持旧提示词指针。
- **发布验证/用户价值**：尚未发布，无线上数据；实际用户价值待验证。评估结果与复验证据见 `docs/09-evaluation-report.md` 第十三章与 `backup/dev-38-20261219/`。

### DEV-39 状态更新（2026-12-19，最终）
- 仍**未提交/未发布/未部署**。已按预登记规则切换 active：`qa_map v18`、`qa_reduce v18`（`qa_map/qa_reduce v8` 转 deprecated）；`theme_map/theme_merge v5` 保持 active；新增 `judge_support v1`、`judge_accuracy v4–v6`、`qa_map/qa_reduce v15–v18`，其中 Judge 为评估专用；无数据库迁移变更。
- 最终复验：G0–G5 全部通过（v6 校准 21/22=95.45%；v18 小样本 support 18/18 full、accuracy 18/18 correct；干净全量 20 题 support 20/20 full、accuracy 20/20 correct、overclaim 0、非法引用 0；全量 prompt tokens 2,401,983 vs 旧 10,857,806=22.12%）；实际用量 8,925,886 tokens（批准约 900 万内，剩余 74,114）。详见 `docs/09-evaluation-report.md` 第十四章与 `specs/dev-39-judge-alignment-and-v15.md` §8。
- 发布前：确认并完成产品负责人发布/提交授权；真实链路走查注意模型费用；无需额外迁移；回滚只需把 registry 指针改回 `qa_map/qa_reduce v8`（旧文件只读保留），备份与 SQLite 备份只放工作区 `backup/`。

## 十四、DEV-40～DEV-42 候选发布验证与回滚（2026-12-20）

> 当前状态：**未提交、未推送、未部署**。DEV-42 只改页面/采集地址/运维清理脚本与文档，不改 AI（提示词/模型/算法）、不新增迁移；AI Evals 同源核验通过。**发布/提交/推送/部署需产品负责人明确授权，本阶段不执行。**

### 14.1 交付检查结论

- 独立 QA 对照 A-42-01～36 逐项通过；发现并修复 1 项阻断项 Q-42-01（`PATCH {"platform": ...}` 越范围落库，仓储白名单移除 `platform`、仅保留 `room_id` 并补回归用例）。修复后定向 81 passed、全量 **1785 passed / 2 warnings / 0 失败**（`backup/qa-dev42/full_tests_after_fix.txt`）。
- T7 白名单清理已按授权执行（24 场），备份/审计/报告齐全；开发库现为 5 场、主库 SHA-256 `11e381b5114dbd60c22d477dcfda04231beb76b283ba632991da8d40597eabb2`；非白名单 5 场逐表一致、新增孤儿 0。
- AI Evals（零变更同源核验）：67 个 AI 文件 DEV-42 期间修改数 0；active Prompt 哈希、模型 `qwen3.8-flash`/temperature 0.3、黄金题集、评分规则与 DEV-39 基线一致；247 项评估/契约测试通过；离线 4 场景通过；未重跑真实 LLM（零付费约束），语义指标沿用基线、不能宣称提升。详见 `docs/09-evaluation-report.md` §14.6。
- 结论：**具备版本交付条件（可打候选版本标签）**；不标记“已发布”，发布需授权。无上线数据，**实际用户价值待验证**。

### 14.2 授权发布时的验证步骤

1. **授权与工作区检查**：产品负责人确认提交/推送/部署授权；`git status` 确认 `.env`、`data/`、`backup/`、临时脚本不入库，仅提交源码/模板/测试/文档/`specs/`；保留 T0 备份 `backup/ui-dev42-20261220/`。
2. **自动化门禁**：双命令全量回归（`uv run pytest -q` / `.venv\Scripts\python.exe -m pytest -q`）应为 **1785 passed**、0 failed；定向复核 `tests/unit/test_collection_target.py`、`tests/unit/test_cleanup_test_sessions_script.py`、`tests/integration/test_web_p2_*.py`、`tests/integration/test_sessions_api.py`。
3. **迁移确认**：DEV-42 无新迁移；若目标环境仍低于上次已提交基线（V1.0 `647a8e2`），需按 DEV-38 说明执行 `alembic upgrade head` 应用 0013（仅新增 `runs.prompt_assembled_sha256` / `merge_prompt_assembled_sha256` 两个 nullable 列，向后兼容），执行前备份 SQLite。
4. **启动与冒烟**：确认 `GET /health` 200；在隔离 `project_root` 且 `LIVEINSIGHT_FORCE_FAKE=1` 下复跑 `backup/dev-42-walkthrough/run_walkthrough.py` 或按指引手册 DEV-42 节手测：`/` 说明卡 + 创建 `created=1` 回执 → `/data` 零数据引导 → 合规开启下保存纯数字/官方地址规范化 → 开始/停止采集 → `custom` 平台提示上传并 API 400；合规关闭时仅只读。
5. **数据安全**：生产库如启用真实采集，确认 `LIVEINSIGHT_ALLOW_REAL_COLLECTION`/`LIVEINSIGHT_COLLECTOR_ROOM_URL` 按环境配置且不写入源码；发布前备份数据库到工作区 `backup/`（禁止写 C 盘备份）；T7 清理只作用于开发库，不复制到生产。
6. **真实链路（需预算批准）**：如需真实验证，按《指引手册》走真实模型与真实采集冒烟（会产生费用）；无授权时不执行，不用模拟结果替代真实结论。

### 14.3 回滚步骤

1. **代码/模板回滚**：DEV-42 未提交前按 `backup/ui-dev42-20261220/` 逐项恢复 8 个源码/模板文件并移除新增 `domain/collection_target.py`、`scripts/cleanup_test_sessions.py`；若已提交/打标签，回退到上一已提交基线标签（`647a8e2` 或发布前标签）并部署即可，无新增数据库迁移需降级。
2. **数据回滚**：T7 仅清理开发库，如需恢复用 `backup/cleanup-test-data/20261220-041635/liveinsight.db`（删前先停服并重新备份当前库）；生产库若发布后出现数据问题，按发布前 `backup/` 副本恢复（不在 C 盘放置备份）。历史孤儿（2/4）不由回滚处理，另列数据治理。
3. **AI 侧回滚**：DEV-42 未改任何提示词/模型/registry 指针，无需 AI 回滚；若发布候选包含此前未发布 AI 变更（DEV-38/39），按上方 DEV-39 状态只改 `prompts/registry.yaml` 指针即可。
4. **回滚后验证**：重跑受影响定向测试与（如涉及 AI/提示词）AI Evals 门禁并留档，确认 `/health`、场次/数据页、采集卡与清理脚本只读模式正常。

### 14.4 DEV-43 增量发布验证与回滚（2026-12-20，未部署）

- **迁移**：本轮唯一迁移 **0014**（`ix_comments_session_source (session_id, source_type)`，仅索引、不改数据）；开发库已应用（当前版本 `0014_comments_session_source_index`，SHA-256 `103af234…`，完整性 ok、外键 0）。部署前备份目标库到工作区 `backup/`，启动时自动 `upgrade head` 或手动 `alembic upgrade head`。
- **验证门禁**：全量 `pytest -q`（DEV-43 初测 `backup/dev-43-tdd/full_final_tests.txt` 1834 passed；QA-43-01/03 修复后最终 `backup/qa-dev43/full_pytest_after_fix.txt` **1835 passed / 2 warnings / 0 failed / 0 skipped**）；`python scripts/eval_golden.py` 退出 0（4/4，`ok` 结论证据 `{"valid":6}`，见 `backup/dev-43-eval/golden_results.json` 与 `backup/ai-evals-20261221/golden_results.json`）；定向：`tests/unit/test_import_batch_counts.py`、`tests/unit/test_session_view_candidates.py`、`tests/unit/test_eval_golden_script.py`、`tests/unit/test_dev39_budget_note.py`、`tests/integration/test_web_home_perf_and_batch_counts.py`、`tests/integration/test_analysis_query_optimization.py`、`tests/integration/test_migration_0014_comments_index.py`、`tests/integration/test_web_p2_collection_room.py`、`tests/integration/test_cleanup_orphan_rows_script.py`、`tests/unit/test_cleanup_test_sessions_script.py`。
- **AI Evals（2026-12-21 补充）**：旧 V1.0 `647a8e2` AI 栈 vs 当前候选，真实 184 次调用/680,367 tokens；新鲜 QA 6 案例×3 重复两版完成/支持/准确性均 100%、overclaim 0、非法引用 0；历史 full20 旧 accuracy 95%/overclaim 1 → 候选 100%/0；主题 tokens -66.2%/耗时 -24.5%。语义质量通过、无质量回归；新鲜 QA 短快照中位延迟比 1.314 > 1.25 容差待复测。证据 `backup/ai-evals-20261221/`、`docs/09-evaluation-report.md` §15。
- **行为冒烟**：合规关闭态 `/data` 不出现 `LIVEINSIGHT_COLLECTOR_ROOM_URL` 值与“全局配置”；`PATCH {"room_id": ""}` 返回 `null` 且库为 `NULL`；`/` 与 `/analysis` 选项/筛选结果不变。
- **孤儿清理**：本轮已在开发库按 D-43-7 预授权执行（`backup/cleanup-orphans/20261220-210524/`），生产环境不得直接复制此操作结果；如需在生产执行，先只读 dry-run 确认白名单仅 2+4 行且无白名单外外键违规，再经产品负责人确认后 `--execute`。
- **DEV-44 收口复测（2026-12-21）**：QA-43-02 修复（`chunk_outcomes` 块级状态，chunk3_fail 1/2/4/5 succeeded、3 failed；`eval_golden.py` 4/4 且独立提示词指纹重算通过）；QA-43-05 边界正式测试补齐；定向 **117 passed**（`backup/dev44_targeted_b.txt`），全量 **1841 passed / 2 warnings / 0 failed / 0 skipped**（`backup/dev44_full_pytest.txt`）；#26 配对 QA 30 次/版：中位 18.70s vs 23.44s（比值 1.253，仍略高于 1.25 约 0.003），均值 0.871、P95 新优，生成 tokens +5.7%；#27 主题语义覆盖旧 40%→新 60%，旧 full20 原始生成文件缺失仅归档评审产物，12 条人工盲审包待外部填写（`backup/ai-evals-20261221/`）。
- **最终交付判定（2026-12-21 DEV-44 后）**：**QA 严格验收阻断项已解除，但仍不标记可发布、不提交/推送/部署**；正式放行前需产品负责人确认 #26 延迟边界口径（中位略超 1.25 但均值/P95 更优）与 #27 人工金标/旧 full20 不可恢复项的处理方式，并明确提交/发布授权。`v1.1-rc1` 仍仅指向 `ddad41c`（不含工作区 DEV-44 改动）；无上线数据，实际用户价值待验证。
- **发布前验证（如后续授权）**：① 产品负责人确认 #26 延迟口径（中位 1.253 vs 均值 0.871/P95 新优）与 #27 人工盲审填写/旧 full20 原始缺失处置；② 提交限定清单（不含 `.env`/`data/`/`backup/`/`LiveInsight/`）并打经批准的候选标签；③ 备份目标库到工作区 `backup/`，执行 `alembic upgrade head`（目标版本 `0014_comments_session_source_index`）；④ 跑全量 `pytest`、AI 契约、`eval_golden.py` 4/4、`/health`、合规关闭采集卡、`PATCH room_id=""`（含清空后采集行为）、`/` 60 场次截断与 `/analysis` 当前场次补偿冒烟；⑤ 无上线数据，实际用户价值仍标记待验证。
- **回滚**：源码/模板按 `backup/dev-43-pre/` 备份恢复；移除新增 `scripts/cleanup_orphan_rows.py`、`adapters/db/alembic/versions/0014_comments_session_source_index.py`；`alembic downgrade 0013_prompt_assembled_fingerprint` 仅删索引；数据回滚用 `backup/cleanup-orphans/20261220-210524/liveinsight.db`（删除前、0013 版本）或 `backup/dev-43-audit/liveinsight.pre-0014.db`（清理后、0013 版本）停服人工替换；不写 C 盘备份。若后续发现 AI 质量退化，只改 `prompts/registry.yaml` 指针回滚至已验证版本并重跑配对 AI Evals。
