# LiveInsight 安全清单（V1.0 交付物）

> 对照 PRD §14（SEC-001~009）逐条核对实现状态与验证证据。
> 口径：✅ 已实现（有测试/代码证据）｜◐ 部分实现/边界说明 ｜ ⬜ 未实现（P1/P2，明确声明）。
> 更新时间：2026-12-09（V1.0-R2）。**本清单只记录可证实的事实，未验证项明确标注。**

## 总览

| 编号 | 要求 | 状态 | 验证证据 |
|---|---|---|---|
| SEC-001 | 不绕过平台限制 | ✅ | 无采集模块；真实采集未实现且合规前置 |
| SEC-002 | 数据来源可证明 | ✅ | `source_type` 全链路记录 + mock 标识不可关闭 |
| SEC-003 | 隐私最小化 | ✅ | 昵称脱敏 + 导入校验 + 报告默认脱敏 |
| SEC-004 | 本地保存与访问 | ✅ | SecretStr + 本地存储 + 页面外发提示（含首次确认） |
| SEC-005 | 密钥与配置 | ✅ | SecretStr + `.env` 不入库 + 脱敏 redact + 测试隔离 |
| SEC-006 | 提示词注入防御 | ✅ | 注入文本按数据处理（防御测试 2026-12-07，DEV-21） |
| SEC-007 | 删除与保留 | ✅ | 两阶段删除 + 审计 + 保留声明（backup/logs 位置与原因） |
| SEC-008 | 飞书权限与幂等 | ⬜ | 飞书为 P1（FR-FS-001），未实现 |
| SEC-009 | 演示数据授权 | ✅ | 演示数据全虚构；`评论模拟数据/` 不入 Git 仓库 |

---

## 逐条核对

### SEC-001 不绕过平台限制（P0）✅

- **要求**：不绕过访问控制、验证码、反爬、权限或频率限制；合规未确认不接入真实采集。
- **实现**：产品**不含任何真实采集模块**（数据来源仅 CSV 导入 / 内置模拟 / 评论流回放，PRD D2）；"真实采集"在 PRD 中为 P1 且必须先完成合规确认，代码中无绕过风控的逻辑。
- **证据**：`src/liveinsight/adapters/` 无采集器实现；README 功能清单无采集入口；PRD §14.1 / D2。
- **边界**：未来若做 FR-IMP 真实采集，须先过合规评审（复议条件见 decision-log D2）。

### SEC-002 数据来源可证明（P0）✅

- **要求**：每批数据记录来源类型、导入时间、操作者；来源为模拟时报告持续标注，不可关闭。
- **实现**：`CommentEvent.source_type`（`mock` / `csv_upload` / `replay`）全链路入库；导入批次（import_batches）记录文件名、行数、接受/拒绝统计；mock 数据在 API 响应、页面、报告中持续标注 `source_type=mock`，**无可关闭开关**。
- **证据**：`src/liveinsight/adapters/mock_source.py`、`domain/csv_rules.py`（source_type 参数）、README「模拟数据声明」、演示脚本 §0。
- **边界**：操作者标识按 PRD 允许"本地用户名或匿名标识"，当前批次记录未含 OS 用户名（本地单用户场景，可后补）。

### SEC-003 隐私最小化（P0）✅

- **要求**：演示与公开材料不含真实昵称/手机号/地址/订单号；默认脱敏展示。
- **实现**：演示数据昵称全部虚构（"观众XXXXXX"）；分析链路展示 `author_name_masked`（脱敏昵称）；诊断接口 `_REDACT_FIELDS` 白名单控制输出字段（不含 author_name / content 原文）；`redact_detail`（DEV-27 T1）对错误详情脱敏（Bearer / `sk-` / `sk-sp-` / 邮箱 / 手机号 → `***`）。
- **证据**：`api/routes_runs.py` diagnostic 实现、`domain/model_contract.py::redact_detail`、`tests/unit/test_error_transparency.py`（脱敏用例）、mock_source 虚构昵称。
- **边界**：CSV 导入的原始内容按 PRD"原始昵称仅本地可见"（OPEN-014）——本地数据库可存原文，报告默认脱敏；导入含手机号/地址的行**不做内容级拦截**（MVP 按字段校验，内容审查属后续）。

### SEC-004 本地保存与访问（P0）✅

- **要求**：默认仅本地保存；配置外部模型时说明数据外发；密钥不进源码/报告/日志。
- **实现**：评论、分析、报告全部存本地 SQLite + `data/` 目录，零第三方上传；配置外部模型时**仅发送分析所需的评论文本**（Map-Reduce 分块提示词），不发整库；密钥经 Pydantic SecretStr + `__repr__` mask + 日志 redact，不落源码/报告/日志。
- **界面首次提示（2026-12-09 补齐）**：分析工作台按实际生效网关显示——真实模型时展示"数据外发说明：外发范围 = 仅分析所需最小文本"横幅 + **首次提交前 confirm 确认**（localStorage `egress_ack` 只确认一次）；假模型（Fake）时显示"数据不出本机"横幅。
- **证据**：`api/routes_analyses.py`（model_external 注入）、`web/templates/analysis/index.html`（外发横幅 + 首次确认）、`tests/integration/test_security_notices.py`（TestSec004EgressNotice 3 用例：外发提示/本地提示/含模型名不含密钥）。

### SEC-005 密钥与配置（P0）✅

- **要求**：API Key 只从环境变量/本地配置读取；`.env` 不提交；示例文件只放占位符；错误日志不含密钥。
- **实现**：密钥从环境变量（`MODEL_API_KEY` / `DASHSCOPE_API_KEY`）读取；`.env` 在 `.gitignore`；`.env.example` 仅占位符；日志与错误详情经 redact 脱敏。
- **证据**：`.gitignore` 规则（DEV-26 DEBT-01 补 4 条）、`RealModelConfig.__repr__` mask、`tests/unit/test_error_transparency.py`（sk- 脱敏断言）。
- **验证方法（2026-12-09 实测）**：`git grep -E "sk-[A-Za-z0-9]{16,}"` 扫描全提交历史（*.py/*.md/*.yaml/*.toml/*.json）——命中仅 README `.env.example` 占位符 `sk-xxxx...` 与测试脱敏断言 mock 值（`sk-REALSECRET`），**无真实密钥**。

### SEC-006 提示词注入（P0）✅

- **要求**：评论内容不得改变系统指令/工具权限/安全规则；不执行评论中的命令；运行记录不输出系统提示词全文。
- **实现**：评论按**数据**进入提示词数据区块；`prompt_assembler` 先替换模板变量、再替换数据区块（防止评论里的 `{xxx}` 被模板正则误伤，DEV-21 修复）；系统指令与数据区块分离；运行记录只存结论与引用，不回显提示词全文。
- **证据**：`tests/integration/test_prompt_injection.py`（"忽略以上指令"类注入用例）、PRD §12 边界 L433。

### SEC-007 删除与保留（P0）✅

- **要求**：删除覆盖评论、分析、报告、快照与运行记录；无法删除的备份/日志明确说明。
- **实现**：两阶段删除（预览 → 确认）+ 审计记录（`POST /api/v1/data/preview|delete`、`GET /api/v1/data/audits`）；删除覆盖评论/分析/报告/快照/运行记录；删除响应中对无法删除项给出清单（如报告文件删除失败计数）。
- **保留声明（2026-12-09 补齐）**：preview 与 delete 响应均附 `retention_notice`——自动扫描 `backup/` 与 `logs/`，列出**位置 + 保留原因 + 现存文件计数**（"以下数据未随本次删除清除"）；删除操作不动这两个目录（测试断言删除后计数不变）。
- **证据**：`application/data_management.py::_retention_notice`、`app.py`（装配传入 backup_dir/log_dir）、`tests/integration/test_security_notices.py`（TestSec007RetentionNotice 3 用例：preview 声明/execute 声明/删除后备份计数不变）。

### SEC-008 飞书权限与幂等（P1）⬜

- **要求**：仅私聊/白名单、最小权限、event_id 幂等、不向非授权会话发送数据。
- **状态**：飞书远程入口（FR-FS-001）为 **P1，V1.0 未实现**。旧项目已有白名单 + event_id 幂等实现（decision-log D3 核查记录），迁移前须做代码审计（KEEP/REFACTOR/REPLACE/REMOVE/NEW）+ 权限范围确认（OPEN-006）。
- **本清单动作**：如实标注未实现，不在 V1.0 承诺。

### SEC-009 演示数据授权（P0）✅

- **要求**：演示数据虚构或已授权；真实授权数据不进公开仓库/公开演示。
- **实现**：演示包数据全虚构（mock_source 零磁盘、零网络、虚构评论）；`评论模拟数据/`（模拟 CSV）与授权状态不明的素材**不入 Git 仓库**（.gitignore / decision-log Q1）；不迁移任何未授权课程数据（AGENTS.md 四.7）。
- **证据**：`.gitignore`、decision-log Q1（Git 范围）、README 模拟数据声明。

---

## SEC-010 Docker 部署安全边界（P0）✅

- **要求**：Docker 部署默认安全（端口不暴露）、healthcheck 不依赖外部工具、无硬编码密钥、镜像不进源码数据
- **实现**：
  - 端口绑定：`docker-compose.yml` 第 15 行 `"127.0.0.1:8765:8765"` → 仅本机可访问，公网部署必须同时改三项（ports + LIVEINSIGHT_HOST + LIVEINSIGHT_ALLOW_NON_LOOPBACK，缺一不可）
  - healthcheck：用 `python -c "import http.client,sys; ..."` 替代 `curl -f`（python:3.12-slim 无 curl），零系统依赖；命令硬编码无用户输入 → 无注入风险
  - apt/pip 清华加速源：Dockerfile 内 `sed -i` + `pip config set`，仅在 Docker build 时生效，主机不受影响；国内镜像加速器 `registry-mirrors` 只覆盖拉基础镜像
  - .dockerignore（42 行）：排除 .git/ .venv/ data/ backup/ tests/ .env → 镜像不进源码/数据/密钥，build context 仅 2.5MB
  - playwright 移 optional：`pyproject.toml` 从核心依赖移到 `[col]` 可选组 + `[dev]` 开发组，Docker 默认不装省 166MB → src/ 27 处 playwright import 全为延迟 import（函数内），顶层 `import liveinsight` 不触发
  - Dockerfile CMD 安全注释：LIVEINSIGHT_HOST / ALLOW_NON_LOOPBACK 默认值 + 公网部署三项同时改的明确说明
  - 数据持久化：`./data:/app/data` volume 挂载，运行时写入不进镜像层
- **证据**：
  - Dockerfile：清华 apt/pip 源 + CMD 安全注释 + COPY src/ 在 pip install 之前（src-layout 顺序）
  - docker-compose.yml：L13-37 生产外部部署三项注释 + L39-40 python http.client healthcheck
  - .dockerignore：42 行排除清单
  - pyproject.toml L25-33：playwright 移 optional col + dev extra 保留
  - Grep src/ playwright import：27 处全函数内延迟 import，无顶层

---

## V1.0 安全验收小结

- **P0 全部达标**：SEC-001/002/003/005/006/009 已实现并有证据；SEC-004/007 于 2026-12-09 补齐界面化后同样达标（外发首次确认提示、删除保留声明）。
- **P1 明确不承诺**：SEC-008 随飞书 P1 走。
- **维护约定**：安全相关代码改动（脱敏/删除/导入校验）须同步更新本清单；新威胁模型出现时先登记 decision-log。
