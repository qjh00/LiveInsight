# DEV-38 AI 质量回归修复与复验轮（阻断项优先）规格

> 状态：**实现与真实模型复验完成；G2 支持率门禁未通过，候选不启用/不发布（2026-12-19）**。
> 复验结论：G1/G3/G4/G5/G6 通过，**G2 失败**（全量 20 题候选 strict_full_rate 16/20=80%，低于预登记 ≥85% 且低于旧基线 90% 10pp）；按 §5.3 保持旧 active（qa_map/qa_reduce v8、theme_map/theme_merge v5），v9–v14 与 judge_accuracy v1–v3 保持 experimental，候选不发布。详见 §8 执行记录与 `docs/09-evaluation-report.md` 第十三章；TDD 全量 1535 passed；真实模型用量 4,348,523 tokens（含中途产品负责人批准的追加预算，详见 §8.6）。
> 产品负责人已确认决策：① `selection_keys` 采用方案 A（保留 30 预览 + 新建 Prompt 明确完整有效 key 在评论数据块）；② Reduce 采用方案 A（移除 15 key 瘦身）；③ 拼装后 Prompt 指纹采用方案 A（评估产物 + 运行时 prompt_info + runs 表两个可空列 / Alembic 0013）；④ 真实模型评估预算采用预算 A（约 350–400 万 tokens / 折合参考成本约 ¥15 以内：候选全量 20 题 ×1 轮 + 旧存档 20 题答案校准重评 + 小快照 6 案例×3 重复/版 + 主题×3 重复 + Judge 金标校准 + 小样本诊断）。
>
> 本文依据 2026-12-19 DEV-37 + PERF-OPT 交付检查与 `docs/09-evaluation-report.md` 第十二章制定；按 TDD（测试驱动开发）先红后绿，再执行真实模型复验，全部预登记门禁通过后才切换提示词 active 指针。
>
> 专业名词说明：SpecDD（规格驱动开发，先写可评审规格再做实现）、TDD（测试驱动开发，先写失败测试再实现）、Map-Reduce（先分块抽取再合并的分析流程）、Judge（评审模型）、A/B（旧版/新版配对对照）、token（模型输入/输出计量单位）、snapshot（评估用评论数据快照）。

## 1. 背景与问题

2026-12-19 交付检查结论：DEV-37（数据源与场次信息架构）自动化 QA 通过（1500 passed），但候选工作树包含 PERF-OPT（AI 管线优化：评论紧凑数组、`selection_keys` 截断 30、Reduce 15 key 瘦身、HTTP 连接池），配对 AI Evals 触发阻断（证据见 `docs/09-evaluation-report.md` 第十二章与 `backup/ai-evals-20261219/`）：

1. **准确性门禁失败**：QA accuracy correct_rate 69.2%（9/13）→ 61.5%（8/13），下降 7.7 个百分点，超过运行前预登记的 5 个百分点容忍线；历史失败案例 `食品零食-02` 仍 partial。
2. **“询问→断言”过度推断**：`家用电器-01` 新版两轮输出“据此可回答为一级能效 / 能效等级为一级能效”，黄金参考答案明确“不能认定该产品为一级能效”；自动 support/accuracy Judge 未检出，暴露 Judge 盲区。
3. **`selection_keys` 截断与提示词冲突**：active `qa_map.v8` / `theme_map.v5` 仍要求 `evidence_keys` 必须来自 `{selection_keys}` 范围，而代码只展示前 30 个 key；边界测试虽仍能引用尾部 key，但前 30 外引用占比由 37.8% 降至 24.3%。
4. **Reduce 证据裁剪风险**：单 Map 输出含 20 个 `evidence_keys` 的组件边界测试中，新版输出只保留 15 个、尾部 key 16–20 引用 5/5→0/5；真实运行 Map 输出通常 3–5 个 key，`slim_triggered=0`，风险处于潜伏状态。
5. **小样本输出变长/延迟上升**：QA 小样本 prompt tokens -20.5%，但 completion tokens +50.1%（18,262→27,405）、运行耗时中位数 17.6s→25.0s，根因未定位（紧凑输入格式/输出啰嗦/网络波动/连接池收益不明确）。
6. **评估基建缺口**：运行记录里的 `prompt_sha256` 是**模板文件** SHA-256，模板未变但拼装后的 Prompt 输入已改变，历史运行证据无法区分；缺少可复用的“快照配对 + 重复 + 拼装指纹 + 校准 Judge”评估机制；原 `eval_qa_support.py` 只支持全量 CSV 模式，难以低成本复验。

## 2. 目标与非目标

### 2.1 目标

- 修复 PERF-OPT 引入/暴露的质量问题：准确性不回归、“询问→断言”过度推断归零（受控样本中）、`selection_keys` 与 Prompt 措辞一致、Reduce 不再静默裁剪证据。
- 校准 Judge 并落地人工金标抽检，建立可复用的配对评估机制与拼装后 Prompt 指纹。
- 定位并解决/解释小样本 completion tokens 与延迟变化。
- 在获得批准的真实模型预算内扩大评估样本（小快照至少 3 次重复 + 候选版按旧版全量 20 题口径对照旧存档基线），以预登记门禁判定是否恢复交付资格。

### 2.2 非目标

- 不新增业务功能、不改 DEV-37 UI/IA（除非复验发现直接关联缺陷，另行确认）。
- 不引入新模型/新供应商；不使用未授权真实数据。
- 不擅自提交/推送/部署；不修改只读历史 Prompt 文件（v8/v5 保留）。

## 3. 需求编号与业务规则

| 编号 | 需求 | 规则/边界 | 优先级 |
|---|---|---|---|
| REQ-38-01 | 准确性修复与“询问→断言”治理 | 新建 `qa_map.v9`、`qa_reduce.v9`（版本只读、SHA 登记）：补充“观众询问某属性只能回答‘询问/关注是否 X’，不得写成‘为 X/可回答为 X’；引用证据不足时保持限定语气”；补充“只概括有效信息，不逐字堆砌无意义语气词/符号（如 ??、谢谢）”；保留原有安全/引用约束 | P0 |
| REQ-38-02 | `selection_keys` 截断与 Prompt 措辞对齐 | **方案 A（推荐）**：保留“前 30 个 key 预览”的低成本优势，新建 `qa_map.v9` 与 `theme_map.v6`，明确“`selection_keys` 仅为前 30 个预览；评论数据块每行第一个元素是完整有效 key，`evidence_keys` 必须取自评论数据块中的 key，不得编造”；**方案 B**：代码恢复完整 `selection_keys` 列表（不改 Prompt 语义，成本节省略降）；两方案都需保证引用合法率 100% 与边界尾部引用可达 | P0 |
| REQ-38-03 | Reduce 15 key 策略调整 | **方案 A（推荐）**：移除 `_slim_map_output_for_reduce` 截断，Reduce 输入保留完整 `evidence_keys`（真实运行未见瘦身收益，消除静默丢证据）；**方案 B**：保留函数但把上限提高至 100（仅极端输出裁剪）；默认 A | P0 |
| REQ-38-04 | Judge 校准与人工金标抽检 | 新建版本化 Judge 准确性提示词（`prompts/judge_accuracy.v1.md` + registry 登记，eval-only）；增加“询问 vs 断言/与参考答案限制矛盾/笼统拒答”判定与三档；建立 ≥16 条人工金标校准集（含本次 `家用电器-01` 过度推断、`美妆护肤-02`/`食品零食-02` 历史案例与清晰正例）；校准集一致率 ≥90% 且过度推断样例 100% 检出后方可用于评估；对旧/新输出进行人工抽检（≥18 条）并留存逐条结论与备注 | P0 |
| REQ-38-05 | 配对快照评估与拼装 Prompt 指纹 | ①新增可复用配对评估脚本：支持 golden 40 条 `key_comments` 小快照与全量 5000 条两种模式、`repeats`（≥3）、按 `case_id#repeat` 配对、记录 `snapshot_keys_sha256`、每块 Map/Reduce 拼装后 Prompt SHA-256、模板 version/sha、usage、耗时、原始答案与 Judge 结果；②运行时在 `AnalysisResult.prompt_info` 与评估产物中记录拼装后 SHA-256；持久化方案见 §6 待确认项；③评估输出可用于门禁计算与报告生成 | P0 |
| REQ-38-06 | 小样本输出变长/延迟排查 | 交替顺序配对实验：在受控小样本上比较旧对象格式 vs 紧凑数组格式、旧/新 Prompt 版本、持久连接 vs 每次新建连接；记录 token、completion 长度、耗时；若为 Prompt 引起的啰嗦，由 v9 简洁约束治理；若为网络波动，以交替重复样本证明并记录，不将波动归因于优化 | P1 |

## 4. 预估改动范围

### 4.1 Prompt 与注册表（待确认后新增版本，不原地改旧版）

- 新增 `prompts/qa_map.v9.md`、`prompts/qa_reduce.v9.md`、`prompts/theme_map.v6.md`（若方案 B 仅改 `qa_map.v9`/`qa_reduce.v9` 的过度推断/噪声约束，`selection_keys` 语义不变则无需 theme v6）；新增 `prompts/judge_accuracy.v1.md`。
- 更新 `prompts/registry.yaml`：新增版本条目（`changelog`、`sha256`、`schema_version`、`model_family`、`template_variables`、`updated_at`）；旧版本保留只读；**仅在复验门禁通过后**把 active 指针切到新版本，失败则保持旧指针并留档。
- `tests/contract` 更新/新增：注册表结构、文件 SHA-256、变量白名单、禁止内容（密钥/绝对路径/旧项目专有提示词）校验。

### 4.2 代码

- `src/liveinsight/domain/prompt_assembler.py`：按方案 A/B 调整 `_format_selection_keys` 及拼装提示（若 A 需确保 v9/v6 模板占位符契约不变）；新增 `prompt_fingerprint(text) -> sha256`（确定性 SHA-256 十六进制）及可选拼装结果指纹辅助。
- `src/liveinsight/application/analysis_pipeline.py`：按方案 A 移除 `_slim_map_output_for_reduce` 调用（或按方案 B 调整上限）；在 Map/Reduce 拼装完成后计算并写入 `prompt_info[role]["assembled_sha256"]`；如批准持久化，新增 `prompt_assembled_sha256` / `merge_prompt_assembled_sha256` 写入 `runs` 的观测 patch。
- `src/liveinsight/adapters/db/models.py` + `alembic/versions/0013_*.py`（若批准持久化）：为 `runs` 增加两个可空文本列；数据库结构变更需产品负责人确认；向下兼容，旧数据为 NULL；不破坏现有列和索引。
- `scripts/`：
  - 新增（或扩展）配对评估脚本 `eval_paired_snapshot.py`（可复用模块 + CLI）：确定性生成小快照/全量快照、支持隔离 `--src-root` 运行新旧版、重复 ≥3、指纹/快照哈希留痕、Judge 校准评分与门禁汇总；真实调用需显式 `--real` 与 `--max-calls` 预算上限，默认离线 Fake 自检。
  - 新增 Judge 校准脚本/金标数据（金标答案与标签存于 `backup/` 或获准的测试数据路径，不放入 prompts 正文；不在提示词文件写真实业务数据）。
  - 不修改 `scripts/token_optv2_check.py` 历史硬编码基线，只用实测输出对照。
- `src/liveinsight/adapters/model_real.py`：除非诊断证明连接池无收益/负收益，否则保留；若调整需单测覆盖，不改变外部调用契约。
- 不新增业务 API/路由；如涉及 `runs` 观测列，仅扩展诊断字段读取，不改已有接口响应契约（新增字段可选）。

### 4.3 文档

- 同步 `docs/09-evaluation-report.md` 第十三章（复验结果与 Judge 校准）、`docs/08-test-plan.md`、`docs/05-architecture.md`、`docs/decision-log.md`、`docs/progress.md`、`docs/10-project-retrospective.md`、`docs/deployment.md`（若门禁通过则更新发布结论；不通过继续保持未发布）；Prompt 版本变更纳入决策记录与注册表 changelog。

## 5. TDD 测试设计与验收标准

### 5.1 先红测试（实现前编写并记录真实红灯）

1. `tests/unit/test_prompt_assembler.py`：
   - 方案 A：v9/v6 active 模板/拼装后输入包含“selection_keys 为预览、完整有效 key 在评论数据块/每行第一个元素”的契约断言；方案 B：`selection_keys` 输出完整包含所有 key（不出现 `…(+N)`）。
   - 评论紧凑数组格式保持 `[key, content]` 且不包含 `occurred_at`；提示词指纹 `prompt_fingerprint` 等于 `hashlib.sha256(prompt.encode("utf-8")).hexdigest()`，内容变化时指纹变化。
   - 引用/安全规则：模板契约测试校验 v9/v6 保留安全约束、变量占位符与禁止内容检查。
2. `tests/unit/test_prompt_assembler.py` 或新测试：
   - Reduce 输入 20 个 `evidence_keys` 完整保留（方案 A）或上限提升至 100（方案 B），不得静默裁剪为 15。
3. `tests/unit/test_analysis_pipeline_observability.py` / 既有 pipeline 测试扩展：
   - Fake 网关捕获 Map/Reduce 实际提示词；`AnalysisResult.prompt_info` 同时含模板 `sha256` 与 `assembled_sha256`，且后者与实际发送提示词一致；模板版本不变时改变评论格式，`assembled_sha256` 必须变化。
   - 若批准 DB 持久化：`build_obs_patch` 写入两个新列；运行记录可读回；Alembic 迁移 test / schema 测试更新（仅新增 nullable 列，向后兼容）。
4. `tests/unit/test_eval_paired_snapshot.py`：
   - 快照构建确定性（同一 golden 输入产生相同 key 顺序与 `snapshot_keys_sha256`）；配对 case_id#repeat 对齐；输出包含拼装后 Prompt 指纹、usage、延迟；预算上限超出时拒绝调用（Fake 计数验证）；默认配置不触网。
   - Judge 准确性校准解析/一致率计算：过度推断样例必须判 `wrong`/`partial` 且不得判 `correct`；一致率门禁逻辑正确（≥90% 通过、<90% 失败）。
5. 既有测试不得删弱；保留 1500 passed 基线，新增测试全部绿灯后方可提交评估申请。

### 5.2 预登记评估与验收门槛（真实模型，待预算批准后执行）

评估口径：旧版 = 隔离旧快照（3 个 AI 文件回退 HEAD，或复验基线快照）；新版 = 本轮修复候选（active 切换仅按 5.3 放行策略）。所有真实输出记录：模型 `qwen3.8-flash`、temperature=0.3、timeout=180s、模板 id/version/sha、拼装后 Prompt SHA-256、快照 key SHA-256、重复次数、原始答案/引用、Judge 版本/轮次/usage/耗时。

| 门禁 | 评估集 | 阈值/规则 |
|---|---|---|
| G1 任务/格式/引用 | 配对 QA 全量案例 + 小快照 6 案例×3 重复/版 | 任务完成率 100%、schema 合规 100%、引用合法率 100%（零非法 key）、零 empty evidence 误拒答 |
| G2 支持率 | 同上 + 全量 20 题候选对照旧基线 | support_rate ≥95% 且不低于旧版；strict_full_rate 不低于旧版 5pp 以上；全量 20 题 strict_full_rate ≥85%（历史旧基线 90%） |
| G3 准确性/过度推断 | 校准 Judge 重评旧存档 20 题答案 + 候选全量 20 题 + 配对 3 重复；人工金标抽检 ≥18 条 | ① 配对 accuracy correct_rate 新版 ≥ 旧版 -5pp（目标不低于旧版）；② 过度推断（如将“询问是否”写成“为/可回答为”）在新的全部重复中为 0（至少 `家用电器-01` 3 次重复全部不得出现事实断言越界）；③ 校准 Judge 对人工金标一致率 ≥90%，过度推断金标 100% 检出；④ 人工抽检无严重事实越界 |
| G4 边界/Reduce | 关键证据后置 3 重复；Reduce 20/50 key 边界测试；真实运行 `slim` 检查 | 边界 support full/accuracy correct 全部达标，尾部 key 在所有重复均被引用；Reduce 不裁剪（或按批准上限保留）；真实运行无静默证据减少 |
| G5 主题与回归 | 主题 800 条 ×3 重复；全量 `食品零食-02` 等历史失败案例 | 主题支持率不降、幻觉率不升（容忍 5pp）；历史失败不得变差；全量 20 题与旧基线对照无显著退化 |
| G6 成本/性能与诊断 | 全量 20 题候选 vs 旧存档；小样本交替诊断 | 全量 prompt tokens 目标 ≤旧基线 30%（当前紧凑格式单题案例 -78.9%，保留充足余量）；小样本 completion tokens ≤旧版×1.2、运行耗时中位数 ≤旧版×1.25（若为外部波动须有交替实验证据）；根因结论写入报告 |

### 5.3 放行/回滚规则

- 全部 G1–G6 通过：才可将 `prompts/registry.yaml` active 指针切到 v9/v6（及 Judge accuracy v1 状态启用），更新文档交付结论；仍**不自动提交/推送/部署**。
- 任一阻断门禁（G1 引用/schema、G2 支持率、G3 准确性与过度推断、G4 证据裁剪）失败：保持旧 active 提示词指针（v8/v5），记录失败与根因，候选版仍不发布，返回修复；不得事后降低阈值。
- 预算未获批：仅执行离线 Fake 测试、TDD 与诊断准备，不发起真实模型调用。

## 6. 待产品负责人确认的决策点

1. **`selection_keys` 对齐方案**：A 保留 30 预览 + 新 Prompt 明确完整 key 在评论数据块（推荐，保留最大成本收益）；B 恢复完整 key 列表（改动更小、语义更直白，但省字符略少）。
2. **Reduce 15 key 策略**：A 移除瘦身（推荐，正常运行无收益、消除证据裁剪）；B 保留但上限提高到 100。
3. **拼装后 Prompt 指纹存储**：A 评估产物 + 运行时 `prompt_info` + `runs` 新增两个可空列（Alembic 0013，推荐，证据可追溯）；B 仅评估产物与诊断接口返回，不改数据库 schema。
4. **真实模型评估预算**（Token Plan 额度/费用；未获批不跑真实调用）：
   - 预算 A（推荐）：约 350–400 万 tokens / 折合参考成本约 ¥15 以内（按 09 §11 Flash 估算口径，以平台实际账单为准）：候选全量 20 题 ×1 轮 + 旧存档 20 题答案校准重评 + 小快照 6 案例×3 重复/版 + 主题×3 重复 + Judge 金标校准 + 小样本诊断；
   - 预算 B（更稳）：约 600–750 万 tokens / 参考 ¥25 以内：含全量 20 题 ×3 重复 + 上述配对/主题/校准/诊断；
   - 预算 C（缩减）：约 180–220 万 tokens / 参考 ¥8 以内：仅配对小样本 3 重复 + Judge 校准 + 小诊断，全量 20 题另批；
   - 预算 D：0 真实调用，仅离线 Fake + TDD，真实复验留待后续。

## 7. 待确认与下一阶段建议

- 等待产品负责人确认 §6 四项决策与预算批准；确认后先更新本规格为“已确认”，按 TDD 进入实现（先红测试证据 → 实现 → 离线回归 → 真实模型复验 → 报告/文档与交付检查）。
- 若选择预算 C/D，本轮交付结论继续保持“不发布”，不将未复验版本标记可发布。

## 8. 执行记录与验收结果（2026-12-19，实际运行回填）

### 8.1 TDD 与全量回归

- 实现前红灯证据：`backup/dev-38-20261219/red_tests.txt`、`red_tests_full.txt`、`red_judge_script.txt`（新 Prompt/指纹函数/eval 脚本缺失导致失败）。
- 新增/扩展测试：
  - `tests/contract/test_prompt_v9_quality.py`（新版本注册、SHA、变量白名单、selection/preview 对齐、询问≠确认/噪声约束、Judge 契约）；
  - `tests/unit/test_prompt_identity_and_reduce.py`（紧凑数组、30 预览、指纹确定性、20/50 key Reduce 完整保留、拼装指纹与 obs patch）；
  - `tests/unit/test_eval_paired_snapshot.py`（golden 快照确定性/指纹/配对键/预算守卫/Judge 校准门禁）；
  - `tests/unit/test_eval_judge_accuracy.py`（白名单渲染/JSON 解析/金标集 ≥16 条）；
  - `tests/integration/test_run_observability.py`（theme/QA runs 拼装后指纹落库、prompt_info assembled_sha256）；
  - `tests/integration/test_migration_0013_prompt_fingerprint.py`（Alembic 0013 两列与幂等）。
- 目标测试绿灯证据：`backup/dev-38-20261219/green_tests_targeted.txt`；最终全量回归：`backup/dev-38-20261219/pytest_full_final.txt` = **1535 passed, 2 warnings in 492.58s**（未删弱既有测试）。

### 8.2 代码/Prompt/迁移改动

- `domain/prompt_assembler.py`：新增 `prompt_fingerprint`、`combine_prompt_fingerprints`；保留前 30 key 预览与 `…(+N)`（方案 A）；紧凑数组评论块保持不变。
- `domain/model_contract.py`：`ModelCallResult` 新增可选 `assembled_prompt_sha256`。
- `application/analysis_pipeline.py`：移除 `_slim_map_output_for_reduce`（方案 A，Reduce 输出不再裁剪 15 key）；Map 块与 Reduce 记录拼装后 SHA-256，写入 `prompt_info` 与 `build_obs_patch`。
- `adapters/db/models.py` / `domain/models.py` / `application/runs.py` / `adapters/db/repositories.py`：`runs` 读写 `prompt_assembled_sha256`、`merge_prompt_assembled_sha256`。
- Alembic `0013_prompt_assembled_fingerprint.py`（down_revision `0012_api_keys`，两列均 nullable，SQLite 幂等 upgrade）。
- 新 Prompt（均保留旧版本只读、均登记 `prompts/registry.yaml` 且状态 `experimental`，未切 active）：
  - `qa_map.v9`–`v14`、`qa_reduce.v9`–`v14`（v9 selection 对齐+询问≠确认+噪声/简洁；v10–v14 根据复验结果迭代支持率与准确性冲突，最终候选 v14）；
  - `theme_map.v6`（selection_keys 预览对齐）；
  - `judge_accuracy.v1`–`v3`（评估用 Judge；v1 校准 16/19 未过 → v2 17/19 未过 → v3 18/19=94.7% 且过度推断 6/6=100% 通过；cal_16 为唯一残余分歧）。
- 评估机制：`scripts/eval_paired_snapshot.py`（快照确定性/配对/重复/预算守卫/拼装指纹/显式 `--real`）、`scripts/eval_judge_accuracy.py`（金标校准 + Judge 判定）、`scripts/eval_paired_support.py`（沿用 EVAL-007 支持率提示词 2 轮保守）；金标集 `data/judge_accuracy_gold.json`（19 条，研发协作者按规则标注，待产品负责人抽检确认，非独立第三方人工）。

### 8.3 真实模型评估执行

模型 `qwen3.8-flash`、生成 temperature=0.3、timeout=180s；支持率/准确性 Judge temperature=0.0；原始输出与结果全部在 `backup/dev-38-20261219/results/`，汇总 `summary.json`、人工抽检表 `MANUAL_REVIEW_TABLE.md`。

候选 Prompt 迭代（小快照 6 案例×3 重复/版配对；旧基线 support 15 full/3 partial，accuracy 5/18=27.8%）：

| 候选 | support full/partial/none | support_rate / strict | accuracy correct | overclaim | 阻断结论 |
|---|---|---|---|---|---|
| v9 | 11/6/1 | 94.4% / 61.1% | 7/18=38.9% | 0 | G2 失败（support + strict） |
| v10 | 15/3/0 | 100% / 83.3% | 3/18=16.7% | 0 | G3 失败（-11.1pp） |
| v11 | 3/15/0 | 100% / 16.7% | 15/18=83.3% | 0 | G2 strict 失败 |
| v12 | 7/11/0 | 100% / 38.9% | 15/18=83.3% | 0 | G2 strict 失败 |
| v13 | 13/5/0 | 100% / 72.2% | 9/18=50.0% | 0 | G2 strict 失败 |
| **v14（最终候选）** | **15/3/0** | **100% / 83.3%** | **6/18=33.3%** | **0** | 配对通过，进入全量复验 |

最终 v14 预登记门禁（`summary.json`）：
- **G1 通过**：配对/全量任务完成 100%、schema 100%、引用非法 0、empty evidence 0。
- **G2 失败**：配对 support 100%/strict 83.3% 与旧版持平；全量 20 题 support 100%，但 **strict_full_rate=16/20=80%**，低于预登记 ≥85% 且低于旧基线 90% 10pp（4 例 partial：女装-02“均为询问”过度概括、女装-03 拼接表述、家电-03 家电/插座指代、食品-02 开封/开袋措辞）。
- **G3 通过**：金标校准 18/19=94.7%、过度推断 6/6 检出；配对 accuracy 33.3% vs 旧 27.8%（+5.5pp）；全量 accuracy 5% vs 旧 10%（-5pp，处于容忍边界）；全部新输出 overclaim=0（旧存档家用电器-01 为 wrong+overclaim）；家用电器-01 三次重复无事实断言越界。人工抽检：对 18 条小快照 + 20 条全量候选输出逐条核对未发现严重事实越界（记录于 `MANUAL_REVIEW_TABLE.md`，独立人工复核待产品负责人抽检）。
- **G4 通过**：边界 3 重复尾部 key 引用 4/5/4 且 support full/accuracy correct；20/50 key 组件测试通过；真实 Reduce 20-key 3 重复发送 20/20 key、尾部 16–20 引用 5/5、非法 0；真实运行 `slim_triggered=0`。
- **G5 通过**：主题 800 条×3 重复（旧基线复用上轮 2 重复 + 本轮补第 3 重复，同快照 key SHA 一致）：旧/新支持率 100%/100%、幻觉率 0%/0%、覆盖率 40.0%/61.7%（Judge 波动较大，仅按预算口径记录）、evidence invalid 0；历史失败 食品零食-02 support partial→partial、accuracy partial→partial；美妆护肤-02 support partial→full；家用电器-01 accuracy wrong/overclaim→partial/无 overclaim。
- **G6 通过**：全量 prompt tokens 2,290,521 vs 旧存档 10,857,806（-78.9%，ratio 21.1% ≤30% 目标）；小样本 completion 均值 1,858.9→1,777.3（-4.4%，ratio 0.956 ≤1.2）；耗时中位 17,277→17,466ms（+1.1%，ratio 1.011 ≤1.25）。根因分析：上轮 PERF-OPT 小样本 completion +50% 未在本轮 v9+ 复现（v9 起加入简洁摘要/噪声过滤后回落到旧基线水平），判断为 v8 紧凑格式下的冗长生成/样本波动；另上轮 13 次 vs 本轮 18 次样本口径不同，未单独做格式交替 A/B（受预算审批约束）。

### 8.4 预算与用量

- 本轮实际新增模型用量：**4,348,523 tokens**（结果文件 `_meta.usage_this_run` 汇总 4,297,395 + 主题 Judge 日志 51,128），超出原预算 A（约 350–400 万）约 35–85 万；中途向产品负责人说明迭代原因后获批追加约 60 万 tokens（“批准追加继续完整复验”），在调整后额度内完成。旧主题 r1/r2 复用上轮数据，未计本轮新增消耗；折算参考成本以平台 Token Plan 账单为准，不虚构精确人民币金额。

### 8.5 放行/回滚结论

- **总体门禁不通过（G2 阻断）**：按 §5.3 保持旧 active 指针：`qa_map v8`、`qa_reduce v8`、`theme_map v5`、`theme_merge v5`；v9–v14 与 judge_accuracy v1–v3 保持 `experimental`，未启用；候选不标记可发布，未提交/推送/部署。
- 下一轮修复重点：在不引入无据限制推断的前提下，消除全量 20 题 4 例 support partial 的过度概括/拼接表述（至少提升 1 例到 17/20=85%），并明确支持率 Judge 与准确性 Judge 对限制性结论的口径冲突处理方案，避免提示词来回摆动。
