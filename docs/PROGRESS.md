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
