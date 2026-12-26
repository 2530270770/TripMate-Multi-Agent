# TripMate 评估说明

## 目标与边界

评估用于验证 **工作流、确定性校验、有界重规划、Harness 限制、故障降级、HITL 与持久化相关行为** 在固定输入下是否按预期工作。

当前评估明确运行在 **确定性 Mock 模式**：
- `llm_provider=mock`（规则化 Mock LLM，不是真实大模型）
- `tool_provider=mock`（合成景点/餐厅/天气/路线/目的地数据）
- 不联网、不需要 API Key

因此报告中的数字**不能**解释为真实世界旅行事实准确率或开放式大模型质量；它是可重复的工程回归与行为验证基线。语义审核在 Mock 模式下由规则实现。

## 数据集

- 路径：`eval/datasets/requests.json`
- 版本：`1.0`
- 10 个用例，覆盖：

| 用例 ID | 类别 | 验证点 |
|---|---|---|
| `standard_single_city` | standard | 大阪 3 天标准请求，一次通过校验与语义审核 |
| `multi_city_osaka_kyoto` | multi_city | 自然语言多城市请求（大阪+京都 5 天），解析、并行调研与跨城市分配 |
| `tight_budget_replan` | tight_budget | 总预算 1000 元：首版超预算 → 评审反馈 → 有界重规划后通过 |
| `missing_fields_clarify_resume` | missing_fields | 缺少日期 → 澄清中断 → 结构化补充 → 恢复完成 |
| `dense_intensive_schedule` | dense_schedule | 紧凑节奏高密度行程不产生时间重叠/无效时间段 |
| `conflicting_constraints_retry_limit` | conflicting_constraints | 1 天两城市 + 预算 100 元不可行；重试耗尽后显式暴露未解决预算问题 |
| `provider_timeout_partial_failure` | provider_failure | 注入 2 次 `search_restaurants` 暂时性超时；餐厅分支降级为警告，其余继续 |
| `planner_conflict_retry_limit` | replanning_limit | 合成规划缺陷持续返回重叠计划；达到上限后显式暴露未解决 schedule 问题 |
| `reviewer_triggered_replanning` | replanning | 合成规划缺陷（首次时间重叠）触发重规划，第二次通过 |
| `user_edit_after_plan` | user_edit | 生成后局部修改预算/节奏并追加反馈；保留未修改约束、计划版本递增 |

用例字段：
- `input.query` 或 `input.request`：自然语言或结构化请求；
- `actions`：`resume`（澄清/确认回答）或 `patch`（局部修改并重新规划）；
- `faults.provider_timeouts`：按工具注入若干次 `ProviderTimeoutError`；
- `faults.planner_invalid_attempts`：合成缺陷注入——对前 N 次规划结果把某天第二个活动开始时间改为 09:30 以制造重叠；
- `expect`：确定性期望（最终状态、计划是否存在、审核是否通过、重规划次数、计划版本下限、预算/时间冲突、工具失败观测等）；
- `preserve_fields` / `expect_request_fields` / `requirements_include`：约束保留与用户修改的期望。

> `provider_timeouts` 与 `planner_invalid_attempts` 是对故障/缺陷的**显式注入**，不是真实 Provider 故障或真实 LLM 缺陷；用例描述与报告里均有标注。

## 指标定义（全部由代码计算）

| 指标 | 定义 |
|---|---|
| Task Completion Rate | 观察结果符合数据集期望的用例数 / 总用例数（包括期望的澄清、有界未解决警告、故障降级） |
| Constraint Satisfaction Rate | 最终计划无审核 error、无预算/时间违规、且期望约束被保留的用例数 / 有最终计划的用例数 |
| Budget Violation Rate | 最终计划存在预算 error 或总费用超过预算上限的用例数 / 有最终计划的用例数 |
| Schedule Conflict Rate | 最终计划存在 schedule error（重叠/时间无效等）的用例数 / 有最终计划的用例数 |
| Tool Success Rate | 成功的工具执行记录数 / 全部工具执行记录数（按调用记录计，不按重试尝试计） |
| Replanning Success Rate | 进入过重规划且最终审核通过的用例数 / 进入过重规划的用例数 |
| Average Execution Steps | 每个用例最终状态中所有 Agent 执行记录 steps 之和的平均值 |
| Average Latency | 每个用例端到端墙钟耗时（含该用例图构建）的平均值，毫秒；随机器与运行波动 |

预算/时间指标由确定性校验（`app/services/validation.py`）与计划字段计算，不依赖 LLM 判断。

## 运行

```bash
uv run python -m eval.runner
# 或指定输入/输出/子集
uv run python -m eval.runner --dataset eval/datasets/requests.json --output-dir eval/reports
uv run python -m eval.runner --limit 3
uv run python -m eval.runner --case missing_fields_clarify_resume --case standard_single_city
```

输出：
- `eval/reports/results.json`：机器可读结果（配置、指标定义、逐用例字段与期望失败原因）；
- `eval/reports/summary.md`：Markdown 汇总（由 `eval/runner.py` 生成，勿手工修改）。

退出码：全部用例满足期望为 `0`；否则打印未满足的用例并返回 `1`。
评估配置显式固定 Mock Provider、`max_replanning_attempts=2`、步数/工具调用限制等（见 `evaluation_settings()`），不受本地 `.env` 中真实 Provider 配置影响。

## 最近一次结果（2026-12-25，本机）

| 指标 | 值 |
|---|---|
| Task Completion Rate | 1.0000 (100.0%) |
| Constraint Satisfaction Rate | 0.8000 (80.0%) |
| Budget Violation Rate | 0.1000 (10.0%) |
| Schedule Conflict Rate | 0.1000 (10.0%) |
| Tool Success Rate | 0.9792 (97.9%) |
| Replanning Success Rate | 0.5000 (50.0%) |
| Average Execution Steps | 9.4 |
| Average Latency | 45.0 ms |

如何解读：
- 所有用例都达到其**数据集期望**（包括有界失败场景）：例如预算冲突用例期望“完成但保留未解决预算错误”，规划缺陷用例期望“完成但保留未解决 schedule 错误”，因此 Task Completion Rate 为 100% 并不表示所有计划都通过校验。
- Constraint Satisfaction Rate 为 80%：10 个最终计划中有 2 个（预算冲突、持续规划缺陷）按设计保留未解决错误。
- Budget Violation Rate 10% 与 Schedule Conflict Rate 10% 各对应上述一个故意保留的问题用例；正常请求为 0。
- Replanning Success Rate 50%：进入重规划的 4 个用例中，`tight_budget_replan` 与 `reviewer_triggered_replanning` 成功，`conflicting_constraints_retry_limit` 与 `planner_conflict_retry_limit` 按设计在达到上限后显式失败。
- Tool Success Rate 略低于 100% 来自注入的 2 次超时（同一工具调用记录按一次失败记录，重试尝试数记录在 `attempts` 中）。
- 延迟为机器相关观测值，不是确定性的；除延迟与 `generated_at` 时间戳外，Mock 模式下其它指标可重复。

## 语义质量（不在自动化 Runner 范围）

本数据集与 Runner **不**进行 LLM-as-a-Judge 语义质量评分。若需要评估真实模型下的偏好覆盖、叙事连贯性等，可另外建立人工 rubric，或在配置真实 LLM 后使用独立的语义评审并明确标注其主观性；此类结果不得与上述确定性指标混淆。

## 已知评估限制

- 仅使用 Mock Provider 与 Mock LLM；未覆盖真实 API 的时延、配额、鉴权与地理覆盖差异。
- 工具成功率为调用记录级，不区分不同错误类型（超时/不可用等均记为非成功）。
- 平均步骤只统计最终状态中的 Agent 执行记录；用户修改（`patch`）会启动新的工作流，之前运行的步骤不计入最终状态的步骤数。
- 延迟依赖硬件、并发与运行环境；报告中保留实测值但不应当作为稳定性能结论。
- 评估 Runner 固定使用 Mock LLM/Provider，不启用 MCP 高德工具或 Milvus 长期记忆；这些能力的行为、失败降级与协议边界由独立离线测试及手动集成验证覆盖，不作为本报告的指标。
