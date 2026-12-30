# DEV-28 Spec：可信度收尾轮（V1.0-R3，增量规格，待产品负责人评审）

> **状态**：⬜ 规格待评审（2026-12-09 编写）。**本规格评审通过前不写任何业务代码。**
> 编号：DEV-28（`docs/07-development-plan.md`）。来源：`docs/progress.md` V1.0-R2 交付检查遗留 + `docs/10-project-retrospective.md` §9 需求池 #1~#5。
> 范围经产品负责人 2026-12-09 认可（= 需求池 #1+#2+#3+#4，顺手带 #5）。

## 0. 背景与目标

V1.0-R2 交付检查判定"具备交付条件"，但 AI Evals 带 3 项改进项、QA 遗留 2 个 minor 缺陷。本轮目标：**把评估可信度与 QA（Quality Assurance，质量保证，此处指问答回答质量）收敛收尾**，为 EVAL-007 正式阈值设定和"上线前 qwen3.7-plus 最终测试"扫清障碍。

### 0.1 本轮范围

| 需求编号 | 来源 | 事项 | 预期改 | 验收方式 |
| --- | --- | --- | --- | --- |
| **REQ-28-01** | P4（需求池 #1） | 未知 session_id 提交分析返回 500 → 4xx 错误信封 | `src/liveinsight/api/routes_analyses.py`（或 AnalysisAppService 提交入口） | 先红后绿集成测试 |
| **REQ-28-02** | 需求池 #4（DEV-26 后续 5 遗留） | 评估基建补全：① QA 生成端 usage/逐题耗时留痕；② Judge（LLM-as-a-Judge，用大模型当评分员）逐条判定留档；③ 主题逐条判定明细输出；④ 拒答"无引用概括"检查项 | `scripts/eval_real_llm.py`、`scripts/eval_qa_support.py`、`scripts/eval_judge.py`、`scripts/eval_004_theme_coverage.py` | 单测先红后绿 + 产出文件核验 |
| **REQ-28-03** | 需求池 #2 | 数码电子品类退化定位（基于 REQ-28-02 明细）+ theme v5 提示词约束设计 | 分析记录 + `prompts/theme_map.v5.md`/`theme_merge.v5.md`（草案，不切 active） | 真实评估对比（§3.4 转正条件） |
| **REQ-28-04** | 需求池 #3 | QA 细节增补残余收敛（食品零食-01/02）+ 评分改"每题 2 轮保守 grade" | `prompts/qa_map.v5.md`/`qa_reduce.v5.md`（草案）+ `scripts/eval_qa_support.py` 评分逻辑 | 真实评估对比（§3.4） |
| **REQ-28-05** | P5（需求池 #5） | demo_check.ps1 写令牌获取修复（一键走查可用） | `scripts/demo_check.ps1` | 手动走查记录 |

### 0.2 编制依据

- `docs/progress.md`（V1.0-R2 修复轮 / AI Evals / 交付检查各节）、`docs/09-evaluation-report.md` §9（对比评估与改进项）
- `docs/decision-log.md`（模型策略-1、DEV-26 后续 1~9、theme-v4-门槛-1）
- `docs/10-project-retrospective.md` §9 需求池
- 现状代码：`routes_analyses.py`（提交入口无会话预校验）、页面令牌来自 `app.state.boot_token`（启动时生成）、`scripts/` 评估脚本 8 个

## 一、适用范围

仅评估工具链、QA 提示词（草案）、提交接口错误语义、演示脚本。**不改**分析管道（Map-Reduce 编排）、数据模型、页面交互、PRD 功能范围；v5 提示词未过评估不切 active（回滚=改 registry 指针）。

## 二、输入 / 输出

| 项 | 输入 | 输出 |
| --- | --- | --- |
| REQ-28-01 | POST `/api/v1/analyses/theme`（含不存在/空 session_id） | 4xx + 错误信封 `{code, message, stage, run_id, next_action}`；正常路径返回不变 |
| REQ-28-02 | 既有评估产物 JSON / 评估运行 | 新增留痕字段与明细文件：QA 每题 `usage`（token 用量）+ `duration_ms`；Judge 每条判定 `item_judgements`（逐条 supported/hallucinated + 理由）；主题逐主题 `topic_judgements`；拒答检查 `refusal_summary_flag` |
| REQ-28-03 | 数码电子品类逐主题明细（REQ-28-02 产出） | 退化根因分析记录（docs/09 报告补记或独立排查记录）+ theme v5 提示词草案 |
| REQ-28-04 | 食品零食-01/02 失败案例 + 20 题评估集 | qa v5 提示词草案 + 2 轮保守 grade 评分结果 |
| REQ-28-05 | 启动中的本地服务 | demo_check.ps1 全流程绿（或明确剩余限制） |

## 三、业务规则

1. **模型策略（决策 模型策略-1，产品负责人已确认理解）**：本轮开发期一切模型调用（含评估与 Judge）一律 **qwen3.8-flash**；**禁止使用 qwen3.7-plus**；历史文档/评估基线的 qwen3.7-plus 口径不改写、不与 flash 口径混比。
2. **评估对比口径**：v4→v5 改善判定在 **flash 口径内同条件对比**（v4 与 v5 都用 qwen3.8-flash 重跑同一评估集；qwen3.7-plus 历史数字仅作参照列示）。评分规则变化（2 轮保守 grade）时，新旧版本用**同一新规则重评**后再比。
3. **v5 转正条件（先定后测，不事后降标）**：
   - theme v5：数码电子 E003/E005 较 flash 口径 v4 改善，且其余品类无退化（E005 不升、E003/E004 不降）；
   - qa v5：20 题严格支持率 ≥ flash 口径 v4，且食品零食-01/02 至少 1 题收敛到 full；
   - 未达标不切 active，留档失败原因。
4. **成本红线（DEV-26）**：任何真实模型评估跑量前先报预算（flash 档单价），经产品负责人批准才执行；脚本必须留 usage（模型调用用量）痕迹。
5. **提示词规范**：v5 文件走 `prompts/<prompt_id>.v5.md` 命名 + registry 登记（先 `status: draft` 或登记后不切 active），变量白名单、禁内联业务数据；变更同步 changelog。
6. **P4 错误语义**：会话不存在 → HTTP 404 + `code=SESSION_NOT_FOUND`；session_id 空/格式非法 → 400 + `code=INVALID_SESSION_ID`；错误信封结构与全局异常处理器一致；不泄露内部堆栈。

## 四、异常与安全边界

1. 评估脚本输入校验沿用 DEV-27 T5 范式（报告缺品类即拒绝）；新增留痕字段缺省时降级为 `null` 不崩。
2. Judge 明细留档含评论原文摘录 → 仅存 `data/`（本地、.gitignore 忽略），不得进 prompts/ 或提交仓库。
3. demo_check.ps1 令牌获取失败时打印人工获取步骤（服务启动日志/页面 HTML），**不**为脚本开无鉴权后门接口。
4. 不改安全边界本体：同源写令牌（X-Session-Token）、CSRF、注入防御回归必须全绿。
5. 口径纪律：flash 口径评估结果标注 `model_id=qwen3.8-flash`，与历史 qwen3.7-plus 报告分节记录，不覆盖既有基线数字。

## 五、验收标准（真实测试证据，缺一不可）

| 编号 | 验收标准 | 证据 |
| --- | --- | --- |
| A-28-01 | 未知 session_id → 404、空 session_id → 400，错误信封完整；合法提交回归不变 | 先红后绿测试输出 |
| A-28-02 | 评估产物含 usage/逐题耗时/逐条判定/拒答概括检查四类新留痕，结构有单测锁住 | 单测输出 + 产出 JSON 抽查 |
| A-28-03 | 数码退化根因有逐主题判定明细支撑的分析记录；theme v5 按 §3.3 条件判定达标/不达标（如实记录） | 评估运行 JSON + 记录 |
| A-28-04 | qa v5 + 2 轮保守 grade 按 §3.3 条件判定；20 题零失败留痕 | 评估运行 JSON |
| A-28-05 | demo_check.ps1 一键走查全流程通过（或剩余限制如实标注并同步 README/demo-script 已知问题） | 走查输出 |
| A-28-06 | 全量回归双命令等效全绿（`uv run pytest` = `uv run python -m pytest`），零 failed；既有断言确需改动的逐条记录（decision-log） | 测试输出 |

## 六、TDD 测试设计（先红后绿；评估脚本逻辑必须有单测）

| 用例 | 层级 | 场景 | 期望 |
| --- | --- | --- | --- |
| test_submit_unknown_session_404 | integration | 提交 theme 分析，session_id 不存在 | 404 + `SESSION_NOT_FOUND` 信封（当前 500 → 红） |
| test_submit_empty_session_400 | integration | session_id 空串 | 400 + `INVALID_SESSION_ID` |
| test_submit_valid_session_unchanged | integration | 合法 session 提交 | 202 + run_id，行为不变（防回归） |
| test_qa_run_usage_fields | unit | 评估运行记录构建 | 含 usage/duration_ms 字段 |
| test_judge_item_judgements_schema | unit | Judge 明细序列化 | 逐条判定结构完整、缺省降级 null |
| test_refusal_summary_flag | unit | 拒答含"无引用概括"的样例 | `refusal_summary_flag` 正确触发 |
| （手动）demo_check 走查 | manual | 一键脚本 | 全流程绿或限制如实标注 |

## 七、非目标

不做：前端/流式输出、真实直播 CSV 补验（等授权样本，到位即插队）、EVAL-007 全量 100 题（可夜间挂机另行安排）、上线前 qwen3.7-plus 最终测试（上线门禁，届时执行）、多轮问答/飞书/监控。

## 八、待产品负责人确认

1. 本规格整体评审（尤其 §3.3 v5 转正条件与 §3.2 对比口径）。
2. 评估跑量预算（flash 档；按 §3.4 先报批后执行，估算数字随规格评审一并给出）。
