# LiveInsight 演示脚本（FR-DEMO-001）

> 面向**新用户自助走查**：从安装到导出报告的完整链路，每步附预期结果。
> 对应 PRD FR-DEMO-001（M-08 演示包）验收标准 GWT 1~5。
> 更新时间：2026-12-09（V1.0-R2 修复轮：补写操作令牌、修正接口契约与动态会话标识）

## 0. 演示原则（先读）

| 原则 | 说明 |
|---|---|
| **模拟数据标识** | 演示数据为虚构评论，所有页面/报告/API 响应持续标注 `source_type=mock`，不可关闭（PRD FR-DEMO-001 GWT-4） |
| **真实分析 vs 缓存演示** | MVP 不提供缓存演示（OPEN-010）；每次"生成主题"都是真实执行一次分析。若未配置模型 API，系统明确提示"需配置模型"，**不会**拿旧结果冒充新分析（GWT-3） |
| **无隐藏步骤** | 只需命令行启动服务，其余全部在浏览器完成；不需要真实直播账号（GWT-5） |
| **数据边界** | 演示数据全部虚构（昵称"观众XXXXXX"、内容为模拟评论）；不含真实个人信息（PRD SEC-003/009） |

> **大白话**：这份脚本带你把产品从头到尾玩一遍。数据都是假的、页面上会一直标明"模拟数据"；没配模型密钥时系统会直说"需要配置"，绝不用缓存结果糊弄你。

---

## 1. 环境准备（干净电脑，GWT-1）

**前置**：Python 3.12+；可选安装 [uv](https://docs.astral.sh/uv/)（推荐）或 pip。

```powershell
# 1) 进入项目目录
cd LiveInsight

# 2) 安装依赖（二选一）
uv sync --extra dev          # 推荐
# 或：python -m venv .venv; .\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

**预期结果**：`.venv` 目录创建成功，无红色报错。依赖清单见 `pyproject.toml`。

**（可选）配置真实模型**：复制 `.env.example` 为 `.env`，填入 `DASHSCOPE_API_KEY`（或 `MODEL_API_KEY`）。
- **不配置**：走 FakeModelGateway（离线假模型，返回内置固定输出）——适合零成本演示流程
- **配置**：走真实 LLM（默认 qwen3.7-plus）——分析结果由 AI 生成，会产生少量 API 费用

> **大白话**：装好 Python 后敲两行命令就把环境装好了。模型密钥可配可不配：不配就是"假模型"跑流程（免费），配了就是真 AI 分析（花一点点钱）。

---

## 2. 启动服务

```powershell
.\.venv\Scripts\python.exe -m liveinsight
```

**预期结果**：
```
INFO:     Uvicorn running on http://127.0.0.1:8765
```
浏览器打开 <http://127.0.0.1:8765/> 即进入分析工作台。

**获取写操作令牌**（后续所有命令行写操作都需要）：启动日志末尾会打印本次会话令牌：

```
本次会话写令牌（仅当次启动有效，重启后作废）:
  X-Session-Token: 7SKJsfvg__Py5fLDTCQ_tTGqRr2ok6gX
```

把这串字符保存到 PowerShell 变量（每次重启服务都要重新复制，令牌会变）：

```powershell
$token = "把上面 X-Session-Token 后面的字符串粘贴到这里"
```

说明：写操作（POST/PUT/PATCH/DELETE）必须带 `X-Session-Token` 请求头，否则返回 403；读操作不需要。浏览器页面已内置令牌，点按钮即可，无需手动填写。

> **大白话**：服务启动时会发一张"通行证"（一次性令牌），命令行操作都要出示它；浏览器页面自动带证，不用管。

**命令行工具约定**：带 JSON 请求体的写命令用 PowerShell 原生的 `Invoke-RestMethod`（Windows PowerShell 里 `curl.exe` 传 JSON 会吞掉内层引号，服务端收到坏 JSON）；上传文件用 `curl.exe -F`。

**（可选）一键走查脚本**：`.\scripts\demo_check.ps1 -KeepServer` 自动完成"启动 → 加载演示数据 → 健康检查"并打印后续走查清单。（已知问题：该脚本暂不能自动获取写令牌，load 步骤会失败退出，待后续迭代修复；请按下面 §3~§6 手动走查，不影响验收。）

---

## 3. 加载演示数据（GWT-1）

**方式 A（推荐，一键）**：

```powershell
$resp = Invoke-RestMethod -Method POST -Uri http://127.0.0.1:8765/api/v1/demo/load -Headers @{ "X-Session-Token" = $token }
$resp
$sid = $resp.session_id   # 形如 ses_a1b2c3d4，动态生成，保存备用
```

**预期结果**：返回 `{"ok": true, "session_id": "ses_...", "already_loaded": false, "source_type": "mock", "accepted_rows": ..., "status": "done", ...}`——内置虚构评论集（约 60+ 条，昵称"观众XXXXXX"、内容为模拟直播评论）已加载为一个演示场次，`session_id` 由系统动态生成（**不是固定值**，以响应为准）。重复调用幂等：返回同一 session_id、`already_loaded` 变为 `true`、不重复插入。

**方式 B（CSV 导入，走真实导入链路）**：

```powershell
# 1) 先创建场次（只有 name 必填）
$ses = Invoke-RestMethod -Method POST -Uri http://127.0.0.1:8765/api/v1/sessions -Headers @{ "X-Session-Token" = $token } -ContentType "application/json" -Body '{"name": "CSV演示场次", "platform": "douyin"}'
$sid2 = $ses.session_id

# 2) 再上传 CSV（注意路径末尾是 imports，复数）
curl.exe -s -X POST "http://127.0.0.1:8765/api/v1/sessions/$sid2/imports" -H "X-Session-Token: $token" -F "file=@评论模拟数据/电商直播20种类型_100000条模拟评论/01_女装_5000条评论.csv"
```

**预期结果**：返回导入统计 `{"total_rows": 5000, "accepted_rows": 4992, "rejected_rows": 8, "status": "done", ...}`（本示例 CSV 实测值；少量行不满足校验被拒属正常。CSV 必需列 `room_id/content/recv_at`，可选 `msg_id/user_id/nickname`；详见 OpenAPI 文档 <http://127.0.0.1:8765/docs>）。

> **大白话**：方式 A 是产品自带的"演示数据包"，一条命令就位；方式 B 是把 CSV 文件真实导入系统，能看到导入统计（接受/去重/拒绝多少条）。

---

## 4. 主题分析（核心链路，GWT-2）

### 4.1 提交分析

浏览器打开 `http://127.0.0.1:8765/?session_id=<上一步保存的 session_id>`（把占位符换成 `$sid` 的实际值，形如 `ses_a1b2c3d4`），点击 **"生成主题"**。页面已内置写操作令牌，点击即提交，无需任何配置。

或 API 提交：

```powershell
$r = Invoke-RestMethod -Method POST -Uri http://127.0.0.1:8765/api/v1/analyses/theme -Headers @{ "X-Session-Token" = $token } -ContentType "application/json" -Body ('{"session_id": "' + $sid + '"}')
$runid = $r.run_id   # 保存，§6 导出报告要用
```

**预期结果**：**1 秒内**返回 `run_id` 与状态 `queued`（DEV-27 UX-01：提交即返回，分析在后台执行，不阻塞页面）。

### 4.2 看进度

页面自动每 2 秒刷新进度区，显示：

```
⚙️ 运行中 — map 阶段 · 第 2/5 块
```

**预期结果**：状态从 `queued`（排队中）→ `running`（块进度递增）→ `succeeded`。期间可以离开页面做别的事，回来后仍在推进。若中途失败，显示错误分类 + 原因 + 详情（含重试次数）；若服务重启打断了运行，显示"上次运行中断，可重新分析"。

> **大白话**：点一下"生成主题"立刻就返回，不用盯着屏幕等两三分钟；进度条会自己刷新，跑到第几块看得见。

### 4.3 看结果与证据

**预期结果**（成功后页面展示，与历史版本结果一致）：
- **主题卡片**：5~8 个主题（如"尺码与版型咨询""价格与优惠"），每个含一句话结论 + 显著度
- **证据核对**：每个主题的结论下挂引用的评论原文（selection_key 可回查）；证据不足的主题标注"证据不足"，不硬凑结论
- **覆盖声明**：本次分析覆盖了多少条评论 / 范围内共多少条 / 如有截断或空档会声明

**模拟数据标识**：页面持续显示 mock 来源标识（GWT-4）。

---

## 5. 单轮问答（QA）

```powershell
$q = Invoke-RestMethod -Method POST -Uri http://127.0.0.1:8765/api/v1/qa/ask -Headers @{ "X-Session-Token" = $token } -ContentType "application/json" -Body ('{"session_id": "' + $sid + '", "question": "观众最关心什么问题？"}')
```

**预期结果**：同样**立即返回** run_id（后台执行）；完成后 `GET /api/v1/qa/{run_id}` 得到回答 + 引用证据 + 置信度。问超出评论范围的问题时，系统如实回答"没有相关证据"，不编造。

> **大白话**：可以对评论数据自由提问，回答必须带"出处"（引用哪几条评论）；查不到就明说查不到。

---

## 6. 导出报告（GWT-2 收尾）

```powershell
# 导出 HTML（默认）；再导出 Markdown 把 ?format=markdown 再执行一次
Invoke-RestMethod -Method POST -Uri "http://127.0.0.1:8765/api/v1/reports/$runid/export" -Headers @{ "X-Session-Token" = $token }
Invoke-RestMethod -Method POST -Uri "http://127.0.0.1:8765/api/v1/reports/$runid/export?format=markdown" -Headers @{ "X-Session-Token" = $token }
```

**预期结果**：每次导出生成一份报告文件（存 `data/reports/`，`format=html` / `format=markdown` 各导一次得到两种格式），含主题、结论、引用证据、覆盖声明与模拟数据标识。浏览器可直接打开 HTML 报告。

---

## 7. 运行记录与排障（可选）

| 端点 | 预期结果 |
|---|---|
| `GET /api/v1/runs/{run_id}` | 运行详情：状态、块进度、耗时、错误分类（如有） |
| `GET /api/v1/runs/{run_id}/page` | 运行详情网页版 |
| `GET /api/v1/runs/{run_id}/diagnostic` | 脱敏诊断信息（不含密钥与隐私字段） |

**预期结果**：失败运行能看到错误分类（如 `MODEL_RATE_LIMIT`）+ 脱敏后的真实原因摘要 + 重试次数（DEV-27 DEBT-06）。

---

## 8. 走查验收对照（FR-DEMO-001 GWT）

| # | 验收标准 | 本脚本对应步骤 | 预期 |
|---|---|---|---|
| 1 | 干净电脑按 README 安装启动，能加载模拟数据进主界面 | §1~§3 | ✅ |
| 2 | 已配置模型 API，执行脚本完成"导入→分析→证据→报告" | §3→§4→§6 | ✅ |
| 3 | 未配置模型 API，明确提示"需配置模型"，不生成新分析 | §1（不配 .env） | Fake 网关跑流程；Real 未配置时接口报错并提示，无缓存冒充 |
| 4 | 模拟数据持续显示"模拟数据"标识 | 全程 | `source_type=mock` 标识不可关闭 |
| 5 | 新用户无隐藏步骤、不需要真实直播账号 | 全程 | 仅命令行启动，其余浏览器操作 |

## 9. 已知边界（诚实声明）

- **无流式输出**：分析完成后一次性展示结果，无逐字流式（FEAT-02 在 P2 候选）
- **单轮问答**：不支持多轮追问（FR-QA-002 为 P1）
- **单用户本地场景**：无多租户/权限系统
- **效果评估基于模拟数据**：AI 效果指标（见 docs/09-evaluation-report.md）不代表真实直播效果
- **模型数据外发**：配置外部模型时，评论文本会发送到模型服务（最小必要文本）；未配置时数据不出本机（PRD SEC-004）
