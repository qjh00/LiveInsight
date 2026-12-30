# SpecDD：DEV-35 私有化部署 + 录屏评论提取（本轮增量 PRD / Spec + 技术方案）

> **规格驱动开发文档。**
> 适用任务：DEV-35「FR-ENT-001 私有化部署 + 对外 API」和「FR-IMP-004 录屏评论提取」。
> **状态**：规格草稿，等待产品负责人确认后进入开发。
> 上游文档：`docs/03-PRD.md` v0.6（已通过）、`docs/05-architecture.md` v0.6（已通过）、`docs/06-tech-selection.md` v0.1（已通过）。
> **本轮原则**：
> 1. 两个功能并行开发，但各自独立可验收
> 2. 优先复用现有能力（端口适配器模式、CommentEvent、ImportAppService、ModelGateway）
> 3. 不破坏任何既有功能——全量回归测试零退化
> 4. 不扩大范围——规格明确的非目标绝不碰

---

## 0. 前置确认记录（产品负责人 2026-12-14 回答）

### 0.1 FR-ENT-001 私有化部署 + API

| 决策项 | 选择 | 理由 |
|--------|------|------|
| 私有化语义 | **A. 私有化部署**（企业离线部署，支持本地 LLM） | 数据不出域 |
| API 范围 | **对外 REST API**（供外部系统调用分析能力） | — |
| 鉴权机制 | **需要独立的 API Key 鉴权**（区别于内部启动令牌） | 安全硬约束 |

### 0.2 FR-IMP-004 录屏评论提取

| 决策项 | 选择 | 理由 |
|--------|------|------|
| 技术路线 | **C. 混合方案**：OCR 主路径 + VLM 降级 | 成本与准确率平衡 |
| 合规约束 | **只做本地处理，不上传第三方** | 安全硬约束 |
| 前端需求 | **需要界面** | 文件上传 + 提取预览 |
| POC 策略 | **接受先做 POC 验证可行性** | 低风险起步 |
| 准确率预期 | **接受 70-90%**（低于实时采集 99%+） | — |

### 0.3 通用决策

| 决策项 | 选择 |
|--------|------|
| 开发模式 | 并行开发，两个功能各自独立可验收 |
| 模型调用 | 所有外部 API 调用先报预算、获批准再执行 |

---

## 第一部分：FR-ENT-001 私有化部署 + 对外 API

## 1. 现状与差距分析

### 1.1 已具备能力（好消息）

| 组件 | 状态 | 说明 |
|------|------|------|
| 模型网关 OpenAI 兼容 | ✅ 已就绪 | `RealModelGateway` 支持任意 `MODEL_BASE_URL`，改一个环境变量即可接 vLLM/Ollama 等本地私有化 LLM |
| 端口适配器架构 | ✅ 已就绪 | 业务层只认 Protocol，切换实现零改动 |
| 配置环境变量化 | ✅ 已就绪 | `Settings` 覆盖了 host/port/model/db 等所有可配置项 |
| 安全中间件 | ✅ 已就绪 | `SecurityMiddleware` 已有写端点令牌校验 + Origin 白名单 |
| 模块化装配 | ✅ 已就绪 | `create_app()` 工厂模式，各服务独立注入 |
| 数据库可换 | ✅ 技术可行 | SQLite → Postgres 只需改 `engine.py` 的连接串，SQLAlchemy Core 兼容 |

### 1.2 缺失能力（需新增）

| 组件 | 状态 | 影响 |
|------|------|------|
| 对外 API Key 鉴权 | ❌ 缺失 | 当前只有启动令牌（重启失效、单令牌），无法支持多外部调用方 |
| API 速率限制 | ❌ 缺失 | 被滥用会打爆本地 LLM 资源 |
| API 调用审计 | ❌ 缺失 | 无法追踪外部调用 |
| 运维文档 + Dockerfile | ❌ 缺失 | 企业客户无法一键部署 |
| 数据库连接串配置化 | ⚠️ 部分 | 目前只支持 SQLite 单文件路径，需扩展 |
| 并发连接限制 | ❌ 缺失 | 本地 LLM 并发能力有限 |

---

## 2. 需求编号与适用范围

### 2.1 功能变更总表

| 事项 | 类型 | 涉及变更物 | 任务 |
|------|------|-----------|------|
| API Key 仓储 + 应用服务 | **NEW** | `domain/api_key_rules.py`、`application/api_keys.py`、`adapters/db/repositories_api_keys.py` | ENT-T1 |
| API Key 管理 API | **NEW** | `api/routes_api_keys.py` | ENT-T1 |
| API Key 鉴权中间件/依赖 | **NEW** | `api/deps.py`（新增 `require_api_key`） | ENT-T1 |
| 速率限制 | **NEW** | `domain/rate_limiter.py`（内存滑动窗口） | ENT-T2 |
| 调用审计 | **NEW** | `adapters/db/alembic/versions/0012_api_audit.py`（审计表）、`application/api_audit.py` | ENT-T3 |
| 私有化部署文档 | **NEW** | `docs/DEPLOYMENT_PRIVATE.md`（运维手册） | ENT-T4 |
| Dockerfile + docker-compose | **NEW** | `Dockerfile`、`docker-compose.yml`、`.dockerignore` | ENT-T4 |
| 数据库可配置化 | **MODIFY** | `config.py`（新增 DB_URL）、`adapters/db/engine.py`（支持 Postgres/MySQL） | ENT-T5 |
| 现有路由叠加 API Key 鉴权 | **MODIFY** | 各 `routes_*.py`（写端点叠加 `require_api_key` 依赖） | ENT-T1 |

### 2.2 非目标（本轮明确不做）

| 非目标 | 原因 | 重启条件 |
|--------|------|---------|
| 用户注册/登录系统 | 产品定位是单用户工具，不做多租户 | 企业客户明确要求多用户时 |
| OAuth2 / JWT 完整令牌体系 | 对 MVP 过度设计 | API 接入方 > 5 个时 |
| Kubernetes / Helm Chart | 超出 MVP 运维复杂度 | 企业客户明确有 K8s 需求时 |
| LLM 模型量化 / 加速 | 属于模型服务层优化，不在本项目 scope | 性能瓶颈实测后 |
| SaaS 化多租户 | 与"私有化部署"定位矛盾 | 产品方向变更 |

---

## 3. 业务规则

### 3.1 API Key 管理（BR-ENT 系列）

| 编号 | 规则 | 说明 |
|------|------|------|
| **BR-ENT-001** | API Key 由启动令牌（X-Session-Token）保护的写端点创建/删除 | 防止未授权管理 Key |
| **BR-ENT-002** | API Key 格式：`li_` 前缀 + 32 字符随机串（`secrets.token_urlsafe(24)`） | 可识别 + 密码学安全 |
| **BR-ENT-003** | API Key 存储：SHA-256 哈希 + salt 入库，永不明文落库 | 安全底线 |
| **BR-ENT-004** | API Key 比较：用哈希值恒定时间比较（`hmac.compare_digest`） | 防时序攻击 |
| **BR-ENT-005** | API Key 元数据：name（用户备注）、created_at、last_used_at、expires_at（可选）、is_active、rate_limit_override（可选） | 可审计 |
| **BR-ENT-006** | API Key 默认不限速率，但全局有兜底限制（100 req/min） | 灵活 + 安全兜底 |
| **BR-ENT-007** | 单次最多 5 个有效 API Key | 防止 Key 爆炸 |
| **BR-ENT-008** | 禁用/过期 API Key 立即返回 401 | — |

### 3.2 对外 API 契约（API-ENT 系列）

| 编号 | 规则 | 说明 |
|------|------|------|
| **API-ENT-001** | 鉴权头：`Authorization: Bearer <api_key>` | 标准 REST 风格 |
| **API-ENT-002** | 鉴权失败：401 + `{"code": "AUTH_API_KEY_INVALID", ...}` | — |
| **API-ENT-003** | 速率限制触发：429 + `Retry-After` 头 + `{"code": "RATE_LIMITED", ...}` | — |
| **API-ENT-004** | 公开 API 路径前缀：`/api/v1/` | 版本化 |
| **API-ENT-005** | 所有对外 API 响应体统一 JSON 格式：`{"code": "OK", "data": {...}}` 或 `{"code": "ERROR_CODE", "message": "...", "detail": {...}}` | 契约稳定 |

### 3.3 私有化部署（DEPLOY 系列）

| 编号 | 规则 | 说明 |
|------|------|------|
| **DEPLOY-001** | 支持两种数据库：SQLite（默认）和 Postgres（可选） | 通过 `DB_URL` 切换 |
| **DEPLOY-002** | 本地 LLM 接入只需配置 `MODEL_BASE_URL`（指向 vLLM/Ollama 等的 `/v1` 端点） | 零代码改动 |
| **DEPLOY-003** | 环境变量配置通过 `.env` 文件或系统环境变量，不硬编码 | — |
| **DEPLOY-004** | 数据目录（`LIVEINSIGHT_DATA_DIR`）可挂载为 Docker volume | 持久化 |
| **DEPLOY-005** | 默认仍绑定 127.0.0.1，生产部署显式设置 `LIVEINSIGHT_ALLOW_NON_LOOPBACK=true` | 安全默认 |

---

## 4. 对外 API 端点清单

### 4.1 核心业务 API（新增对外暴露）

| 方法 | 路径 | 功能 | 鉴权 | 复用现有服务 |
|------|------|------|------|-------------|
| POST | `/api/v1/import/{session_id}` | 上传文件导入评论 | API Key | `ImportAppService` |
| POST | `/api/v1/sessions` | 创建新 Session | API Key | `SessionAppService` |
| GET | `/api/v1/sessions/{id}` | 查询 Session 详情 | API Key | `SessionAppService` |
| GET | `/api/v1/sessions` | 列出所有 Session | API Key | `SessionAppService` |
| POST | `/api/v1/analyze/{session_id}` | 触发主题分析 | API Key | `AnalysisAppService` |
| GET | `/api/v1/runs/{run_id}` | 查询运行状态 | API Key | `RunRecordService` |
| POST | `/api/v1/qa/{session_id}` | 提交自然语言问答 | API Key | `QAAppService` |
| GET | `/api/v1/runs/{run_id}/report` | 获取分析报告 | API Key | `ReportAppService` |
| GET | `/api/v1/comments/{session_id}` | 查询评论（时间范围过滤） | API Key | `CommentRepository` |

### 4.2 API Key 管理端点（仍由启动令牌保护）

| 方法 | 路径 | 功能 | 鉴权 |
|------|------|------|------|
| POST | `/api/internal/api-keys` | 创建 API Key | 启动令牌 |
| GET | `/api/internal/api-keys` | 列出所有 Key | 启动令牌 |
| DELETE | `/api/internal/api-keys/{key_id}` | 删除/禁用 Key | 启动令牌 |
| POST | `/api/internal/api-keys/{key_id}/rotate` | 轮换 Key | 启动令牌 |

> **设计理由**：API Key 管理端点属于"系统级运维操作"，继续受启动令牌保护。对外 API 只接受 API Key。两层令牌各司其职。

---

## 5. 数据结构变更

### 5.1 新增表：`api_keys`（Alembic 0012）

| 字段 | 类型 | 约束 | 说明 |
|------|------|------|------|
| key_id | TEXT | PRIMARY KEY | 内部 UUID |
| name | TEXT | NOT NULL | 用户备注名 |
| key_hash | TEXT | NOT NULL, UNIQUE | SHA-256(salt + api_key) |
| key_prefix | TEXT | NOT NULL | `li_xxxx...`（前缀部分，方便展示） |
| is_active | INTEGER | NOT NULL DEFAULT 1 | 1=启用 0=禁用 |
| expires_at | REAL | NULL | epoch 秒，NULL=永不过期 |
| rate_limit_override | INTEGER | NULL | NULL=用全局默认 |
| created_at | REAL | NOT NULL | — |
| last_used_at | REAL | NULL | — |

### 5.2 新增表：`api_audit_logs`（Alembic 0012）

| 字段 | 类型 | 约束 | 说明 |
|------|------|------|------|
| audit_id | TEXT | PRIMARY KEY | — |
| api_key_id | TEXT | NOT NULL | 外键 → api_keys |
| method | TEXT | NOT NULL | GET/POST/... |
| path | TEXT | NOT NULL | 完整请求路径 |
| status_code | INTEGER | NOT NULL | 200/401/429/... |
| duration_ms | INTEGER | NOT NULL | 处理耗时 |
| model_id | TEXT | NULL | 如调用了模型 |
| error_code | TEXT | NULL | — |
| created_at | REAL | NOT NULL | — |

### 5.3 Settings 新增字段

```python
# config.py 新增
db_url: str | None = Field(default=None, validation_alias="DB_URL")
# 非空时优先用 DB_URL，否则用 sqlite 的 db_path

api_rate_limit_global: int = Field(default=100, validation_alias="API_RATE_LIMIT_GLOBAL")
# 全局兜底速率限制（req/min）
```

---

## 6. 验收标准（Given-When-Then）

### ENT-AC-01：API Key 创建与鉴权

```
Given 服务已启动，持有启动令牌
When POST /api/internal/api-keys { "name": "test" } 并携带 X-Session-Token
Then 返回新创建的 api_key（只展示一次明文），数据库存储哈希

Given 持有有效 API Key
When POST /api/v1/import/{session_id} 携带 Authorization: Bearer li_xxx
Then 请求正常处理，api_keys.last_used_at 被更新

Given API Key 已禁用
When 用该 Key 调用 /api/v1/analyze/{session_id}
Then 返回 401 AUTH_API_KEY_INVALID
```

### ENT-AC-02：速率限制

```
Given 全局速率限制为 100 req/min
When 同一 API Key 在 1 分钟内发起第 101 次请求
Then 返回 429 RATE_LIMITED + Retry-After 头
```

### ENT-AC-03：私有化部署

```
Given 客户的本地 LLM 服务在 http://192.168.1.100:8000/v1
When 设置 MODEL_BASE_URL=http://192.168.1.100:8000/v1 和 MODEL_NAME=qwen2.5-72b
Then 主题分析正常执行，请求只发往内网地址

Given DB_URL=postgresql://user:pwd@host:5432/liveinsight
When 启动应用
Then 使用 Postgres 而非 SQLite，功能全部正常
```

---

## 第二部分：FR-IMP-004 录屏评论提取

## 7. 现状与差距分析

### 7.1 已具备能力（好消息）

| 组件 | 状态 | 说明 |
|------|------|------|
| CommentEvent 统一模型 | ✅ 已就绪 | 所有来源适配器统一输出 CommentEvent |
| ImportAppService 入库链路 | ✅ 已就绪 | 创建批次 → 逐行入库 → 去重 → 批次收尾 |
| ImportDispatcher 分派模式 | ✅ 已就绪 | 可扩展新格式适配器 |
| 真实采集（WebSocket） | ✅ 已就绪 | 已实现三平台解析器 + CollectorPool |

### 7.2 完全缺失能力（需从零新增）

| 组件 | 状态 | 说明 |
|------|------|------|
| 视频抽帧 | ❌ 无 OpenCV 依赖 | 需要引入 opencv-python-headless |
| OCR 引擎 | ❌ 无 | PaddleOCR 本地方案（重依赖，~500MB 模型） |
| 评论区定位 | ❌ 无 | 确定视频中哪部分是评论区（模板匹配/YOLO） |
| VLM 多模态降级 | ❌ 无 | 需要多模态 API 接入 |
| 滚动去重 | ❌ 无 | 评论滚动过程中同一内容多帧出现，需去重 |
| 时间戳映射 | ❌ 无 | 视频帧时间 → 评论发生时间 |
| 前端视频上传界面 | ❌ 无 | — |

### 7.3 可行性评估（E3，需 POC 验证）

| 环节 | 难度 | 成本 | 风险 |
|------|------|------|------|
| 视频抽帧 | 低 | 零 | OpenCV 成熟稳定 |
| 评论区定位 | 中 | 低 | 固定分辨率模板匹配可行，动态布局需要 YOLO |
| OCR 识别 | 中 | 低 | PaddleOCR 中文识别准确率 90%+，本地离线 |
| 滚动去重 | 中 | 零 | 文本相似度（SimHash）+ 时间窗口去重 |
| 时间戳映射 | 低 | 零 | 用户指定视频开始时间即可线性映射 |
| VLM 降级 | 高 | 高 | 多模态 API token 消耗大 |

---

## 8. 需求编号与适用范围

### 8.1 功能变更总表

| 事项 | 类型 | 涉及变更物 | 任务 |
|------|------|-----------|------|
| 视频提取端口协议 | **NEW** | `ports/video_extractor.py` | VID-T1 |
| OpenCV 抽帧服务 | **NEW** | `adapters/extractor/frame_extractor.py` | VID-T1 |
| 评论区定位 | **NEW** | `adapters/extractor/region_detector.py` | VID-T2 |
| PaddleOCR 适配器 | **NEW** | `adapters/extractor/ocr_adapter.py` | VID-T2 |
| VLM 降级适配器 | **NEW** | `adapters/extractor/vlm_fallback.py` | VID-T3 |
| 滚动去重服务 | **NEW** | `domain/dedup.py`（纯函数 SimHash） | VID-T2 |
| 视频导入应用服务 | **NEW** | `application/video_import.py` | VID-T4 |
| 视频导入 API | **NEW** | `api/routes_video_import.py` | VID-T4 |
| 前端上传页面 | **NEW** | `web/templates/video_import/index.html` | VID-T5 |
| ImportDispatcher 扩展 | **MODIFY** | `adapters/import_dispatcher.py`（不直接扩展，视频有独立入口） | VID-T4 |
| pyproject.toml 新增依赖 | **MODIFY** | `opencv-python-headless`、`paddleocr`（可选，通过 extras 安装） | VID-T1 |

### 8.2 非目标（本轮明确不做）

| 非目标 | 原因 | 重启条件 |
|--------|------|---------|
| 自动评论区检测（AI 定位） | POC 阶段先用用户手动标注坐标 | 手动标注体验差、用户量大 |
| 视频实时提取 | MVP 限定离线文件 | 产品定位变化 |
| 音频提取（语音→文字） | 不在"录屏评论"范围内 | 用户明确需求 |
| 弹幕视频文件自动下载 | 涉及平台协议，与真实采集重复 | — |
| GPU 加速 OCR | 本地 CPU PaddleOCR 够用，GPU 增加部署复杂度 | 实测 CPU 性能不满足 |

---

## 9. 业务规则

### 9.1 视频导入流程（BR-VID 系列）

| 编号 | 规则 | 说明 |
|------|------|------|
| **BR-VID-001** | 输入格式：`mp4`、`mov`、`flv`（通过 OpenCV 支持的所有格式） | — |
| **BR-VID-002** | 单文件上限：2GB、时长上限 4 小时 | 防止资源耗尽 |
| **BR-VID-003** | 用户需提供：视频文件 + 直播间开始时间戳 + 评论区坐标（x, y, w, h） | MVP 先用手动标注，后续可做自动检测 |
| **BR-VID-004** | 抽帧策略：默认每秒 2 帧（足够捕获滚动评论，避免帧爆炸） | 1 分钟 = 120 帧，4 小时 = 28800 帧 |
| **BR-VID-005** | OCR 只在"评论区"子图上执行，不在全帧上执行 | 减少噪声 + 提升速度 |
| **BR-VID-006** | OCR 置信度 < 0.5 的帧标记为"不可靠"，不入库但计入覆盖声明 | — |
| **BR-VID-007** | OCR 失败帧占比 > 50% → 整批导入失败，返回错误详情 | 用户体验 |
| **BR-VID-008** | VLM 降级触发条件：OCR 返回空或置信度 < 0.3 时，该帧再走 VLM | 节省成本，只在必要时调用 |
| **BR-VID-009** | 滚动去重：同一评论 SimHash 相似度 > 0.85 且时间窗口内（60s）视为重复，只保留首次出现 | — |
| **BR-VID-010** | 时间戳映射：`comment_occurred_at = video_start_time + frame_index / fps` | 线性映射，用户提供开始时间即可 |
| **BR-VID-011** | 输出统一 CommentEvent，source="video"、source_type="video_extract" | 复用现有分析链路 |
| **BR-VID-012** | 全程本地处理：OCR 在本地 CPU/GPU 执行，视频文件不传第三方（VLM 调用除外，显式告知） | 合规硬约束 |
| **BR-VID-013** | VLM 调用需用户显式勾选确认，默认关闭（省成本） | — |

### 9.2 覆盖声明（与 PRD 一致）

| 编号 | 规则 | 说明 |
|------|------|------|
| **BR-VID-014** | 视频来源的评论必须在报告中标注"来源：录屏提取（OCR）"，并声明"准确率约 70-90%，建议与实时采集交叉验证" | 不误导用户 |
| **BR-VID-015** | 覆盖声明必须包含：抽帧密度、OCR 失败帧占比、VLM 降级帧占比、去重前后评论数 | 确定性程序计算 |

---

## 10. 技术方案

### 10.1 架构总览

```
视频文件
    │
    ▼
[FrameExtractor] ← OpenCV 抽帧（每秒2帧）
    │
    ▼
[RegionDetector] ← 用户提供坐标 → 裁剪评论区子图
    │
    ▼
[OCRAdapter] ← PaddleOCR 本地识别（主路径）
    │
    ├─ 置信度 ≥ 0.5 → [Deduplicator] → CommentEvent
    │
    └─ 置信度 < 0.5 且用户勾选了VLM
         │
         ▼
      [VLMFallback] ← 多模态大模型识别（降级路径）
         │
         ▼
      [Deduplicator] → CommentEvent
    │
    ▼
[Deduplicator] ← SimHash 滚动去重
    │
    ▼
[CommentEvent 列表]
    │
    ▼
[ImportAppService.import_events()] ← 复用现有入库链路
    │
    ▼
数据库 + ImportBatch 记录
```

### 10.2 新增文件/目录

```
src/liveinsight/
├── ports/
│   └── video_extractor.py          # 端口协议
├── adapters/extractor/
│   ├── __init__.py
│   ├── frame_extractor.py          # OpenCV 抽帧
│   ├── region_detector.py          # 评论区裁剪
│   ├── ocr_adapter.py              # PaddleOCR 封装
│   └── vlm_fallback.py             # VLM 多模态降级
├── domain/
│   └── dedup.py                    # SimHash 去重纯函数
├── application/
│   └── video_import.py             # 视频导入编排
└── api/
    └── routes_video_import.py       # API 端点
```

### 10.3 端口协议（`ports/video_extractor.py`）

```python
@runtime_checkable
class FrameExtractor(Protocol):
    """视频抽帧：video_path → 帧图像迭代器。"""
    def extract(self, video_path: Path, fps: float = 2.0) -> Iterator[Frame]: ...

@runtime_checkable
class TextDetector(Protocol):
    """文本检测：frame + region → TextBlock 列表。"""
    def detect(self, frame: np.ndarray, region: Region) -> list[TextBlock]: ...
```

### 10.4 关键依赖

```toml
# pyproject.toml 新增
[project.optional-dependencies]
video = [
    "opencv-python-headless>=4.8.0",
    "paddleocr>=2.7.0",       # 本地 OCR（~500MB 模型，首次运行自动下载）
    "paddlepaddle>=2.5.0",    # PaddleOCR 依赖
]
vlm = [
    "httpx",                  # 已有
]
```

> **POC 阶段建议**：先只装 `opencv-python-headless`，用 `pytesseract`（~50MB）做快速 OCR 验证；POC 可行后再切换到 PaddleOCR（准确率更高）。

---

## 11. 验收标准（Given-When-Then）

### VID-AC-01：POC 验证（前置任务）

```
Given 有授权录屏样本（≥ 5 段不同场次）
When 用 OpenCV + PaddleOCR 处理
Then 人工标注 ≥ 100 条真实评论做基准，计算：
     - 召回率（recall）= 提取到的真实评论 / 真实评论总数
     - 精确率（precision）= 真实评论 / 提取到的评论总数
     - F1 = 2 × P × R / (P + R)
     目标：F1 ≥ 0.7（低于则需优化或放弃）
```

### VID-AC-02：基本流程

```
Given 有一个 mp4 录屏文件 + 开始时间戳 + 评论区坐标
When POST /api/v1/video-import/{session_id} 上传视频并提供参数
Then 返回 batch_id，ImportBatch 记录 source_type="video_extract"
     最终入库的 CommentEvent 列表 source="video"、source_type="video_extract"
```

### VID-AC-03：滚动去重

```
Given 一段 60 秒视频，同一条评论在滚动过程中出现 10 帧
When 执行去重
Then 只保留 1 条 CommentEvent，occurred_at = 首次出现时间
```

### VID-AC-04：覆盖声明

```
Given 视频导入完成
When 查看该 Session 的覆盖声明
Then 包含以下字段：
     - extract_method: "ocr" 或 "ocr+vlm"
     - frame_count: 总抽帧数
     - ocr_success_rate: OCR 成功帧占比
     - vlm_fallback_count: VLM 降级帧数
     - dedup_removed: 去重消除的评论数
     - final_count: 最终入库评论数
     - accuracy_warning: "录屏提取准确率约 70-90%..."
```

### VID-AC-05：合规安全

```
Given 开启 VLM 降级
When 用户未显式勾选确认
Then VLM 路径不执行，所有失败帧标记为 unreliable

Given 视频文件正在处理
When 查看进程网络活动
Then 仅当执行 VLM 降级帧时才发出外网请求；OCR 全在本地
```

---

## 12. 任务清单（开发顺序）

### 12.1 FR-ENT-001 私有化部署

| 任务 | 依赖 | 类型 | 验收 |
|------|------|------|------|
| ENT-T1: API Key 系统（数据模型 + 仓储 + 应用服务 + 路由） | 无 | SpecDD + TDD | API Key 完整 CRUD + 鉴权生效 |
| ENT-T2: 速率限制 | ENT-T1 | SpecDD + TDD | 超过阈值返回 429 |
| ENT-T3: 调用审计 | ENT-T1 | SpecDD + TDD | 所有 API 调用落库 |
| ENT-T4: Docker + 部署文档 | ENT-T1（最小可部署） | 工程 | `docker-compose up` 一键启动 |
| ENT-T5: 数据库可配置化 | 无 | 改造 | DB_URL 支持 Postgres |

### 12.2 FR-IMP-004 录屏评论提取

| 任务 | 依赖 | 类型 | 验收 |
|------|------|------|------|
| VID-T0: POC 可行性验证（前置） | 有授权录屏样本 | 验证 | F1 ≥ 0.7 |
| VID-T1: OpenCV 抽帧 + 端口协议 | VID-T0 通过 | SpecDD + TDD | 能抽出帧、单元测试通过 |
| VID-T2: PaddleOCR + SimHash 去重 | VID-T1 | SpecDD + TDD | OCR 识别准确率可测 |
| VID-T3: VLM 降级适配器 | VID-T1（可选） | SpecDD + TDD | OCR 失败帧正确降级 |
| VID-T4: 视频导入编排 + API 路由 | VID-T2 | SpecDD + TDD | 端到端视频文件→CommentEvent→入库 |
| VID-T5: 前端上传界面 | VID-T4 | Web | 上传 + 参数填写 + 进度展示 |

### 12.3 全量回归 + AI Evals

| 任务 | 依赖 | 验收 |
|------|------|------|
| REG-T1: 全量回归测试 | ENT-T1~T5 + VID-T1~T5 全部完成 | 0 退化 |
| REG-T2: 黄金集评估 | 新功能不影响既有 AI 输出 | 指标不退化 |

---

## 13. 风险与缓解

| 风险 | 影响 | 缓解 |
|------|------|------|
| PaddleOCR 首次下载 500MB+ 模型 | 部署耗时 | POC 阶段用 pytesseract；正式文档明确说明 |
| OpenCV 在 Windows 上视频解码兼容 | 部分 mp4 无法打开 | 推荐 H.264 编码；不支持格式明确报错 |
| 滚动去重 SimHash 误杀/漏杀 | 评论数不准 | 可调阈值（默认 0.85）；报告中披露去重统计 |
| 速率限制内存存储 | 服务重启丢失 | 不持久化；重启后限制重置（可接受） |
| 私有化部署 Postgres 兼容性 | SQL 方言差异 | 用 SQLAlchemy Core 避免原生 SQL；单元测试覆盖双库 |

---

## 14. 不做的事重申

1. **不**重写现有业务代码，只做增量添加
2. **不**修改现有 API 签名，新功能全部新路由
3. **不**引入用户注册/登录/JWT/OAuth2（MVP 体量不需要）
4. **不**自动做评论区检测（先用手动坐标标注，体验差了再迭代）
5. **不**做音频/语音提取（范围爆炸）
6. **不**将 VLM 作为默认路径（省成本 + 合规）

---

## 15. 待你确认的问题（最后一轮）

| # | 问题 | 选项 | 默认 |
|---|------|------|------|
| Q1 | OCR POC 先用轻量 pytesseract 验证还是直接上 PaddleOCR？ | A. tesseract（快，~50MB）<br>B. PaddleOCR（准，~500MB） | A |
| Q2 | 是否需要我先列出你机器上有哪些 Python 版本/可用视频样本再开始？ | A. 需要<br>B. 不需要，直接按规格推进 | B |
| Q3 | 私有化部署的 Postgres 支持是否本轮就做，还是先保证 SQLite 能跑 Docker 化？ | A. 都做<br>B. 先 SQLite Docker | B |
| Q4 | 你手里有授权录屏样本吗？需要我先帮你确认 OpenCV 能读取吗？ | A. 有，我自己能处理<br>B. 有，需要你帮我验证<br>C. 暂时没有，先做架构 | C |
