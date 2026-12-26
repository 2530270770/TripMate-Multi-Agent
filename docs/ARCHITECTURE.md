# TripMate 架构说明

## 1. 分层与边界

TripMate 由五层组成，依赖方向自上而下：

1. **API / CLI / UI**（`app/main.py`、`app/cli.py`、`frontend/`）：接收请求、展示计划、提交确认/修改。
2. **LangGraph 编排**（`app/orchestration/`）：`TravelState`、节点、条件边、并行分支、有界重规划、检查点（M4）和人工中断/恢复。
3. **Agent 角色**（`app/agents/`）：Supervisor、Research、Planner、Reviewer。Agent 只处理职责内输入输出，通过结构化契约协作。
4. **Agent Harness**（`app/harness/`）：单个 Agent 的执行治理——`AgentExecutor`/`ExecutionLoop`、`ToolRegistry`、`ToolExecutor`、`ContextManager`、`BudgetManager`、Middleware 与执行记录。
5. **工具、服务与持久化**（`app/tools/`、`app/mcp/`、`app/memory/`、`app/services/`、`app/storage/`）：`TravelDataProvider` 适配器、MCP 高德工具、确定性预算/校验/规划服务、长期记忆服务、SQLite 仓储与 Checkpointer。

核心原则：**LLM 负责语言与语义推理；代码负责算术、时间重叠、预算上限、重试/步数/时长限制、循环上限与持久化。**

## 2. 工作流

```mermaid
flowchart TD
    S[START] --> P[parse_requirements<br/>Supervisor]
    P -->|需要补充信息| C[clarify / interrupt]
    C -->|补充后仍缺失| C
    C -->|补充完成| RS
    C -->|解析失败| W
    P -->|解析失败| W[finalize_with_warnings]
    P -->|需求完整| RS[research_start]
    RS --> RA[research_attractions]
    RS --> RR[research_restaurants]
    RS --> RC[research_context]
    RA --> M[merge_research]
    RR --> M
    RC --> M
    M --> PL[plan<br/>Planner]
    PL -->|计划有效| DV[deterministic_validate]
    PL -->|规划失败| W
    DV --> SR[semantic_review<br/>Reviewer]
    SR -->|通过且需要确认| CF[confirm_plan / interrupt]
    CF -->|批准| F
    CF -->|拒绝且 replan_count < max| RF
    CF -->|拒绝且重试耗尽| W
    SR -->|通过| F[finalize]
    SR -->|失败且 replan_count < max| RF[revision_feedback]
    RF --> PL
    SR -->|失败且重试耗尽| W
    F --> E[END]
    W --> E
```

- `research_start` 通过静态边扇出到三个并行节点；三个分支都完成后才进入 `merge_research`（LangGraph superstep 屏障）。
- Checkpointer 启用时（`WorkflowRunner` 始终使用），`clarify` 与 `confirm_plan` 通过 LangGraph `interrupt` 暂停，`Command(resume=...)` 以稳定 `thread_id=session_id` 恢复；无 Checkpointer 时澄清结束本次运行并返回问题、确认被跳过。
- 每个研究分支拥有自己的工具白名单、超时/重试/预算和 `ResearchBranchResult`；失败降级为 `ResearchBundle.warnings`，不会编造数据。
- 需求验证通过后，若提供 `user_id` 且启用长期记忆，节点调用 `UserMemoryService.recall()` 把偏好写入 `user_memory.recalled`；Planner 将其作为低优先级上下文（`recalled_preferences`）注入。完成时调用 `remember()` 写入/更新偏好；召回/写入失败只转为 warning，不阻塞工作流。
- 初始计划版本为 1；每次成功生成新计划 `plan_version` 递增。重规划上限来自 `Settings.max_replanning_attempts`，由 `replanning_allowed()` 路由保证不会超限。
- 经过上限后仍未解决的问题保留在 `TravelPlan.issues`、`review_status=unresolved_issues` 和 `final_response` 中，并写入警告。
- 语义 Reviewer 调用失败、节点异常或最终审核结果缺失时，以 `ERROR` 级审核问题表示“审核未完成”，阻止系统将其标记为通过；工作流会按同一重规划上限重试，耗尽后显式返回 `unresolved_issues`。

### 状态

`TravelState` 只保存 JSON 可序列化的 dict/list：

- 输入与需求：`session_id`、`trip_id`、`user_id`、`user_request`、`structured_request`、`travel_request`、`draft`、`missing_fields`、`clarification_question`、`requirement_warnings`。
- 调研：`research_branches`（并行 append reducer）、`research`（合并后的 `ResearchBundle`）。
- 计划与评审：`plan`、`plan_version`、`plan_error`、`deterministic_review`、`semantic_review`、`combined_review`、`replan_count`、`feedback`。
- 轨迹：`agent_records`、`tool_records`（append reducer）。
- 结果：`status`、`error`、`final_response`。
- 长期记忆：`user_memory`（`recalled`、`stored_count`、`warnings`）。
- 人工输入：`require_confirmation`、`confirm_decision`（`approved`/`rejected`）、`user_feedback`。

Pydantic 模型只在节点边界校验/转换；检查点与 API 只需处理基础 JSON 类型。

## 3. Agent 角色

| Agent | 输入 | 输出 | 说明 |
|---|---|---|---|
| Supervisor | 用户文本或结构化 `TravelRequest` | 校验后的 `TravelRequest` + 澄清问题 | 需求提取由 LLM（或 Mock 解析器）完成；完整性由确定性代码判定 |
| Research | 已验证需求 + 分支任务 | `ResearchBranchResult`（Place/Weather/DestinationInfo/Route + 来源 + 警告） | 只能通过白名单工具调研；不编造事实 |
| Planner | 需求、`ResearchBundle`、上一版计划、评审反馈 | `PlanDraft` → 组装后的 `TravelPlan` | LLM 只选地点与时间；费用、来源、总额由代码计算 |
| Reviewer | 计划、需求 | 确定性 `ReviewResult` + 语义 `ReviewResult` | 确定性规则与 LLM 语义审核互补，合并后驱动路由 |

## 4. Agent Harness

- **ToolRegistry**：工具注册/查询/元数据 schema、可用性、Agent 级白名单、重复注册拒绝。`to_langchain_tools` 只暴露授权工具的 schema，不执行工具。MCP 发现出的工具以同样方式注册，schema 从 MCP `inputSchema` 转为严格 Pydantic 参数模型。
- **ToolExecutor**：解析 → 权限 → 参数校验 → 调用预算 → 超时执行 → 结果归一化 → 记录 → 仅对暂时性错误（超时、`TransientProviderError`）有限重试；参数/权限/未知工具不重试也不执行。
- **ExecutionLoop**：系统提示 + 有界上下文 → 模型调用 → 工具调用/最终输出检测 → 步数/工具调用/时长/Token 预算 → 结构化输出校验与有限修复 → 最终响应。
- **ContextManager**：分节保存原始约束、任务、调研证据、当前计划、评审反馈、执行摘要。总长度受限时会先裁剪调研/计划/反馈并标记 `_context_truncated`；**原始约束与任务永不裁剪**。
- **BudgetManager**：步数、工具调用数、任务时长、Token（仅在 provider 返回可靠 usage 时累计）与重规划计数支持。
- **Middleware / 执行记录**：`LoggingMiddleware`（脱敏、默认不记录 payload）、`TraceMiddleware`；`AgentExecutionRecord` 和 `ToolExecutionResult` 进入状态与 API 轨迹。

## 5. 工具与数据来源

- `TravelDataProvider` 协议定义六类数据接口：景点、餐厅、地点详情、天气、路线、目的地信息。`MockTravelProvider`（离线/测试/评估）与 `LiveOpenDataProvider`（`TOOL_PROVIDER=live`，真实公开数据）实现该协议。
- **MCP 高德工具**（`app/mcp/`）：可选地在启动时连接 MCP Server（内置 stdio 服务器或远程 streamable HTTP），发现并注册 `maps_weather`、`maps_geo`、`maps_regeocode`、`maps_input_tips`；`allowed_agents` 仅允许 `research`，分支白名单进一步限制。天气与输入提示结果归一化为 `WeatherInfo` / `Place`，其余保留结构化结果和工具轨迹。详见 [MCP.md](MCP.md)。
- 每个 `Place`/`WeatherInfo`/`DestinationInfo`/`RouteEstimate` 都必须带 `source_name`、`retrieved_at`、`data_origin`（`provider|mock|model_estimate|unknown`）；未知字段保持 `None`。
- 当前所有 Mock 目录数据标注 `data_origin=mock`；本地交通费用与部分时长是 `model_estimate`（固定估算表，仅 CNY），不会与其它币种静默混合。
- 计划输出与 UI 明确提示 Mock/估算数据，不把演示数据描述为实时或已核验信息。

## 6. 确定性服务

- `services/budget.py`：按项目重算分类费用、每日费用、总额、预算上限（按预算口径乘人数）与剩余预算。
- `services/validation.py`：日期范围、时间顺序、重叠、每日节奏、旅行交通间隔、开放时间（证据缺失时只给警告）、必填字段、币种一致性、预算上限、存储总额一致性、重复景点、空日程等规则。
- `services/planning.py`：确定性草稿组装（Mock 规划器）与最终 `TravelPlan` 组装（按人数计算活动费用、估算本地交通、收集来源与警告）；评审收尾与摘要。
- `services/requirements.py`：草稿字段合并、必填字段判定、结构化更新合并（保留未修改的原始约束）。

## 7. 测试策略

- 单元测试：模型校验、预算/校验规则、解析器、Provider 归一化、工具注册/执行（权限、参数、超时、重试、预算）、ContextManager 约束保留、ExecutionLoop 限制与结构化修复、确定性路由、规划组装。
- 集成测试：单 Agent 端到端、并行研究部分失败、LangGraph 成功路径、澄清、确定性/语义失败触发重规划、重规划上限、事件序列、状态可序列化。
- 测试全部离线：Mock LLM + Mock Provider，外加 Live Provider 的 HTTP Mock 测试；真实 LLM/`TOOL_PROVIDER=live` 仅通过环境变量启用（见 [LIVE.md](LIVE.md)）。

## 8. 里程碑演进

- M1：基础契约、Mock 生态、单 Agent MVP、Harness 基础。
- M2：LangGraph 多 Agent、并行调研、双层审核、有界重规划。
- M3：补齐 Harness 治理与测试（在已有骨架上完善/文档化）。
- M4：Checkpointer、interrupt/resume、用户确认/修改与约束保留。
- M5：FastAPI、SQLite 仓储、SSE、Streamlit UI、Docker 可复现启动。
- M6：评估数据集/运行器/报告、完整文档与最终回归。

## 9. API、持久化与 UI（M5 实现）

```
Streamlit UI (frontend/app.py)
        |  httpx (JSON / SSE)
        v
FastAPI (app/main.py, app/api/)
        |
        v
TripService (app/services/trip_service.py) ---- Repository (app/storage/repository.py) -> SQLite
        |                                              ^
        v                                              |
WorkflowRunner -> LangGraph graph -> nodes -> EventSink (app/observability/events.py) -> EventBus -> SSE
```

- `create_app()` 在 lifespan 中构建：SQLite 仓储、Checkpointer（memory/sqlite）、EventBus、Agent 依赖、工作流图、`WorkflowRunner` 与 `TripService`，并在关闭时释放 Checkpointer 连接。
- `TripService` 是 API 与工作流之间的应用服务：创建、恢复、局部修改/重新规划、保存结果、记录服务级事件。每次用户修改使用新 `thread_id`（`{trip_id}:rev...`），`TripRecord.thread_id` 指向当前线程；`session_id != trip_id` 时节点事件通过状态中的 `trip_id` 归属到原 trip。
- SQLite 表：
  - `trips`：trip 当前状态、请求快照、当前计划/评审/警告、待处理输入、最终响应、错误、轨迹 JSON、当前计划版本与时间戳；
  - `trip_versions`：每个已完成的计划版本（版本号、请求、计划、时间）；
  - `trip_events`：按 trip 追加的事件（自增 ID 用于 SSE `after_id`）。
- 计划仓储与 LangGraph Checkpoint 分离：前者保存应用结果，后者保存可恢复的图状态（`CHECKPOINT_BACKEND=sqlite` 时独立 SQLite 文件）。
- API 错误统一为 `{"error": {"code", "message", "details?"}}`；领域异常映射为 404/409/422/500，未知异常只返回安全摘要。
- SSE：事件 sink 先落库再向 EventBus 队列广播；`GET /events` 先回放持久化事件（可按 `after_id` 过滤）再按 `follow` 跟踪实时事件，trip 进入 resting 状态后结束。
- Streamlit UI 只通过 HTTP 调用 API，不直接访问数据库：表单、澄清、确认/拒绝、每日行程/费用/审核/来源、执行轨迹、SSE 回放、版本与修改重规划；AppTest 覆盖渲染与表单提交。Docker Compose 启动 API 与 UI 两个服务，数据卷挂载 SQLite。

## 10. 目的地一致性与城际交通证据

- `PlannerAgent` 在结构化输出校验阶段检查目的地覆盖、日期范围、地点所属城市和同日重复地点 ID；无效草稿会返回给结构化执行器修复，而不是直接进入计划组装。
- Research 分支合并时按 Provider ID 去重；当不同 OSM 对象具有相同规范化城市、地点名和地址时，也会折叠为同一候选地点。Context Research 会主动请求相邻目的地之间的路线，是否可用仍由 Provider 能力决定。
- `validate_plan()` 再次执行独立确定性校验：请求目的地是否全部覆盖、日程城市是否合法、地点城市是否与日程一致、重复地点和 `source_refs` 是否缺失。
- `assemble_plan()` 根据日程中的城市切换检查 `ResearchBundle.routes`。路线缺失或字段不完整会转成计划警告；路线证据不会被误当成已确认的交通班次，也不会自动加入预算。
- 这组校验形成双层保护：Planner 输出阶段尽早拦截，最终审核阶段防止后续节点或其他计划来源绕过约束。

## 11. 长期记忆（可选）

- `app/memory/`：确定性提取偏好（`preferences.py`）→ OpenAI 兼容 embeddings（`embeddings.py`）→ `MilvusMemoryStore`（`store.py`）→ `UserMemoryService`（`service.py`）。
- 召回：`user_id` 过滤 + cosine 相似度、top-k 阈值筛选；结果以 `recalled_preferences` 进入 Planner 的 `ContextManager.extra`，不覆盖当前请求硬约束。写入：计划完成时按稳定 `memory_id` upsert；偏好来自请求字段与用户反馈，不让 LLM 决定记住什么。
- 记忆关闭或失败时：关闭=不召回/不写；失败=显式 warning（计划警告、`TripRecord.memory.warnings`、SSE 事件）、不伪造记忆。Milvus 仅存向量与偏好文本；SQLite 保存 `user_id` 与每次 trip 的召回/写入摘要。
- 详细配置、schema、限制与真实 Milvus 验证记录见 [MEMORY.md](MEMORY.md)。
