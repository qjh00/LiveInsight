# SpecDD：DEV-02 领域模型与数据库迁移

> 规格驱动开发（Specification-Driven Development，先定可评审规格再写业务代码）文档。
> 适用任务：DEV-02。对应需求：FR-SES/IMP/ANL/SNP/RUN/DATA（数据基础）、NFR-REL-001/002。
> 状态：已评审，待实现。

## 1. 需求编号与适用范围

- **范围**：建立领域对象、SQLite 表结构（12 表）、Alembic 迁移、仓储端口契约与 P0 必需的 5 个仓储实现；启动时自动建库并迁移到最新版本。
- **不在范围**：CSV 导入解析（DEV-05）、分析链路（DEV-06+）、API/UI（DEV-03/04+）、旧数据库迁移、真实数据复制。

## 2. 输入输出

| 项 | 说明 |
|---|---|
| 输入 | `Settings.db_path`（SQLite 文件路径，默认 `data/liveinsight.db`）；领域对象（`CommentEvent` 等） |
| 输出 | 迁移后的数据库（含 12 张表与索引）；仓储方法返回的领域对象/统计值 |
| 副作用 | 启动时自动 `upgrade head`；失败则拒绝启动 |

## 3. 业务规则（确定性，由程序保证）

1. **时间权威**：所有过滤、排序、空档判断只用 `occurred_at`（epoch 秒，UTC）；`server_ts` 仅展示。
2. **范围语义**：自定义范围左闭右开 `[from_at, to_at)`；`from_at >= to_at` 拒绝。
3. **去重键**：有 `message_id` → `m:{channel_id}:{message_id}`；无 → `h:{channel_id}:{author_id}:{sha256(content_norm)[:16]}:{floor(occurred_at)}`；跨批次重复都折叠（`UNIQUE(session_id, dedup_key)`）。
4. **内容归一化**：NFKC + 去首尾空白 + 连续空白折叠，入库前计算；归一化后为空则拒绝该行。
5. **不可变快照**：`snapshots` 与 `snapshot_comments` 应用层禁止 UPDATE；删除仅随场次删除。
6. **单写者**：SQLite 单进程单写者；写事务短小；`WAL` + `busy_timeout` + `foreign_keys=ON`。
7. **领域纯净**：`domain/` 与 `ports/` 不得 import `sqlalchemy`/`fastapi`。

## 4. 异常与安全边界

| 场景 | 处理 | 错误码 |
|---|---|---|
| 启动迁移失败 | fail-closed，拒绝启动，不返回 app | `STARTUP_MIGRATION_FAILED` |
| 迁移版本不匹配（current ≠ head） | 拒绝启动 | `STARTUP_MIGRATION_MISMATCH` |
| 范围非法（`from_at >= to_at`） | 领域层抛 `DomainError` | `RANGE_INVALID` |
| 唯一约束冲突 | 仓储捕获并返回幂等结果（不新增），不抛给用户 | — |
| 旧数据库 | 不读取、不修改、不自动导入（REMOVE） | — |
| 真实数据 | 不写入测试/源码；演示用模拟或脱敏数据 | — |

## 5. 验收标准（来自 07-development-plan DEV-02）

1. 空目录启动时自动创建数据库并升级到最新迁移。
2. 表结构覆盖 P0 所需实体；`comments` 有 `UNIQUE(session_id, dedup_key)`。
3. 时间范围查询为左闭右开，`occurred_at` 为 epoch 秒（REAL 存储，整数秒语义）。
4. 仓储契约测试全部通过；领域层无 FastAPI/SQLAlchemy 导入。
5. 旧数据库不被读取、不被修改、不被自动导入。

## 6. TDD 测试设计（先红后绿）

### 6.1 领域单元测试 `tests/unit/test_domain_identity.py`
- `normalize_content`：全角转半角、空白折叠、None→空串、首尾去空白。
- `dedup_key`：有 message_id 用 m: 前缀；无 message_id 用 h: 前缀含 sha256[:16] 与 floor(occurred_at)；缺 author_id 用空串；同秒同内容同用户去重相同。
- `mask_author_name`：输出形如"用户A3F2"（用户 + 4 位十六进制），不同输入大概率不同。
- `detect_pii`：手机号/邮箱命中标记，纯文本不标记。

### 6.2 范围单元测试 `tests/unit/test_domain_ranges.py`
- 左闭右开：`from_at` 含、`to_at` 不含。
- `from_at >= to_at` 抛 `DomainError`。
- 非有限时间（NaN/inf）抛 `DomainError`。

### 6.3 架构门禁 `tests/unit/test_domain_purity.py`
- 用 `ast` 扫描 `domain/`、`ports/` 源码，断言不出现 `import sqlalchemy` / `import fastapi` / `from sqlalchemy` / `from fastapi`。

### 6.4 迁移集成测试 `tests/integration/test_migrations.py`
- 空库 `upgrade head` → 12 表存在，`comments` 有 `UNIQUE(session_id, dedup_key)`。
- 重复 `upgrade head` 幂等。
- `downgrade base → upgrade head` 可逆，表集合一致。
- `alembic_version` 被篡改后 `AlembicMigrationCheck` 返回失败。
- 迁移目标库为 `settings.db_path`（工作区内），不触碰旧项目路径。

### 6.5 仓储契约测试 `tests/contract/test_repositories.py`
- 场次：创建/查询/列表/更新/删除。
- 评论：批量插入幂等（同批重复折叠、跨批重复折叠）；左闭右开范围；`count_range`；`min_max_time`。
- 唯一约束：同 `(session_id, dedup_key)` 第二次不新增。
- 事务回滚：中途失败不留半截数据。
- 运行/快照：创建运行→写快照→`resolve(selection_keys)` 还原评论；未知 key 不返回。

### 6.6 回归
- DEV-01 全部 25 测试仍绿；`create_app` 空库自动迁移后 `/health` 正常；注入失败迁移检查仍被拒。

## 7. 变更记录

| 日期 | 变更 |
|---|---|
| 2026-12-05 | 初始规格，随 DEV-02 实现创建 |
