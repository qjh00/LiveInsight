# DEV-44 交付收口与验收闭环轮（执行规格）

日期：2026-12-21　状态：实现与复测完成（全量 **1841 passed / 2 warnings / 543.32s**，`backup/dev44_full_pytest.txt`）　范围：需求池 #24 + #25 + #26 + #27，不新增业务功能。

## 1. 背景与目标

DEV-43 独立 QA 严格验收未通过：QA-43-02（`chunk3_fail` 块状态）使 A-43-16 未满足；QA-43-04/05 为测试覆盖缺口；2026-12-21 真实配对 AI Evals 通过语义质量门禁但新鲜 QA 短快照中位延迟比 1.314 超 1.25 容差；旧 full20 原始生成缺失、主题语义覆盖与独立人工抽检待补。本轮按产品负责人指令执行 #24～#27，目标是在不新增业务功能、不改 Prompt/模型/算法前提下关闭可闭环项，并如实披露外部阻塞。

## 2. 需求与验收

| 编号 | 需求 | 实现/验证 | 验收标准 |
|---|---|---|---|
| R-44-01（#24 / QA-43-02） | 失败运行的块级状态按实际模型调用结果落库 | `AnalysisResult.chunk_outcomes` 记录每块 `{status, attempts, error_kind}`；`AnalysisAppService` / `QAAppService` 失败时按实际结果 upsert（成功块保持 succeeded，失败块记真实错误类型），整次 run 仍按 `MAP_CHUNK_FAILED` 等终态失败；Reduce 失败时保留 Map 成功块 | `chunk3_fail`（5 块）DB 状态：1/2/4/5 succeeded、3 failed、error_kind=MODEL_UNKNOWN_ERROR；`eval_golden.py` 期望 `chunk3_only_failed`、`chunks_succeeded_1_2_4_5` 等通过；QA 路径同样成立；无 schema 迁移 |
| R-44-02（#25 / QA-43-04） | 独立重算拼装提示词指纹 | `eval_golden.py` 用 `_PromptCaptureGateway` 捕获每次实际提示词文本 SHA-256，用独立 `hashlib` 逻辑重算 map 组合指纹与 merge 指纹，与 DB 记录比对；测试断言 `prompt_map_assembled_recomputed` / `prompt_merge_assembled_recomputed` | `ok` 场景 map 5 块组合与 merge 指纹均与 DB 一致，全部期望通过 |
| R-44-03（#25 / QA-43-05） | 正式边界单测补齐 | 新增 `tests/integration/test_dev44_delivery_closure.py` 与 `test_web_p2_collection_room.py` 用例：`/` 60 场次截断 50 + 显式旧 `session_id` 补偿；`/analysis` 当前场次被筛选排除时选项补偿与提示；空库四页面 200/文案；`PATCH room_id=""` 后 start 按无地址 400 `ROOM_URL_REQUIRED`；孤儿清理审计后并发插入导致事务内不一致 → 退出 2、回滚、零删除 | 所有新增测试通过，不改变既有产品语义 |
| R-44-04（#26 延迟/成本复测） | 同条件扩大样本复测 QA 短快照延迟与成本 | 同机同网络同一 runner/模型参数，旧 V1.0 隔离源码 vs 候选，QA 6 案例×5 重复=30 次/版（真实调用）；结果 `backup/ai-evals-20261221/latency_retest_n30.json` | 报告真实中位/均值/P95、tokens、异常值；中位延迟比 1.253（旧 18.70s / 新 23.44s，含旧版 1 例 207s 异常），均值比 0.871、P95 新 32.73s vs 旧 50.11s、生成 tokens +5.7%；严格中位 1.25 门禁仍差 0.003，不宣称延迟完全达标；不调低门禁 |
| R-44-05（#27 证据补齐） | 旧 full20 原始产物留档与直接 v6 重评、主题语义 fresh Judge、独立人工金标抽检 | 归档已有旧评审产物并记录 manifest；主题旧/新 fresh 输出复用现有 `eval_004_theme_coverage.py::llm_judge_topic_coverage` 真实重评（不新增 Prompt）；生成 12 条盲审人工金标包 | 主题 Judge 覆盖：旧 8/20=40% → 新 12/20=60%（新 +20pp，旧 4118 tokens/29.9s，新 3049 tokens/15.6s）；旧 full20 原始生成文件不存在，**无法归档/无法直接 v6 重评**（如实标记阻塞）；人工金标包 **待独立人工填写**，不得宣称已通过 |

## 3. 非目标与边界

- 不修改 Prompt 注册表、active 版本、模型、分析算法；不新增 schema 迁移；不新增业务功能。
- 不提交、不推送、不部署；回滚/发布步骤仍见 `docs/deployment.md` §14.4。
- 旧 full20 原始生成产物缺失及独立人工评审依赖外部输入，属于真实不可执行项，保留为待办/阻塞，不以推测替代结果。

## 4. TDD 与证据

- 红灯：`backup/dev44_red_chunk_status.txt`（新增 chunk3 状态断言按预期失败：旧实现 DB 5 块全 failed）。
- 绿灯：`backup/dev44_green_chunk_status.txt`、`backup/dev44_targeted_a.txt`、`backup/dev44_targeted_b.txt`（117 passed）。
- 全量：`backup/dev44_full_pytest.txt`（结果以实际文件为准）。
- 评估证据：`backup/dev44_golden_results.json`、`backup/ai-evals-20261221/latency_retest_n30.json`、`theme_semantic.json`、`old_full20_archive_manifest.json`、`human_gold_review_package.json`。
