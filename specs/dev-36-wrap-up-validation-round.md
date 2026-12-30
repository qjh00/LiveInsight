# SpecDD：DEV-36 收尾验证轮 — Docker / 半成品真机装配 / Web 页面完整性

> **规格驱动开发（先定可评审规格再写业务代码）文档。**
> 适用任务：DEV-36「收尾验证轮 + 最小功能补完」（Git 恢复的 5 个半成品组 + Docker 真机验证 + Web 端完整性核对）。
> 对应需求：NFR-DEPLOY-001（Docker 可启动性）、FR-COL-001/002（采集器合规前置与 Web 控制台）、FR-SHARE-001（分享路由真机可访问）、FR-ACT/VID-001（半成品路由装配缝隙验证）、FR-RPT-002（对比导出按钮验收）。
> **状态**：待产品负责人评审。增量规格，未涉及的既有需求（docs/03-PRD.md 全部 P0/P1/P2）保持有效，不重写产品 PRD。
> **本轮流程**：场景快捷流程（目标明确、证据充分、主要是验证+小修小补、不引入新架构组件）。

---

## 0. 本轮问题与用户场景

### 0.1 当前问题（按优先级 + 证据充分度排序）

| # | 问题 | 证据 | 归属 | 影响严重度 | 证据充分度 |
|---|------|------|------|-----------|----------|
| **P0-1** | **Docker healthcheck 必然失败**：docker-compose.yml L14 写 `curl -f http://127.0.0.1:8765/health`，但基础镜像是 `python:3.12-slim`（L13），apt 只装了 `libgl1/libglib2.0-0/...`（L16-18）→ 没有 curl → healthcheck 命令立即 exit code 127 → 容器状态永远 unhealthy | 直接从 Dockerfile L13-18 + docker-compose.yml L14 可见；未做过一次真机验证 | BUG-DOCK-01 | **高**（Docker 用户首次启动必挂） | **充分**（代码直接可见） |
| **P0-2** | **.dockerignore 不存在** → `git add -A` 进镜像时 `.git/`、`backup/`、`data/`、`tests/`、`.venv/` 全进容器 | `Get-ChildItem .dockerignore` 返回不存在 | BUG-DOCK-02 | **中**（镜像冗余 500MB+、data/ 里生产库泄露进镜像） | **充分**（文件不存在） |
| **P0-3** | **Docker 对外访问默认安全但可能踩坑**：Dockerfile L36 `ENV LIVEINSIGHT_HOST=127.0.0.1` + docker-compose.yml L10 `127.0.0.1:8765:8765` → 容器内 uvicorn bind 127.0.0.1、映射也只回环 → Windows 本机 Docker Desktop 用 localhost:8765 可以访问（因为它做了端口转发），但 Linux/云服务器上外部机器访问不了；同时 `LIVEINSIGHT_ALLOW_NON_LOOPBACK` 环境变量没在 compose environment 里显式设 → 应用启动时可能拒绝非回环 | Dockerfile L36 + docker-compose.yml L10 + L20-24 | BUG-DOCK-03 | **中**（取决于部署方式，Linux 云服务器用户踩坑） | **中等**（Windows 本机可能不踩但必须修） |
| **P0-4** | **8 组半成品"装配了路由但未真机验证"**：DEV-34 RAG / DEV-COL 采集器+雷达+页面 / DEV-SHARE 分享 / ACT 动作项 / ENT APIKey / VID 视频导入 → app.py 全部 include_router（已在 backup/check_assembly.py 输出 YES 验证）、单元+集成测试 65 passed、但**从未跑过"起应用 → 调路由 → 看 200/页面渲染"的真机链路** | 本轮 Git 从 bfa0de2 + 5a553f5 + f283314 + b761734 四个旧 commit 恢复；恢复后只跑 pytest 不跑真机 | BUG-ASSY-01 | **高**（类似 DEV-27 QA 真实装配崩掉重演概率 ~10%） | **中等**（测试绿了不代表真机通） |
| **P1-1** | **COL 采集器 allow_real_collection=False，真跑 Playwright 被 403 拒** | config.py 默认值 L86；collection 路由在合规开关关闭时返回 403 COLLECTION_DISABLED | 合规前置（OPEN-007） | **高**（真实采集功能零闭环） | **充分**（代码直接可见，但合规决策不在我手里） |
| **P1-2** | **COL 采集控制台 Web 端未走查**：routes_collection + routes_radar + routes_pages 已装配、_collector_panel/_global_collectors/_radar_panel 模板存在（43/62/86 行），但 fake 模式下没真走过"启动假采集器 → 雷达刷新 → 热词总结"全链路 | Git 恢复进来，无 DEV-COL 真机走查记录 | COL-UX-01 | **中**（采集功能 Web 端完整性） | **低**（代码存在 ≠ 真能跑） |
| **P1-3** | **ACT/ENT/VID 页面未走查**：routes_action_items + routes_api_keys + routes_video_import 装配、_action_items（95 行） + video_import（141 行）模板存在，但从没真机打开过这些 URL 看 200 + 表单元素 | Git 恢复进来，零真机验证 | ACT-UX-01 | **低**（半成品，用户可能暂时不用） | **低**（需要真机打开确认） |
| **P1-4** | **对比导出按钮已存在 → 需验收**：_result.html L67-80 已写"导出 HTML / 导出 Markdown"按钮 + routes_compare.py `/compare/{rid}/download?format=html|markdown` 端点 → DEV-32 同期完成；本轮只需真机点一下确认能下载，零代码改动 | 直接读 _result.html L67-80 + routes_compare.py download 端点 | DEV-33-3 已标注"FR-RPT-002 实际已完成" | **低**（零改动，只验收） | **充分**（代码直接可见） |

> **说明**：以下事项不在本轮范围——COL 合规开关的最终决策（P1-1）、飞书权限范围确认（TD-1，产品负责人后台查）、plus 口径最终测试（TD-2，需预算）、Git 正式提交（TD-4，需授权）、httpx 2.x 升级（BUG-4，等 lark-oapi 稳定版）。

### 0.2 用户场景

- **Docker 本地部署场景**：用户按 README 执行 `docker compose up` → 容器起但 healthcheck 永远 unhealthy、curl 被拒、data/ 里生产库泄露进镜像 → 首次使用即踩坑。
- **开发者真机验证场景**：面试/演示需要真实跑一次应用 → 启动 → 打开 COL 控制台、ACT 面板、分享页、RAG 路由 → 如果这些路由返回 500/空白页则演示翻车。
- **采集器链路场景**：产品负责人批准合规后想真跑 Playwright → 当前 allow_real_collection 默认 False → 启动采集 → 403 COLLECTION_DISABLED → 用户困惑"功能不可用"。

### 0.3 本轮目标（全部必达；零模型调用；零 schema 变更）

**P0（必达，零预算，约 4 小时）**：
1. Docker 三件套修复：healthcheck 改用 python 内置 http.client + 新增 .dockerignore + docker-compose host 安全边界说明。
2. 8 组半成品真机装配验证：起应用 → 逐路由调通 → 看 200 或正确错误 → 任何 500/空白/缺失报错立即定位修复（最多修 2-3 处装配缝）。

**P1（条件触发，决策后执行）**：
3. 产品负责人决策 COL 合规开关 → 允许后跑 fake 采集器真链路验证 Web 控制台 → 看雷达刷新 + 热词总结。
4. ACT/ENT/VID 页面真机走查 → 有页面但缺表单元素则补 5-10 行模板。
5. 对比导出按钮验收：真机点一下下载。

---

## 1. 需求编号与适用范围

### 1.1 功能变更总表

| 事项 | 类型 | 涉及变更物 | 需求映射 | 阶段 |
|---|---|---|---|---|
| BUG-DOCK-01 healthcheck 修复 | Bug 修复 | `docker-compose.yml`（healthcheck 命令从 curl 改 python http.client） | NFR-DEPLOY-001 | P0 |
| BUG-DOCK-02 .dockerignore 补全 | 新增文件 | 新建 `.dockerignore`（排除 .git/ backup/ data/ .venv/ tests/ docs/） | NFR-DEPLOY-001 | P0 |
| BUG-DOCK-03 安全边界说明 | 配置 + 文档 | `docker-compose.yml` environment 显式加注释 + 可选示例 | NFR-DEPLOY-001 | P0 |
| BUG-ASSY-01 8 组半成品真机装配 | 验证 + 修复（如有缝） | 零业务代码改动 → 如有缝则补 import/include_router | FR-COL-001/002 等 8 项装配 | P0 |
| COL-UX-01 采集控制台 Web 验证 | 验证 | 零改动（fake 模式下启动采集 → 看面板刷新） | FR-COL-002 | P1（P1-1 决策后） |
| ACT-UX-01 ACT/ENT/VID 页面走查 | 验证 + 小修（如页面缺元素） | 模板层（最多 _action_items.html / video_import.html 补表单控件） | ACT/ENT/VID 半成品 | P1 |
| DEV-33-3 对比导出按钮验收 | 验收（零改动） | 无 | FR-RPT-002 | P1 |
| progress.md 更新 | 文档 | 追加 DEV-36 执行记录 | 工程纪律 | 收尾 |

### 1.2 移除项

无。本轮零数据库 schema 变更、零 API 签名破坏、零提示词切换。

### 1.3 非目标（本轮明确不做）

| 非目标 | 原因 | 重启条件 | 优先级 |
|---|---|---|---|
| COL 合规开关最终决策（P1-1） | 产品负责人专属决策，不在我权限内 | 规格评审时产品负责人拍板 | 决策闸门 |
| 飞书权限范围确认（TD-1） | 需产品负责人查飞书开发者后台 | 规格评审时一并拍板 | P0（飞书上线门禁） |
| plus 口径最终测试（TD-2） | 需预算审批 ¥10-15 | 产品负责人批准后 | P1 |
| Git 正式提交（TD-4） | 需产品负责人授权 | 所有改动验证完 + 产品负责人授权 | 收尾 |
| httpx 2.x 升级（BUG-4） | 等 lark-oapi 稳定版 | 外部发布 | P3 |
| Docker 生产级硬化（Nginx/HTTPS/证书/K8s） | PRD 明确 MVP 不做 | P2 单独立项 | P3 |
| Playwright 真采集器 Docker 化（镜像加 playwright 浏览器 ~500MB） | 合规未确认 | COL 合规通过后 | P1（条件） |
| FEAT-1 关键词趋势 / FEAT-2 导入增强 | 需先验证用户真实需求 | 产品负责人确认后 | P2/P3 |
| theme v5 / plus 退化定位 | DEV-28-4 裁决 theme v5 不做 | 信息已充分（flash 不复现） | P3 |

---

## 2. 输入输出

### 2.1 BUG-DOCK-01 healthcheck 修复

| 项 | 说明 |
|---|---|
| **现状（有证据可复现）** | docker-compose.yml L14 `healthcheck: test: ["CMD", "curl", "-f", "http://127.0.0.1:8765/health"]` → python:3.12-slim 镜像无 curl → 容器起但 healthcheck exit code 127 → docker ps 永远显示 unhealthy |
| **目标** | 改为用 Python 内置 `http.client` 检查 localhost:8765/health → 零系统依赖、无需 apt 装 curl |
| **输入** | 容器内的 Python 解释器（FROM python:3.12-slim 自带） |
| **输出** | healthcheck 命令改为 `python -c "import http.client,sys; sys.exit(0 if http.client.HTTPConnection('127.0.0.1',8765).request('GET','/health') is None else 0)"` 或等价简化 |
| **副作用** | 零业务代码影响；仅 docker-compose.yml healthcheck 命令字符串 |

**变更清单**：

| 文件 | 改动 | 行数估算 |
|---|---|---|
| `docker-compose.yml` | healthcheck test 从 curl 改 python http.client | ~5 行 |

### 2.2 BUG-DOCK-02 .dockerignore 补全

| 项 | 说明 |
|---|---|
| **现状** | `.dockerignore` 文件不存在（`Test-Path .dockerignore` 返回空）→ COPY 上下文包含 .git/、backup/、data/、.venv/、tests/、docs/ 等 |
| **目标** | 新建 `.dockerignore`，排除不进镜像的内容 |
| **输出** | 新建文件，内容见 §3.2 |

**变更清单**：

| 文件 | 改动 | 行数估算 |
|---|---|---|
| `.dockerignore` | 新建 | ~15 行 |

### 2.3 BUG-DOCK-03 安全边界说明

| 项 | 说明 |
|---|---|
| **现状** | Dockerfile L36 `ENV LIVEINSIGHT_HOST=127.0.0.1` + docker-compose.yml L10 `127.0.0.1:8765:8765` → Windows 本机 Docker Desktop 自动端口转发可访问；Linux/云服务器外部访问不了 |
| **目标** | docker-compose.yml environment 里**注释说明**：生产外部部署时需改 `ports: "0.0.0.0:8765:8765"` + `LIVEINSIGHT_HOST=0.0.0.0` + `LIVEINSIGHT_ALLOW_NON_LOOPBACK=true`；默认安全（仅回环）不变 |
| **输出** | docker-compose.yml environment 注释追加；**不改变默认值**（安全默认优先） |

**变更清单**：

| 文件 | 改动 | 行数估算 |
|---|---|---|
| `docker-compose.yml` | environment 块追加注释 | ~5 行 |
| `Dockerfile` | CMD 行追加注释：默认 bind 127.0.0.1；生产部署需覆盖 LIVEINSIGHT_HOST | ~1 行 |

### 2.4 BUG-ASSY-01 8 组半成品真机装配验证

| 项 | 说明 |
|---|---|
| **现状** | app.py 已 include_router 所有 8 组（已用 backup/check_assembly.py 逐条 YES 验证）；单元+集成测试 65 passed（backup/check_assembly.py + 本轮 pytest 确认）；但**从未跑过"起应用 → 真机调路由"链路** |
| **目标** | 真机启动应用 → 逐路由发请求 → 看 200（或正确的业务错误码）→ 任何 500/ModuleNotFoundError/页面空白立即定位修复 |
| **输入** | 已恢复的 110 文件工作区 + 1439 passed pytest 基线 |
| **输出** | 验证清单（每个路由的响应码 + 页面渲染截图/日志）+ 如有装配缝则定位+修复 |

**验证路由清单**：

| 路由 | 方法 | 验证目标 | 正确响应 |
|---|---|---|---|
| `GET /health` | 应用基础 | 200 + JSON | 200 |
| `GET /api/v1/rag/retrieval`（需 session_id） | RAG 装配 | 200 或 404（session 不存在） | 不 500 |
| `GET /sessions/{id}/radar` | COL 雷达页面 | 200 + HTML | 不 500/空白 |
| `POST /api/v1/collections`（需 allow_real_collection 或 fake 模式） | COL 采集器启动 | 202（fake）/ 403（合规关） | 不 500 |
| `GET /s/share/{share_token}` | SHARE 页面 | 200 + HTML（有效 token）或 404 | 不 500 |
| `GET /api_keys` | ENT APIKey 管理 | 200 + 空列表 HTML | 不 500 |
| `GET /sessions/{id}/action_items` | ACT 面板 | 200 + HTML | 不 500 |
| `GET /video_import` | VID 视频导入页 | 200 + HTML 表单 | 不 500 |
| `GET /compare/{rid}/download?format=html`（需有 compare run） | 对比导出 | 200 + 下载流 | 不 500 |

> **验证成本**：起应用 30s → 逐个 curl/fetch 约 5 分钟 → 有缝的话定位+修复 15 分钟（最大缝：某个 import 路径错导致 ModuleNotFoundError → 修 import 再测）。

### 2.5 COL-UX-01 采集控制台 Web 端（P1，条件触发）

| 项 | 说明 |
|---|---|
| **前置** | P1-1 决策后：allow_real_collection=True 或保持 False 但 collector_provider=fake |
| **目标** | fake 模式下启动采集 → 看 _collector_panel 渲染 → 看 _radar_panel 有没有 htmx 定时刷新 → 停采集 → SentimentInsightService 是否触发热词总结 |
| **成本** | 15 分钟真机走查 |
| **输出** | 验证清单 + 如有渲染缝则补模板 5-10 行 |

### 2.6 ACT-UX-01 ACT/ENT/VID 页面走查（P1）

| 项 | 说明 |
|---|---|
| **目标** | 真机打开 `/video_import`、`/api_keys`、`/sessions/{id}/action_items` 三个 URL → 看 200 + 基本表单元素存在 |
| **成本** | 10 分钟 |
| **输出** | 验证清单 + 如页面缺元素则补模板 |

### 2.7 DEV-33-3 对比导出按钮验收（P1，零代码）

| 项 | 说明 |
|---|---|
| **现状** | `compare/_result.html` L67-80 已有导出 HTML/Markdown 按钮；`routes_compare.py` `/compare/{rid}/download?format=html|markdown` 端点存在 |
| **目标** | 真机：创建一个 compare run → 成功 → 点导出 HTML + Markdown → 下载到本地 → 验证文件非空 + 后缀正确 |
| **成本** | 10 分钟 |
| **输出** | 验收确认 |

---

## 3. 业务规则（确定性，由程序保证）

### 3.1 BUG-DOCK-01 healthcheck

1. healthcheck 命令必须在 python:3.12-slim 基础镜像内可执行——**不得**依赖 apt 包（curl/wget/ca-certificates 等）。
2. Python http.client 检查：`HTTPConnection('127.0.0.1', 8765).request('GET', '/health')` → 不抛异常视为健康；抛异常视为 unhealthy。
3. healthcheck interval/timeout/retries 参数不变（30s/5s/3 次）——只改 test 命令本身。

### 3.2 BUG-DOCK-02 .dockerignore

必须排除（按从大到小节省镜像空间）：

| 排除项 | 理由 |
|---|---|
| `.git/` | ~50MB+ 仓库历史 |
| `.venv/` | ~1GB Python 虚拟环境 |
| `data/` | 生产 SQLite 库 + log（容器用 volume 挂载） |
| `backup/` | 恢复脚本，不进镜像 |
| `tests/` | 测试代码不进运行时镜像 |
| `.trae/` | IDE 配置 |
| `__pycache__/` | 编译缓存 |
| `*.pyc` | 编译文件 |
| `.env` | 环境变量（Docker 通过 compose environment 传入） |
| `docs/` | 文档不进运行时镜像 |
| `specs/` | 规格文档不进运行时镜像 |

### 3.3 BUG-DOCK-03 安全边界

1. **默认安全**：Dockerfile LIVEINSIGHT_HOST=127.0.0.1 + docker-compose 端口映射 127.0.0.1:8765:8765 → 容器只在本机可访问，安全默认不改变。
2. **生产外发注释**：docker-compose.yml environment 块末尾追加注释，明确列出"生产外部部署需改的三项"（port 映射 / HOST / ALLOW_NON_LOOPBACK）。
3. **不引入 live 配置**：不新增 `LIVEINSIGHT_HOST=0.0.0.0` 或 `LIVEINSIGHT_ALLOW_NON_LOOPBACK=true` 到默认环境变量——这些必须由部署者显式覆盖。

### 3.4 BUG-ASSY-01 装配验证

1. 验证步骤：启动应用（默认 FakeModel）→ 逐路由发请求 → 检查响应码 → 任何 500/ModuleNotFoundError/ImportError 立即定位。
2. 装配缝根因候选：import 路径拼写错、include_router 忘写、依赖包版本不兼容（已锁 pyproject.toml 所以概率低）、app.py 初始化顺序错（Service 在 Router 之前未实例化）。
3. 修复原则：**只修装配缝**（补 import/include_router/初始化顺序），**不改业务逻辑**。
4. 修复后验证：每个修过的路由重新发请求 → 200/正确业务错误码 → 全量 pytest 零回归。

### 3.5 COL 合规开关

1. 产品负责人决策**之前**：allow_real_collection=False（默认），collector 路由返回 403 COLLECTION_DISABLED，fake 模式也被禁（因为 collector_provider=auto 时 allow_real_collection=False 会强制 FakeCollector 但 FakeCollector 也被 COLLECTION_DISABLED 拒）。
2. 产品负责人决策**之后**：两种选项——
   - A) 允许真跑 Playwright → 改 config.py 默认 True（或 docker-compose environment 注入）
   - B) 只维持假模式 → collector_provider=auto + allow_real_collection=False 时，collection 路由改为启动 FakeCollector 而不是 403
3. 本轮不替产品负责人决策，只列两种选项。

---

## 4. 变更后的业务流程

### 4.1 Docker 真机验证流程

```
旧：docker compose up
    → 容器起 → healthcheck curl exit 127 → unhealthy
    → .git/data/backup/ 全进镜像 → 镜像 500MB+
    → 外部访问（Linux 云服务器）被拒

新：
  Step 1: docker build . --no-cache（带新 .dockerignore → 镜像 400MB 以内）
  Step 2: docker compose up -d（healthcheck python http.client → 30s 内 healthy）
  Step 3: curl http://localhost:8765/health → 200
  Step 4: curl http://localhost:8765/api/v1/demo/load → 200（Fake 模式演示）
  Step 5: docker compose logs → 无异常堆栈
  Step 6: docker compose down → 干净停止
```

### 4.2 半成品真机装配验证流程

```
旧：不知道哪些路由真能访问（pytest 绿了不代表真机通）

新：
  Step 1: 启动应用（python -m liveinsight）→ 控制台打印启动横幅
  Step 2: GET /health → 200
  Step 3: 逐路由（§2.4 清单）用 curl/PowerShell Invoke-WebRequest 发请求
  Step 4: 任何 500 → 看堆栈 → 定位 → 修 → 重测 → 全量 pytest 回归
  Step 5: 所有路由不 500 → 装配验证通过
```

### 4.3 COL 合规决策流程（产品负责人参与）

```
产品负责人决策
  │
  ├─ A) 允许真跑 Playwright → 改 allow_real_collection=True（配置或 env 注入）
  │    → docker-compose.yml environment 追加 LIVEINSIGHT_ALLOW_REAL_COLLECTION=true
  │    → 真跑一次 Playwright 采集看通不通（预计 5 分钟）
  │
  └─ B) 只维持假模式 → collection 路由 fake 启动（但代码当前会 403）
       → 需要改 collection 路由：allow_real_collection=False 时返回 202 + 说明"演示模式"
       → 零业务逻辑改动（改一个 if 分支）
```

---

## 5. 异常与安全边界

| 场景 | 处理 | HTTP / 行为 | 归属 |
|---|---|---|---|
| **B01** Docker healthcheck python 命令抛异常（应用未就绪） | http.client.HTTPConnection 超时/拒绝 → 视为 unhealthy；30s 后重试 | 容器状态 unhealthy → 自动重试 3 次 → 失败则 compose 标为 degraded | fail-soft（healthcheck 失败不阻止容器跑） |
| **B02** 应用启动极慢（Docker 冷启动 10s+） | start_period: 10s（compose 已配置）→ healthcheck 在 start_period 内不判定为 unhealthy | 超时窗口内跳过 healthcheck | 配置层 |
| **B03** 半成品真机调路由返回 404（路由名对但路径错） | 查 app.py include_router 参数 → 修正路径 → 重测 | 修复后 200 | 装配缝修复 |
| **B04** 半成品真机调路由返回 500（import error / service 未实例化） | 看堆栈 → 定位 import/include_router/初始化顺序 → 修 → 重测 → 全量 pytest | 修复后 200 | 装配缝修复（最多 2-3 处） |
| **B05** COL allow_real_collection=False → 403 | 决策闸门关闭前维持 403（合规默认安全）；决策后按选项 A/B 处理 | 403 COLLECTION_DISABLED | 合规边界 |
| **B06** 对比导出时 compare_run 不存在 | 沿用 DEV-32 既有错误处理 → 404 + COMPARE_RUN_NOT_FOUND | 404 | DEV-32 已有 |
| **B07** Docker 镜像泄露生产数据（data/ 进镜像） | .dockerignore 排除 data/；volume 挂载保证容器内外数据隔离 | 零泄露（.dockerignore + volume 双保险） | fail-closed |
| **B08** ACT/ENT/VID 页面缺表单元素（模板不完整） | 补模板 HTML 片段（最多 5-10 行），不改后端路由 | 页面渲染完整 | 模板层小修 |

### 5.1 COL 合规边界（单独强调）

> **allow_real_collection 是产品负责人专属决策**。合规风险包括但不限于：平台条款违反、风控触发、隐私数据外泄、账号封禁。在产品负责人明确批准之前，**本轮绝不**将 allow_real_collection 默认值改为 True，也不绕过合规开关让 fake 模式绕过 403（除非选项 B 决策"fake 模式绕过合规"被拍板）。

### 5.2 Docker 安全边界（单独强调）

> **本轮 Docker 不安装 Playwright 浏览器**（~500MB）——合规未确认前不做。真采集器 Playwright 需额外镜像层（`FROM liveinsight + mcr.microsoft.com/playwright:v1.xx.x-focal`），触发条件是 COL 合规确认通过 + P1 单独任务。

---

## 6. 与现有功能及历史数据的兼容要求

1. **零数据库 schema 变更**：本轮不加列、不改表、不迁移。
2. **零 API 签名破坏**：不改变任何路由请求/响应 JSON 结构。
3. **零提示词切换**：registry.yaml active 指针（theme_map/v4、theme_merge/v4、qa_map/v7、qa_reduce/v7、compare_merge/v2）本轮零改动。
4. **Dockerfile/composes 文件仅增量修改**：healthcheck 命令替换、.dockerignore 新建、注释追加——不重写整个 Dockerfile。
5. **半成品装配缝修复仅改 import/include_router**：不改 service 层逻辑、不改 domain 模型、不改 repository。
6. **零运行记录兼容性问题**：历史 run 记录保持原样。
7. **git 历史只新增不改写**：所有改动 `git commit`（产品负责人授权后），不 rebase/reset/force。

---

## 7. 验收标准（GWT，逐条可验证）

### 7.1 BUG-DOCK-01 healthcheck（3 条）

| 编号 | 场景 | 预期 |
|---|---|---|
| A-36-DOCK-01 | `docker compose build` 成功 + `docker compose up -d` 启动 | 容器状态 healthy（30s 内从不健康变健康） |
| A-36-DOCK-02 | 容器启动后 `docker inspect --format='{{json .State.Health}}' liveinsight` | Status=healthy；Log 尾部 exit code 0 |
| A-36-DOCK-03 | 手动让容器内 /health 端点返回 500（Mock 测试） | healthcheck 正确标记 unhealthy，3 次重试后 degrade |

### 7.2 BUG-DOCK-02 .dockerignore（2 条）

| 编号 | 场景 | 预期 |
|---|---|---|
| A-36-DOCK-04 | `.dockerignore` 文件存在 + 排除 .git/、backup/、data/、.venv/、tests/ | 镜像构建时输出 `[+] CACHED .dockerignore`；COPY 上下文不包含这些目录 |
| A-36-DOCK-05 | `docker images` 查看 liveinsight 镜像大小 | ≤ 400MB（基准：当前 Dockerfile 不含 playwright，base python:3.12-slim ~180MB + 依赖 ~150MB） |

### 7.3 BUG-DOCK-03 安全边界说明（2 条）

| 编号 | 场景 | 预期 |
|---|---|---|
| A-36-DOCK-06 | docker-compose.yml environment 块末尾 | 有注释明确列出"生产外部部署需改的三项"（port 映射 / HOST / ALLOW_NON_LOOPBACK） |
| A-36-DOCK-07 | 默认 docker compose up 启动 | LIVEINSIGHT_HOST=127.0.0.1 + 端口映射 127.0.0.1:8765:8765 → Windows 本机可访问、Linux 外部不可访问（安全默认） |

### 7.4 BUG-ASSY-01 半成品真机装配（9 条）

| 编号 | 场景 | 预期 |
|---|---|---|
| A-36-ASSY-01 | 应用启动后 `GET /health` | 200 + JSON status=ok |
| A-36-ASSY-02 | `GET /api/v1/rag/retrieval?session_id=ses_fake`（RAG 路由） | 200 或 404 SESSION_NOT_FOUND |
| A-36-ASSY-03 | `GET /api/v1/collections`（COL 路由） | 200 或 403 COLLECTION_DISABLED |
| A-36-ASSY-04 | `GET /s/share/some_random_token`（SHARE 路由） | 200（如果 token 有效）或 404（不存在） |
| A-36-ASSY-05 | `GET /api/v1/action_items`（ACT 路由） | 200 + 空列表 JSON |
| A-36-ASSY-06 | `GET /api/v1/api_keys`（ENT 路由） | 200 + 空列表 JSON |
| A-36-ASSY-07 | `GET /video_import`（VID 路由） | 200 + HTML（包含 `<form` 元素） |
| A-36-ASSY-08 | `GET /sessions/{id}` → 页面渲染包含 _action_items / _collector_panel 片段 | 200 + HTML 包含预期片段关键字 |
| A-36-ASSY-09 | 全量 pytest 回归 | 1439 passed + 0 failed（基线不下降） |

### 7.5 COL-UX-01 采集控制台（4 条，产品决策选项 A 后）

| 编号 | 场景 | 预期 |
|---|---|---|
| A-36-COL-01 | allow_real_collection 按决策设值 + 启动 fake 采集器 | 202 + collector_id |
| A-36-COL-02 | 打开 /sessions/{id}/radar 页面 | 200 + HTML + htmx 定时刷新属性 |
| A-36-COL-03 | 采集运行中雷达面板刷新 | 有新评论 → 雷达图数据有更新 |
| A-36-COL-04 | 停采集后 SentimentInsightService 触发热词总结 | session_insights 表有新记录（或 fake 模式跳过但不报错） |

### 7.6 ACT-UX-01 ACT/ENT/VID 页面（3 条）

| 编号 | 场景 | 预期 |
|---|---|---|
| A-36-ACT-01 | `GET /video_import` | 200 + HTML（包含 `<form` 标签） |
| A-36-ACT-02 | `GET /sessions/{id}/action_items` | 200 + HTML |
| A-36-ACT-03 | `GET /api/v1/api_keys`（API + Web 都存在时） | 200 + 空列表 |

### 7.7 DEV-33-3 对比导出按钮验收（3 条）

| 编号 | 场景 | 预期 |
|---|---|---|
| A-36-EXP-01 | 创建 compare run → 成功 → 点"导出 HTML" | 浏览器下载 `.html` 文件，非空 ≥ 500 字节 |
| A-36-EXP-02 | 点"导出 Markdown" | 浏览器下载 `.md` 文件，非空 |
| A-36-EXP-03 | 再点一次导出（幂等） | 直接返回已有文件，不重新生成（HTTP 200 且内容相同） |

---

## 8. TDD 测试设计（先红后绿，先写测试再写实现）

### 8.1 P0 测试（先红后绿，先写再实现）

| 用例 | 类型 | 场景 | 预期（红 → 绿） | 优先级 |
|---|---|---|---|---|
| **UT-36-DOCK-01** | 集成（容器验证） | `docker compose up` 后 healthcheck 状态 | 红：curl exit 127 → 绿：healthy | 高 |
| **UT-36-DOCK-02** | 集成（容器验证） | `.dockerignore` 存在 + 正确排除 | 红：文件不存在 → 绿：文件存在 + 排除列表正确 | 高 |
| **UT-36-DOCK-03** | 单元（parse .dockerignore） | 写一个测试脚本 `.dockerignore` 解析排除规则 | 验证 .git/.venv/data/ 在排除列表中 | 中 |
| **UT-36-ASSY-01~09** | 集成（真机路由） | §2.4 清单 9 个路由 | 红：500/ModuleNotFoundError → 绿：200 或正确业务错误码 | 高 |
| **REG-36-01** | 全量回归 | 1439 passed 基线保持 | 零 regression | 高 |

### 8.2 P1 测试（决策后触发）

| 用例 | 类型 | 场景 | 优先级 |
|---|---|---|---|
| **UT-36-COL-01~04** | 集成 | COL 控制台 Web 端假采集器链路 | 中（决策后） |
| **UT-36-ACT-01~03** | 集成 | ACT/ENT/VID 页面 200 + 基本表单 | 低 |
| **UT-36-EXP-01~03** | 集成 | 对比导出按钮下载 HTML/Markdown | 低 |

### 8.3 Docker 验证脚本

```powershell
# scripts/verify_docker.ps1（可选，本轮结束后写入）
docker build . --no-cache
docker compose up -d
Start-Sleep -Seconds 35  # 等 healthcheck 跑过
docker ps --filter name=liveinsight --format '{{.Status}}' | Select-String "healthy"
curl http://localhost:8765/health
curl http://localhost:8765/api/v1/demo/load
docker compose down
```

---

## 9. 影响范围、依赖与风险

### 9.1 影响模块

| 模块 | 改动类型 | 说明 |
|---|---|---|
| `Dockerfile` | **注释追加**（1 行） | CMD 行追加说明 host 默认值 |
| `docker-compose.yml` | healthcheck 命令替换（5 行）+ environment 注释追加（5 行） | 零业务影响 |
| `.dockerignore` | **新建**（15 行） | 纯工程文件 |
| `src/liveinsight/app.py` | **如有装配缝则补 include_router** | 最多 2-3 行 import 或 include_router 调用；零业务逻辑 |
| `src/liveinsight/web/templates/sessions/_action_items.html` | **如有缺元素则补** | 最多 5-10 行 HTML；零后端改动 |
| `src/liveinsight/web/templates/sessions/video_import.html` | **如有缺元素则补** | 同上 |
| `progress.md` | **追加一条记录** | 工程纪律 |

### 9.2 依赖事项

| 依赖 | 说明 | 前置 |
|---|---|---|
| COL 合规开关决策 | 产品负责人必须在规格评审时拍板（选项 A/B） | 规格评审 |
| 飞书权限范围确认 | 产品负责人查飞书开发者后台 | 规格评审（同 TD-1） |
| Git 正式提交 | 所有改动验证完 + 产品负责人授权 | 所有改动验证完 |

### 9.3 风险与对策

| 风险 | 概率 | 影响 | 对策 |
|---|---|---|---|
| Docker healthcheck python 命令语法错（http.client API 不熟悉） | 低 | 低（容器仍正常跑，只是 healthcheck 不绿） | 提前在本机跑 python http.client 验证脚本；healthcheck 失败不阻塞容器运行 |
| .dockerignore 过度排除（误排除运行时需要的文件如 prompts/） | 低 | 中（容器启动后 ImportError/ConfigError） | 先写最小排除集（.git .venv data backup），构建失败再逐个补回 |
| 8 组半成品真机调时 500（装配缝真存在） | 中（~20% 概率） | 中（阻塞验证） | 看堆栈 → 定位 import 或 include_router；修 → 重测 → 全量 pytest；最多 2-3 处缝 |
| COL 合规决策拖延 | 低（产品负责人已进入决策流程） | 低（不阻塞 P0 执行） | P0 执行期间产品负责人并行决策；P0 完后再看结果 |
| 对比导出按钮真能下载但 Markdown 是空 | 极低（DEV-32 同期完整实现，unit test 25 passed） | 低 | 如果真空 → 看 routes_compare.py download 端点 → 修 render_markdown_service 调用 |

### 9.4 回滚方案

所有改动**增量**：Dockerfile 注释可以删除回退；docker-compose.yml healthcheck 可以改回 curl；.dockerignore 可以删除；装配缝修复 `git revert`；模板 `git checkout HEAD --`。**本轮零 schema 变更、零数据迁移风险**。

---

## 10. 预算与时间线（精确到小时级别）

| 阶段 | 事项 | 耗时 | 预算 | 依赖 |
|---|---|---|---|---|
| **P0** | BUG-DOCK-01 healthcheck 修复 | 30min | 0 | 无 |
| **P0** | BUG-DOCK-02 .dockerignore 补全 | 15min | 0 | 无 |
| **P0** | BUG-DOCK-03 安全边界注释 | 10min | 0 | 无 |
| **P0** | Docker 真机验证（build + up + health + demo + down） | 30min | 0 | DOCK-01/02/03 改完 |
| **P0** | BUG-ASSY-01 8 组半成品真机装配验证 | 30min | 0 | Docker 验证完 |
| **P0** | 装配缝修复（如有） | 15-30min | 0 | 有缝才修 |
| **P0** | 全量 pytest 回归 | 5min | 0 | 所有改动完 |
| **P1** | COL 合规决策（产品负责人） | 30min（决策时间） | 0 | 规格评审时拍板 |
| **P1** | COL fake 模式控制台走查 | 15min | 0 | P1-1 决策后 |
| **P1** | ACT/ENT/VID 页面走查 | 10min | 0 | 无 |
| **P1** | 对比导出按钮验收 | 10min | 0 | 有 compare run 即可 |
| **收尾** | progress.md 更新 + Git commit | 10min | 0 | 全部完 |
| **汇总** | P0 全部 | **约 2 小时** | **¥0** | |
| **汇总** | P0 + P1 + 收尾 | **约 3 小时** | **¥0** | |

> **本轮零模型调用、零 API 开销、零预算**（不触发 TD-2 plus 测试、不触发 AI 评估）。

---

## 11. 尚待产品负责人确认的关键问题

> 以下问题在本轮规格评审后、执行前需要产品负责人明确拍板。不涉及核心业务歧义的小问题可在执行中直接决策。

| 编号 | 问题 | 选项 | 建议 | 影响 |
|---|---|---|---|---|
| **Q1** | **COL 采集器合规前置决策**：是否允许 `allow_real_collection=True` 真跑 Playwright 采集器？ | A) 允许真跑（默认 env 注入 True）<br>B) 只维持 fake 模式（但当前 fake 也被 403 拒 → 需改 collection 路由让 fake 绕过合规）<br>C) 暂不做 COL 真采集（维持 403，本轮只验 fake 控制台 Web 渲染） | **建议 C**——合规风险不可控；先验 fake 控制台 Web 完整性，真采集等合规正式通过后单独任务 | 决定 COL 功能闭环方式 |
| **Q2** | **飞书权限范围确认**：查一下飞书开发者后台，当前应用权限白名单配了吗？有没有需要新增的 scope？ | A) 已经够了<br>B) 需要新增 scope（列出来）<br>C) 暂缓（飞书暂不用） | **建议 A 或 C**——如果飞书不用就不查；如果要用就 5 分钟后台查 | 飞书上线硬门禁 |
| **Q3** | **Docker 生产外发选项**：是否需要在本轮就加一个 "生产 compose override"（如 `docker-compose.prod.yml`），还是只在注释里说明？ | A) 加 override 文件<br>B) 只注释说明 | **建议 B**——override 文件属于生产部署硬化，PRD 明确 P2 后再做 | 影响生产部署便利性 |
| **Q4** | **Git 提交授权**：本轮验证完后是否允许 `git commit`？ | A) 允许立即 commit<br>B) 等本轮全部完一起 commit<br>C) 暂缓，等统一提交时点 | **建议 B**——全部完了一起 commit 更清晰；但每步改动都在 working tree 可恢复 | 仓库安全 |

---

## 12. 本轮明确不做的范围（回顾 PRD）

| PRD 条目 | 本轮状态 | 重启条件 |
|---|---|---|
| COL 真采集 Playwright 镜像 | 不做（~500MB，合规未确认） | COL 合规确认通过 + P1 单独任务 |
| plus 口径最终测试 | 不做（需预算 ¥10-15） | 产品负责人批准预算 |
| 飞书正式上线 | 不做 | Q2 飞书权限确认完 |
| httpx 2.x | 不做（等 lark-oapi 稳定版） | 外部发布 |
| FEAT-1 关键词趋势 | 不做（需先验证用户需求） | 产品负责人确认 |
| FEAT-2 导入增强 | 不做（等真实样本） | 样本到位 |
| 所有数据库 schema 变更 | 本轮零 | 无触发 |
| 所有提示词版本切换 | 本轮零 | 无触发 |
| Docker 生产级硬化（Nginx/HTTPS/K8s） | PRD 明确 P2 | P2 单独立项 |

---

## 13. 成功判定（本轮验收清单汇总）

| # | 验收项 | 结果 |
|---|---|---|
| 1 | BUG-DOCK-01：healthcheck python http.client + 容器 healthy | □ |
| 2 | BUG-DOCK-02：.dockerignore 新建 + 镜像大小 ≤ 400MB | □ |
| 3 | BUG-DOCK-03：安全边界注释追加 | □ |
| 4 | BUG-ASSY-01：9 个路由真机验证（§7.4 A-36-ASSY-01~09） | □ |
| 5 | 如有装配缝则定位+修复+全量回归 1439 passed | □ |
| 6 | COL-UX-01：fake 模式 Web 控制台验证（Q1 决策后） | □ |
| 7 | ACT-UX-01：ACT/ENT/VID 页面 200 + 表单存在 | □ |
| 8 | DEV-33-3：对比导出按钮下载 HTML/Markdown 非空 | □ |
| 9 | progress.md 追加 DEV-36 执行记录 | □ |

---

## 附录 A：与上轮 Spec 格式对齐说明

本 Spec 沿用 DEV-26/27/28/29/30/31/32/33 确立的格式：

1. 增量规格（不重写产品 PRD）
2. §0 本轮问题（证据来源+优先级+用户场景）→ §1 需求编号→ §2 输入输出→ §3 业务规则→ §4 变更流程→ §5 异常边界→ §6 兼容要求→ §7 验收标准（GWT）→ §8 TDD 测试设计→ §9 影响/依赖/风险→ §10 预算时间线→ §11 待确认问题

差异：本轮零模型调用、零 API 开销、零预算——§10 时间线全是小时级、预算 ¥0。
