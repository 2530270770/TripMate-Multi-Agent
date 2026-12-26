# TripMate Agent Harness 说明

Harness 负责**单个 Agent 的执行治理**，不负责多 Agent 路由（那是 LangGraph 的职责），也不包含旅游业务规则。所有代码位于 `app/harness/`。

## 组件

| 组件 | 文件 | 职责 |
|---|---|---|
| AgentExecutor | `agent_executor.py` | 公开入口：`run_tools`（工具循环）与 `run_structured`（结构化输出）；合并默认预算与提示词任务通道 |
| ExecutionLoop | `execution_loop.py` | 调用模型、检测工具调用/最终答案、驱动 ToolExecutor、校验并修复 JSON、汇总记录 |
| ToolRegistry | `tool_registry.py` | 注册/查找/元数据/可用性/Agent 白名单；向模型只暴露授权工具 schema |
| ToolExecutor | `tool_executor.py` | 解析 → 权限 → 参数校验 → 预算 → 超时执行 → 归一化 → 记录 → 有限重试 |
| ContextManager | `context_manager.py` | 有界结构化上下文，保证原始约束不被裁剪 |
| BudgetManager | `budget_manager.py` | 步数、工具调用数、时长、Token、重规划上限检查 |
| Middleware | `middleware.py` | before/after agent/tool 钩子、日志脱敏、Trace 收集 |

## 工具调用生命周期

1. **解析**：`registry.resolve(agent_name, tool_name, allowed_tools)`；未知工具 → `not_found`。
2. **权限**：任务级 allowlist（`allowed_tools`）与工具元数据 `allowed_agents` 双重校验；未授权 → `denied`，不执行。
3. **参数校验**：Pydantic `args_schema.model_validate(arguments)`；失败 → `invalid_arguments`，不执行、不重试。
4. **预算**：`budget.consume_tool_call()` 检查时长与调用数；超限 → `budget_exceeded`（`error_type=budget_tool_calls|budget_duration`）。
5. **执行**：`asyncio.wait_for`，超时取工具配置与剩余任务时长的较小值；同步 handler 也支持。
6. **归一化**：Pydantic 模型/嵌套结构转为 JSON 可序列化数据；结果或安全错误摘要以 JSON 作为 ToolMessage 回给模型。
7. **记录**：`ToolExecutionResult` 包含 call_id、run_id、agent、工具名、状态、数据/错误、尝试次数、耗时与时间戳；Middleware 的 `after_tool`/`on_tool_error` 被调用。
8. **重试**：只对超时与 `TransientProviderError`（`ProviderTimeoutError`、`ProviderUnavailableError`）重试，次数 `1 + max_retries`；其它异常/业务错误不重试。

状态枚举：`success`、`error`、`timeout`、`denied`、`invalid_arguments`、`not_found`、`unavailable`、`budget_exceeded`。

## 执行循环与停止条件

`AgentExecutor.run_tools`：

- 绑定授权工具的 schema；
- 循环消费步数 → 调模型 → 有 tool calls 则逐个经 ToolExecutor 执行并加入 ToolMessage → 无 tool calls 时结束；
- 预算耗尽立即终止并返回明确状态，不会静默截断工作。

`AgentExecutor.run_structured`：

- 不绑定工具；
- 模型返回文本后用 `extract_json_object` 提取 JSON 并经 Pydantic 校验；可选 `result_validator` 做跨字段/业务引用校验（例如 Planner 只能引用 research 中出现的 `place_id`）；
- 校验失败且修复次数未用尽时，把具体错误反馈给模型并重新请求；用尽后状态为 `invalid_output`。

Agent 状态：`completed`、`max_steps_exceeded`、`tool_budget_exceeded`、`time_exceeded`、`token_budget_exceeded`、`invalid_output`、`model_error`。

## 预算

`ExecutionBudget` 默认来自配置：

- `max_steps`（`MAX_AGENT_STEPS`）
- `max_tool_calls`（`MAX_TOOL_CALLS`）
- `max_duration_seconds`（`MAX_TASK_DURATION_SECONDS`）
- `max_tokens`（可空；只有 provider 返回 `usage_metadata` / `token_usage` 时才累计，绝不编造）
- `max_replanning_attempts`（`MAX_REPLANNING_ATTEMPTS`；工作流路由以同一策略限制修订次数）

任务时长通过 `BudgetManager.check_time()` 与模型调用 `asyncio.wait_for(remaining)` 实现；模型调用超时即视为任务时长耗尽。工具超时取 `min(工具超时, 剩余任务时长)`。

## 上下文管理

`ContextManager` 分节保存：`original_constraints`、`task`、`research`、`current_plan`、`reviewer_feedback`、`execution_summary`、`extra`。

- `original_constraints` 与 `task` 永不裁剪；即使它们单独超过字符预算也完整保留。
- 超预算时依次清理 `extra`、执行摘要（保留最后两条）、调研证据（各列表逐次减半）、上一版计划（先缩减每日条目，再缩减日期）、反馈尾部（至少保留 1 条）；并在顶层写入 `_context_truncated`。
- 截断元数据不写入 research/plan 子模型，避免带 `extra="forbid"` 的 Pydantic 模型校验失败。
- 默认字符预算 `MAX_CONTEXT_CHARS=60000`；可配置。
- 长期偏好召回结果通过 `extra.recalled_preferences` 注入 Planner；它属于可裁剪的额外上下文，原始当前约束仍保留在 `original_constraints`。记忆缺失/失败不改变约束与预算判定。

## Middleware 与可观察性

- Middleware 钩子：`before_agent`、`after_agent`、`before_tool`、`after_tool`、`on_tool_error`；支持同步/异步实现。
- `before_*` 钩子可拒绝执行（例如策略中间件抛出 `ToolNotAllowedError`）；`after_*` 钩子异常不会覆盖真实结果。
- `LoggingMiddleware` 只记录 run_id、agent、工具名、状态、耗时等；`include_arguments=True` 时参数经 `redact_mapping` 脱敏，默认不记录 payload。
- 执行记录进入工作流状态（`agent_records`、`tool_records`）并随 API/CLI 返回；SSE 事件由工作流节点发出。

## 添加新工具

1. 在 `app/tools/` 定义 Pydantic 输入模型和 async handler（只依赖 provider 适配器接口）。
2. 构造 `ToolSpec(name, description, args_schema, handler, allowed_agents=..., timeout_seconds=..., max_retries=...)`。
3. 在 `build_tool_registry` 注册；在需要的 Agent 调用中通过 `allowed_tools` 白名单启用。
4. 不要在 Agent 内直接 import provider SDK 或绕过 `ToolExecutor` 调用 handler。

## MCP 工具

MCP 工具复用同一 Harness 治理，不另造执行循环：

1. 启动时 `MCPSessionClient` 通过官方 MCP SDK 连接 Server，调用 `list_tools` 获得工具名、描述与 JSON Schema。
2. `app/mcp/tools.py` 把每个 `inputSchema` 转换为严格 Pydantic 模型（支持基础类型、数组、枚举、可空、默认值、别名；未知结构降级为 `Any`；默认额外字段禁止），未知/非法参数在执行前被 `ToolExecutor` 拒绝。
3. `build_mcp_tool_specs` 生成 `ToolSpec` 并注册；`allowed_agents={research}` 且 Research 分支白名单进一步限制。Planner/Reviewer/Supervisor 无法看到或调用。
4. handler 只做 `client.call_tool` 与结果归一化（天气→`WeatherInfo`，输入提示→`Place`）；超时、重试、预算、调用记录全部由 `ToolExecutor` 统一执行。
5. MCP 协议/传输错误在客户端映射为 `ProviderTimeoutError` / `ProviderUnavailableError` / `ProviderError`；只有暂时性错误会被有限重试。MCP 启动失败只影响工具可用性与诊断状态，不影响其他 Agent 流程。

## 测试映射

- 工具治理：`tests/unit/test_harness_tools.py`（注册/重复、权限、参数、超时、重试、预算、Middleware 拒绝、脱敏、上下文保留）。
- 执行循环：`tests/unit/test_execution_loop.py`（步数/工具调用/时长/Token 限制、未知与未授权工具、参数错误、结构化修复、结果校验器、模型错误安全摘要）。
- 集成：`tests/integration/test_single_agent.py`、`tests/integration/test_workflow.py`（真实 Mock 模型/工具调用路径、部分失败降级）。
- MCP：`tests/unit/test_mcp_amap.py`、`tests/unit/test_mcp_integration.py`、`tests/integration/test_mcp_workflow.py`（schema 转换、stdio 协议往返、白名单、参数/权限拒绝、结果归一化与工作流合并）。
- 记忆：`tests/unit/test_memory.py`、`tests/unit/test_milvus_store.py`、`tests/integration/test_memory_workflow.py`（`extra.recalled_preferences` 注入与失败降级）。
