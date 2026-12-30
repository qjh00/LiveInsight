# DEV-31 Spec：多轮追问（SpecDD 规格 + TDD 测试设计）

> **状态**：草案，待产品负责人评审（2026-12-10）。**评审通过前不写业务代码。**
> 编号：DEV-31。需求编号：REQ-31-01。对应 PRD（产品需求文档）`docs/03-PRD.md` FR-QA-002（多轮追问，P1）、用户故事 US-015。
> 来源：PRD 排期建议"在 QA（问答）质量收敛（DEV-28 可信度收尾轮）完成后"——DEV-28 已完成（qa_map v5 已转正 active），触发条件成立。产品负责人 2026-12-10 确认四项关键决策：**隐式自动识别追问 / 复用首轮快照 / 做 Web 简单问答面板 / 上下文保留最近 3 轮**。

## 0. 背景与目标

- 现状：单轮问答（`/ask`、`POST /api/v1/qa/ask`）每问独立，无上下文。用户想连续追问（如先问"观众最关心什么"，再问"那价格问题呢"）时，系统不理解"那价格问题"的指代（指前一轮话题的省略说法），只能重新完整描述问题。
- 目标：同一场次（session，一场直播对应一条场次记录）+ 同一时间范围内的连续问答自动归入**问答线程**（thread，指连续问答串），追问自动携带最近 3 轮"问题 + 回答摘要"作为理解上下文；回答证据仍必须来自评论原文并通过引用校验（引用漂移（指回答引用了上一轮或编造的证据）被校验拦截）。
- 与核心产品价值的关系：多轮追问不改变"证据可核查"的定位——上下文只用于解析指代，不作为证据来源；所有结论仍附带可核查的原始评论引用。
- 非目标见 §七。

## 一、适用范围

| 改动点 | 改 / 不改 |
| --- | --- |
| `runs` 表新增 `thread_id`、`turn_no`、`question` 列（migration `0004_qa_thread`） | **改**（数据库结构变更，已按规矩提交评审） |
| `domain/qa_rules.py`：新增线程判定 + 上下文组装纯函数 | **改** |
| `application/qa.py`：`submit_qa` 线程归属判定；`execute_run` 追问分支（复用首轮快照 + 上下文透传） | **改** |
| `application/analysis_pipeline.py`：`run_qa_analysis` 签名增加可选 `conversation_context`，透传组装层 | **改** |
| `domain/prompt_assembler.py`：QA Map/Reduce 变量白名单增加 `conversation_context` | **改** |
| `prompts/qa_map.v6.md`、`prompts/qa_reduce.v6.md` + `prompts/registry.yaml` 登记 | **改**（v5 全文只增不减，评估达标前 v5 保持 active） |
| `api/routes_qa.py`：DTO 增加 `thread_id`/`turn_no`/`context_turns_used`/`thread_continued` 字段 | **改** |
| `application/im_commands.py`：回复文案标注"已关联前文 / 本轮为独立问答" | **改**（仅文案，命令语法不变） |
| Web：`web/templates/analysis/` 新增 QA 面板局部模板 + `index.html` 挂载 | **改** |
| 主题分析链路、导入、报告、删除、安全边界本体、模型 Schema（QAMapOutput/QAMergeOutput）、证据校验算法 | **不改** |

## 二、输入 / 输出

| 项 | 输入 | 输出 |
| --- | --- | --- |
| IM 追问 | `/ask <场次ID或别名> <问题>`（语法不变；隐式判定是否延续线程） | 回执文案标注"已关联前文（第 N 轮）"或"本轮为独立问答，不沿用前文"；后台执行后回发结果 |
| Web 提问 | QA 面板输入框 + 提交（带会话令牌） | 面板显示轮询进度 → 回答 + 证据引用 + 线程标注；追问历史按轮次展示 |
| HTTP 提交 | `POST /api/v1/qa/ask`（字段不变；服务端判定线程归属） | 响应增加 `thread_id`、`turn_no`、`context_turns_used`、`thread_continued` |
| HTTP 查询 | `GET /api/v1/qa/{run_id}` | 同上（提交与查询响应同构） |
| 上下文组装 | 线程内最近 3 条 `succeeded` 轮次的（question, answer_summary） | 确定性拼装的纯文本块，注入 `conversation_context` 模板变量 |

## 三、业务规则

1. **线程判定**（程序实现，确定性逻辑）：提交 QA（问答）时查同 `session_id` + 同 `from_at`/`to_at`（含双 None）最近一条 `run_type="qa"` 的运行记录，命中 → 继承其 `thread_id` 且 `turn_no = 该线程最大 turn_no + 1`；未命中 → 新建线程（`thread_id = thr_` + uuid[:12]，遵循既有 ID 前缀约定），`turn_no = 1`。
2. **范围变化即断开**：场次或时间范围任一不同 → 必定新开线程；回复明确提示"本轮为独立问答，不沿用前文"（对应验收 A-31-01-2）。
3. **上下文内容**：线程内最近 3 条 `succeeded`（成功）轮次的"问题 + 回答摘要"，按 `turn_no` 升序确定性拼装；失败/取消/中断/空轮次不进上下文；**不含**原始评论、昵称、证据键（selection_key，快照内评论的引用编号）。
4. **上下文用途约束**：`conversation_context` 仅用于解析指代（如"那价格问题呢"）；提示词新增硬约束——上下文不得作为证据来源，回答的证据键必须来自本轮快照评论。证据两层零信任校验（Map 阶段校验键属于当前块、Reduce 阶段校验键属于全量快照）不变，天然拦截引用漂移。
5. **快照复用**：追问（turn_no ≥ 2）跳过快照重建，直接复用线程首轮 run 的 `snapshot_id` 对应快照与快照评论投影；覆盖声明的所有数字仍由程序从快照元数据确定性计算，不信模型输出。首轮快照缺失（被删除）→ 降级为独立单轮并提示（§四）。
6. **线程深度上限**：线程最多 10 轮，第 11 轮拒绝提交，回执/报错提示"请开新线程（换时间范围或稍后再问）"。
7. **幂等**（idempotency，重复提交不产生重复结果）：沿用既有双轨——客户端显式 `request_id` 严格幂等不变；自动生成幂等键格式扩展为 `auto:qa:{session}:{from}:{to}:{q_hash}:{thread_id}:{turn_no}:{ts}`；同线程 + 同问题哈希（question hash，问题文本指纹）已有 queued/running → 短路返回已有 run。原有"同场同范围不同问题互不阻塞"语义不变。
8. **问题校验**：复用 `validate_question`（非空、去空白 ≥2 字、≤200 字），不新增规则。
9. **观测与流水**：追问 run 的四条标准流水（task_submitted/task_started/task_finished/task_replied）、观测字段（model_id、prompt_id、prompt_version、prompt_sha256、map 与 reduce 两套提示词版本）、attempts 回填、错误分类口径全部沿用；运行记录新增 `thread_id`/`turn_no`/`question` 可观测。
10. **多端一致**：终端、飞书、Web 三入口共用同一命令层/服务层，仅输入输出适配层不同，业务行为逐字一致（对应验收 A-31-01-5）。
11. **日志纪律**：`question` 与上下文摘要不写入日志正文（脱敏规则不变）；`thread_id`/`turn_no` 可记。

## 四、异常与安全边界

| 场景 | 行为 |
| --- | --- |
| 首轮快照被删除 | 降级为独立单轮处理（重新冻结快照），回复提示"前文快照缺失，本轮为独立问答"；不编造上下文 |
| 上下文缺失（如历史 run 无 question 记录） | 按可获取的轮次组装（不足 3 轮用现有轮次），完全无线程记录则按单轮处理并提示"未关联前文" |
| 追问问题非法（空/超长/太短） | HTTP 400 / IM 回执提示，不创建运行记录（沿用现状） |
| 线程超 10 轮 | 拒绝提交：HTTP 400 / IM 回执"线程已达 10 轮上限，请开新线程" |
| 引用漂移（AI 引用不在快照内的证据键） | 既有证据校验拦截，标记"证据不足"，不删除结论（沿用现状） |
| 追问 run 执行失败 | 按既有状态机落 failed + 错误分类；线程不受影响，下一轮可继续（上下文取 succeeded 轮次） |
| SQL 注入 | 上下文/问题全部走 SQLAlchemy 参数化查询；`conversation_context` 经模板变量白名单进入提示词，未知变量拦截 |
| XSS（Web 面板） | Jinja2 autoescape=True、禁用 `|safe`，问题与回答自动转义（沿用现状） |

## 五、验收标准（真实测试证据，缺一不可）

| 编号 | 验收标准 | 证据 |
| --- | --- | --- |
| A-31-01-1 | Given 已完成一轮问答，When 追问"那价格问题呢"，Then 回答限定当前场次与范围、正确解析指代，回复标注"已关联前文（第 N 轮）" | 测试输出 + 真机走查 |
| A-31-01-2 | Given 追问指定不同场次或时间范围，Then 开新线程并提示"本轮为独立问答"，回答不含前轮上下文 | 测试输出 |
| A-31-01-3 | Given 追问回答的每个证据键，Then 均在本轮快照内且通过引用有效性校验（有效引用计数口径不变） | 测试输出 |
| A-31-01-4 | Given 同线程重复提交相同问题（queued/running），Then 返回已有 run，不重复调用模型 | 测试输出 |
| A-31-01-5 | Given Web 面板与飞书/终端对同一线程提交相同追问，Then 三端业务行为逐字一致（仅展示形式不同） | 测试输出 + 走查 |
| A-31-01-6 | Given 上下文注入，Then 提示词中仅含最近 3 轮"问题+回答摘要"，不含评论原文与证据键 | 契约测试输出 |
| A-31-01-7 | Given 线程第 11 轮提交，Then 拒绝并提示开新线程 | 测试输出 |
| A-31-01-8 | Given 迁移 0004，Then `runs` 新增 3 列 + 既有数据与既有测试零回归 | 迁移测试 + 全量回归输出 |
| A-31-01-9 | 真机：飞书对同场次完成"首轮问答 + 一次追问"，追问正确解析指代且回发标注线程轮次（qwen3.8-flash，**先报预算获批后执行**） | 手动走查记录 |

## 六、TDD 测试设计（先红后绿：先写测试见红，再写实现转绿）

| 用例 | 层级 | 场景 | 期望 |
| --- | --- | --- | --- |
| test_thread_new_when_no_prior_run | unit | 无历史 run 提交 | 新建 `thr_` 线程，turn_no=1 |
| test_thread_continues_same_range | unit | 同场次同范围已有成功 run | 继承 thread_id，turn_no 递增 |
| test_thread_breaks_on_range_change | unit | 同场次不同时间范围 | 新线程，thread_continued=False |
| test_thread_breaks_on_session_change | unit | 不同场次 | 新线程 |
| test_thread_depth_limit_10 | unit | 第 11 轮 | 拒绝，错误提示含"新线程" |
| test_context_assembles_last_3_succeeded | unit | 线程 5 轮（含 1 轮 failed） | 取最近 3 条 succeeded 的问题+摘要，升序；failed 不进上下文 |
| test_context_excludes_comments_and_keys | unit | 上下文组装输出 | 不含评论原文、昵称、selection_key |
| test_context_empty_when_no_history | unit | 首轮 | conversation_context 为空串，不报错 |
| test_context_deterministic | unit | 同输入两次组装 | 输出逐字节一致 |
| test_submit_idempotent_same_question_in_thread | unit | 同线程同问题哈希重复提交（queued/running） | 返回已有 run_id |
| test_submit_different_question_not_blocked | unit | 同线程不同问题 | 新建 run（互不阻塞语义不变） |
| test_execute_followup_reuses_first_snapshot | integration | turn_no≥2 执行 | 快照 ID = 首轮快照 ID，不新建快照记录 |
| test_execute_followup_snapshot_missing_degrades | integration | 首轮快照被删 | 降级独立单轮 + 提示语，不抛异常 |
| test_execute_context_passed_to_pipeline | integration | 追问执行 | pipeline 收到 conversation_context（含上轮问题与摘要） |
| test_evidence_keys_stay_in_current_snapshot | integration | 追问 + 模型输出跨快照证据键 | 校验拦截，标记证据不足（A-31-01-3） |
| test_prompt_v6_template_contract | contract | qa_map.v6 / qa_reduce.v6 渲染 | `conversation_context` 变量通过白名单；缺变量/未知变量报错；v6 只增不减比对 v5 |
| test_registry_v6_entries | contract | registry.yaml 新增条目 | 字段齐全、sha256 与文件一致、v5 仍 active |
| test_api_qa_response_thread_fields | integration | POST /ask + GET /{run_id} | 响应含 thread_id/turn_no/context_turns_used/thread_continued |
| test_im_followup_reply_marks_thread | unit | IM 追问回执 | 文案含"已关联前文（第 N 轮）" |
| test_im_new_thread_reply_marks_independent | unit | IM 换范围提交 | 文案含"独立问答" |
| test_web_qa_panel_renders_and_asks | integration | Web 面板提交问题（带令牌） | 轮询出回答+引用+线程标注；追问历史按轮次展示 |
| test_web_qa_panel_escapes_xss | integration | 问题含 `<script>` | 页面转义输出，不执行 |
| （手动）飞书真机"首轮+追问"走查 | manual | 真实模型追问指代 | A-31-01-9 |

## 七、非目标（本轮不做）

- 跨场次追问、跨时间范围追问；AI 主动追问建议、追问意图分类；
- 流式输出、Agent 化多轮规划、超 3 轮上下文窗口、可配置上下文轮数；
- 追问专用提示词编辑器、后台改词；多用户对话隔离（本产品单用户）；
- 录屏/视频类回放与多轮的组合；对话导出/分享；线程管理（重命名/删除/分叉）；
- qa_map/qa_reduce 输出 Schema 变更（QAMapOutput/QAMergeOutput 不动）。

## 八、待产品负责人确认（2026-12-10 产品负责人已确认，均按推荐方案执行）

1. **问题原文落库**：✅ 已确认——`runs` 表新增 `question` 列（可空，仅 QA run 写入；日志仍不记问题原文）。
2. **线程判定口径**：✅ 已确认——"同场次同范围最近一条 QA run 延续线程"（含该 run 状态非 succeeded 也延续归属，上下文只取 succeeded 轮次）。
3. **Web 面板位置**：✅ 已确认——挂在分析页（`analysis/index.html`）底部问答区，随当前场次+范围联动。
4. **线程深度 10 轮 / 上下文 3 轮**：按已确认决策执行；如需调整仅改常量。

## 九、影响范围与风险

- 迁移 0004 仅加 3 列，不改既有列；SQLite 加列低风险，downgrade 删列。既有测试若断言 runs 响应严格相等需补新字段（预期影响面小，实现时逐一核对，不改预期语义）。
- 提示词 v6 采用"v5 只增不减"原则，切换 active 沿用 DEV-28 四指标门槛判定（EVAL-005/003/002/004 同口径不退化）；**评估未达标则 v6 保持实验版、v5 保持 active**，不影响主链路。
- 追问分支只在 `QAAppService.execute_run` 内新增条件分支，主题分析链路零改动；证据校验、覆盖声明、状态机复用原样。
- Web 面板范围风险：只做"提问/轮询/引用展示/追问历史"四件事，视觉优化与独立页不在本期（§七），避免范围膨胀。
- AI Evals（多轮指代解析正确率、追问回答支持率、引用漂移率）**先申报预算、产品负责人批准后**夜间低价时段 qwen3.8-flash 跑量，结果如实留档，未验证项明确标注。
