# TripMate 里程碑进度

本文件记录每个里程碑的实际实现、验证命令与结果。规格见 [DEVELOPMENT_SPEC.md](DEVELOPMENT_SPEC.md)。

## M1 — Foundation and Single-Agent MVP（已完成）

实现内容：

- `pyproject.toml` + `uv.lock` + `.python-version`：Python 3.12 / uv 依赖管理；`.env.example` 与 `.gitignore`。
- 集中配置（`app/core/config.py`）与异常、日志、密钥脱敏（`app/core/`）。
- LLM Factory：`mock`（离线确定性）与 `openai`（兼容 OpenAI API，可选）；默认 `mock`。
- Pydantic v2 契约：`TravelRequest`、`Place`、`ResearchBundle`、`ItineraryItem`、`DailyItinerary`、`TravelPlan`、`ReviewResult`、执行记录等。
- Mock 数据 Provider（景点/餐厅/天气/路线/目的地信息，全部标注 `data_origin=mock`）。
- 研究工具（`search_attractions`、`search_restaurants`、`get_place_details`、`get_weather`、`search_route`、`search_destination_info`）经工具注册表与执行器调用，支持参数校验、权限、超时、有限重试与调用预算。
- Harness 基础：`AgentExecutor` / `ExecutionLoop`、`ToolRegistry` / `ToolExecutor`、`BudgetManager`、`ContextManager`、Middleware/Trace。
- 单 Agent MVP 流程：需求解析（自然语言 Mock 解析器 + 确定性完整性检查）→ 工具调研 → 结构化 `TravelPlan` → 确定性预算/时间/开放时间/路线校验。
- CLI：`uv run python -m app.cli demo` 与 `uv run python -m app.cli plan "<自然语言>"`（支持 `--interactive`、`--json`）。
- 测试：`tests/unit`、`tests/integration`，覆盖模型校验、预算、时间重叠、工具治理、执行限制、Mock Provider、需求缺失/解析、单 Agent 端到端与部分工具失败降级。

验证命令与结果（2026-12-25）：

```bash
uv run python -m compileall -q app
uv run pytest -q
```

- `compileall`：通过。
- `pytest`：75 passed（全部离线，无真实 API Key）。
- `uv run python -m app.cli demo`：退出码 0，生成 5 天结构化行程（大阪 3 天 + 京都 2 天），包含工具调用轨迹与 mock 来源标注。

当前已知限制（截至 M1）：

- 仅支持 Mock 数据提供方；真实景点/天气/路线 Provider 适配器接口已定义但未接入。
- 自然语言解析器为确定性 Mock 实现，仅覆盖常见中英文表达；真实模式下由 LLM 提取。
- 尚无 LangGraph 多 Agent 编排、Checkpoint/HITL、API、持久化与 UI（M2–M5 实现）。

## M2 — Multi-Agent and LangGraph（已完成）

实现内容：

- `app/orchestration/state.py`：类型化 `TravelState`，JSON 可序列化；并行分支写入的列表字段使用 reducer。
- `app/orchestration/routing.py`：纯函数条件路由（`route_after_parse`、`route_after_plan`、`route_after_review`），可独立单测。
- `app/orchestration/nodes.py`：Supervisor 需求解析/澄清、三个 Research 分支、确定性合并、Planner、确定性校验、语义评审、修订反馈、成功收尾与带未解决问题收尾。
- `app/orchestration/graph.py`：LangGraph `StateGraph`——`parse_requirements` → 澄清/失败/调研；`research_start` 扇出到 `research_attractions` / `research_restaurants` / `research_context` 三个并行节点，扇入 `merge_research`；`plan` → `deterministic_validate` → `semantic_review` → `finalize` 或 `revision_feedback`（有界）或 `finalize_with_warnings`。
- `app/orchestration/dependencies.py`：Agent 依赖注入与事件发射接口；节点发出 `requirements_parsed`、`clarification_required`、`research_branch_completed`、`research_merged`、`plan_created`、`validation_completed`、`semantic_review_completed`、`replanning`、`plan_finalized`、`workflow_completed`/`workflow_failed` 等事件（SSE 使用）。
- 有界重规划：默认最多 2 次修订（`MAX_REPLANNING_ATTEMPTS`）；达到上限后返回现有最佳计划并保留 `unresolved_issues`、问题列表和提示，绝不伪装通过。
- 部分失败策略：任一研究分支工具失败/超时/异常时降级为警告并继续其余分支与规划；确定性校验新增“有日程但零活动”为错误，避免因上下文截断而接受空计划。
- ContextManager 截断元数据移动到上下文顶层 `_context_truncated`，不再向 Pydantic 子模型注入额外字段；默认上下文预算提升到 60,000 字符。
- CLI 默认使用 LangGraph 工作流（`--single` 可回退到 M1 单 Agent 流程）。
- 测试：新增路由单测、工作流集成测试（成功路径、自然语言完整请求、澄清路径、确定性失败触发重规划、语义失败触发重规划、重规划上限不超限、并行研究部分失败降级、事件序列、状态可 JSON 序列化）。

验证命令与结果（2026-12-25）：

```bash
uv run pytest
uv run python -m app.cli demo
```

- `pytest`：87 passed in 0.97s（全部离线）。
- `uv run python -m app.cli demo`：退出码 0，走完整 LangGraph 流程，输出 5 天行程与执行轨迹。

当前已知限制（截至 M2）：

- 尚未接入 Checkpointer / `interrupt`，澄清会结束本次运行并返回问题（M4 改为可恢复的中断/恢复）。
- 语义审核为 Mock 规则实现；真实模式下由 LLM 结构化输出。
- 尚无 FastAPI、SQLite 持久化与 UI（M5 实现）。
