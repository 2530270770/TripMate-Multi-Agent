# TripMate 里程碑进度

## M7 — Post-M6 reliability hardening（已完成）

本轮在不改变主工作流架构的前提下，补强事件流交付与自动化质量门禁：

- SSE frame 增加标准 `id:` 字段；客户端可用 `Last-Event-ID` 恢复，显式 `after_id` 查询参数优先。
- EventBus 订阅队列设置容量上限（默认 256）；慢客户端导致队列溢出时发出回放标记，由 SSE 消费端从 SQLite 事件日志补发，避免无界内存增长与静默丢失。
- 活跃 SSE 连接每 15 秒发送注释心跳；事件仍以 SQLite 为持久化事实源，EventBus 仅负责单进程实时通知。
- 修正文档：旅行数据默认 live、LLM 默认 mock 两项配置彼此独立；明确目的地数量超过旅行天数时生成 best-effort 草稿，但最终审核仍将未覆盖目的地判为 ERROR。
- 新增 SSE 游标/队列溢出测试。
- 新增 GitHub Actions CI：Python 3.11/3.12 矩阵，锁文件安装依赖，执行 compileall 与离线 pytest；CI 显式使用 Mock Provider，不依赖外部旅行数据服务或 API Key。
- Live Provider 增加可配置 TTL 缓存：成功/负向地理编码、地点详情、Overpass 搜索结果分别设置 TTL；空结果使用更短 TTL，避免数据源暂时缺失长期污染后续检索。
- 增加缓存命中/未命中/过期/当前条目数诊断计数；新增 TTL 过期与负缓存回收测试。

本轮代码已推送到 `fix/live-data-default`。GitHub Actions CI 已在 Python 3.11 与 3.12 两个环境完成：依赖安装、compileall 均通过，完整离线测试均为 **155 passed**。CI 显式只固定 `LLM_PROVIDER=mock`，不覆盖 `TOOL_PROVIDER` 默认值，因此默认 live 配置测试也会真实执行。验证命令：

```bash
uv run python -m compileall -q app eval tests
uv run pytest -q
```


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

## M3 — Harness Core（已完成）

Harness 核心在 M1 已建立骨架，M2 已接入全部 Agent 路径；本阶段补齐治理语义、清理接口并增加针对性测试与文档。

实现与验证内容：

- `ToolRegistry`：重复注册拒绝（可显式 replace）、未知/未授权/不可用工具分别报 `ToolNotFoundError`/`ToolNotAllowedError`/`ToolUnavailableError`；Agent 级白名单；只向模型暴露授权且可用工具的 schema。
- `ToolExecutor`：严格顺序为解析 → 权限 → 参数校验 → 调用预算 → 超时执行 → 归一化 → 记录 → 仅重试暂时性错误；参数、权限、未知工具不执行也不重试。Middleware 可在执行前拒绝工具（测试覆盖）。
- `ExecutionLoop` / `AgentExecutor`：步数、工具调用数、任务时长（模型调用超时即任务时长耗尽）、Token（仅使用 provider 返回的可靠 usage）限制均以明确状态失败（`max_steps_exceeded`、`tool_budget_exceeded`、`time_exceeded`、`token_budget_exceeded`、`invalid_output`、`model_error`）；结构化输出支持有限次 JSON 修复与自定义结果校验器；模型幻觉调用未授权工具返回 `denied` 且不会执行（测试覆盖）。
- `ContextManager`：原始需求/任务不裁剪；超预算时裁剪调研、上一版计划、反馈尾部并标记 `_context_truncated`；截断元数据不再是子模型额外字段，避免破坏 Pydantic 校验。
- `BudgetManager`：步数、工具调用、时长、Token、重规划检查（`can_replan`）与 `replanning_allowed()` 纯函数；工作流路由用同一策略限制重规划次数。
- Middleware / 记录：`LoggingMiddleware` 默认不记录 payload，`redact_mapping`/`redact_text` 脱敏与截断；`TraceMiddleware` 收集记录；`AgentExecutionRecord`、`ToolExecutionResult` 进入工作流状态、CLI/API 轨迹。
- 文档：新增 [HARNESS.md](HARNESS.md)，描述工具调用生命周期、错误分类、预算与扩展方式。

验证命令与结果（2026-12-25）：

```bash
uv run pytest
```

- `pytest`：90 passed in 1.14s（全部离线）。

当前已知限制（截至 M3）：

- Token 预算依赖 provider 的 `usage_metadata`；Mock LLM 不提供 usage，因此 Mock 模式下 Token 限制不会触发（不伪造 Token）。
- 重试仅覆盖超时与 `TransientProviderError`；模型调用的暂时性错误按异常类名白名单有限重试。

## M4 — Reliability and HITL（已完成）

实现内容：

- `app/storage/checkpoint.py`：`create_checkpointer()` 支持 LangGraph `MemorySaver` 与 `AsyncSqliteSaver`（`CHECKPOINT_BACKEND=sqlite`，`CHECKPOINT_PATH`），关闭时释放连接；不实现自研图 checkpoint 引擎。
- `app/orchestration/runner.py`：`WorkflowRunner` 以 `thread_id == session_id` 稳定标识工作流；`start()` 创建初始状态并运行；`resume(answer)` 先经 `aget_state` 确认存在待处理中断，再以 `Command(resume=...)` 恢复；从 `__interrupt__` 中提取 `PendingInput`（`clarification` / `confirmation`）；返回不含内部中断对象的可序列化状态。
- 缺失信息中断：`clarify` 节点在启用 Checkpointer 时调用 `interrupt(pending)`；恢复后通过 `Supervisor.apply_clarification` 校验用户补充内容并与草稿合并（结构化字段更新或自然语言补充），仍缺失/格式错误则再次暂停询问，解析失败则明确报告失败；原始 `user_request` 不被覆盖。
- 用户确认（HITL）：`confirm_plan` 节点在审核通过且 `require_confirmation`（请求或 `REQUIRE_CONFIRMATION`）为真时暂停；支持 `{"approved": true}` / `"确认"` 等批准，`{"approved": false, "feedback": "..."}` 或文本反馈拒绝。拒绝会生成结构化问题并进入有界重规划，修订后再次审核与确认；达到重规划上限后以 `unresolved_issues` 收尾并保留问题。
- 用户编辑：`apply_user_edit()` 支持局部字段更新（合并到原始请求并重新校验）、完整请求替换与反馈追加；未修改的日期、目的地、人数、预算口径、兴趣、偏好与特殊要求保持不变；无效编辑被 Pydantic 拒绝。
- 失败恢复与重试分类：失败规划/解析以明确状态与安全错误摘要结束（`failed` / `plan_error` / `final_response.error`）；工具与模型仅对暂时性错误有限重试；恢复调用在不处于暂停状态时抛出 `WorkflowStateError`。
- CLI：默认使用 Checkpointer + `WorkflowRunner`；`--interactive` 通过真实 resume 回答澄清与确认，`--confirm` 要求确认后收尾；`--single` 仍可运行 M1 单 Agent 流程。
- 测试：路由（确认/恢复后路由）、用户编辑约束保留、澄清中断-无效编辑-有效恢复、文本补充恢复、确认批准、确认拒绝后修订并再次确认、连续拒绝触发重规划上限、用户编辑后计划版本递增、SQLite Checkpointer 跨“重启”（关闭并重新打开）恢复、规划失败明确报告。

验证命令与结果（2026-12-25）：

```bash
uv run pytest
"y" | uv run python -m app.cli demo --confirm --interactive
"2026-05-01 到 2026-05-05" | uv run python -m app.cli plan --interactive "计划去大阪旅行5天，2人，人均预算8000元，喜欢美食"
```

- `pytest`：105 passed in 1.59s（全部离线）。
- 交互确认 CLI：退出码 0，确认后生成最终行程。
- 交互澄清 CLI：退出码 0，补充日期后续跑并生成行程。

当前已知限制（截至 M4）：

- 尚未提供 HTTP API、SQLite 计划仓储、SSE 与 UI（M5 实现）；CLI 计划不落库。
- 确认/澄清中断依赖 Checkpointer；未配置 Checkpointer 时澄清会结束本次运行并返回问题，确认会被跳过（API/CLI 始终配置 Checkpointer）。

## M5 — API, Persistence, and UI（已完成）

实现内容：

- `app/storage/repository.py`：SQLite `trips` / `trip_versions` / `trip_events` 表；线程安全的仓储 API（创建、读取、运行上下文更新、保存工作流状态、失败标记、计划版本列表、事件追加与按 `after_id` 读取）；`WAL` 模式 + 文件持久化，测试使用临时数据库。计划存储与 LangGraph Checkpoint 存储职责分离。
- `app/observability/events.py`：`EventBus`（按 trip 订阅的实时 SSE 队列）与 `make_event_sink()`（写入事件表并广播）。
- `app/services/trip_service.py`：`TripService` 协调创建、恢复、用户修改/重规划、持久化与 `trip_created`/`trip_updated`/`trip_resumed`/`workflow_failed` 服务级事件；用户修改经 `apply_user_edit` 校验并保留未修改约束；新运行使用独立 `thread_id`，`plan_version` 从上一版继续递增；异常转为安全错误并标记 trip 失败。
- API（`app/api/`、`app/main.py`）：
  - `POST /api/trips`（`query` 或结构化 `request`，可 `require_confirmation`）→ 201（完成/失败/等待澄清/等待确认）；同步运行至终止或暂停。
  - `GET /api/trips/{trip_id}`；`PATCH /api/trips/{trip_id}`（局部 `updates` 合并并校验、完整 `request` 替换、`feedback` 追加，触发重新规划）；`POST /api/trips/{trip_id}/resume`（澄清答案或确认决定）；`GET /api/trips/{trip_id}/versions`；`GET /api/trips/{trip_id}/events`（SSE 回放 + `follow` 实时订阅 + `after_id`）；`GET /health`；OpenAPI `/docs`。
  - 统一错误体 `{"error": {"code", "message", "details?"}}`：404 `trip_not_found`、409 `invalid_workflow_state`、422 `invalid_user_input` / `validation_error`、500 安全错误；不暴露原始 provider 异常。
  - `TripRecord` 响应包含请求快照、计划、评审、警告、待处理输入、最终响应、`trace`（Agent/工具执行记录）、计划版本与时间戳。
- Streamlit UI（`frontend/app.py` + `frontend/api_client.py`）：请求表单、等待澄清输入、确认/拒绝+反馈、每日行程与交通/费用、费用明细与剩余预算、审核问题、提示与 Mock 数据声明、来源表、Agent/工具执行轨迹、SSE 事件回放、计划版本、局部修改并重新规划；API 不可用/错误时显示安全提示。
- 容器化：`Dockerfile`（uv + Python 3.12 slim，默认 Mock、SQLite Checkpoint）、`docker-compose.yml`（api 8000 + ui 8501，共享数据卷，API healthcheck）、`.dockerignore`。
- 测试：仓储/版本/事件通过 API 集成测试覆盖；FastAPI 测试覆盖创建（结构化与自然语言）、查询、澄清暂停与恢复、确认暂停与批准、PATCH 约束保留与版本递增、无效更新/未知字段/空请求/重复来源 422、未知 trip 404、非暂停恢复 409、SSE 回放与 `after_id`、应用重启后计划检索、OpenAPI/健康检查；E2E 覆盖完整请求 → 校验 → 持久化 → 检索、评审失败触发重规划（版本递增）、重规划上限带未解决问题收尾；Streamlit AppTest 覆盖页面渲染、表单提交与计划展示（mock API）；前端纯函数单测。

验证命令与结果（2026-12-25）：

```bash
uv run pytest
uv run uvicorn app.main:app --port 18002     # 另开终端验证
uv run streamlit run frontend/app.py --server.port 18502 --server.headless true
docker build -t tripmate:test .
docker run -d --name tripmate-test -p 18000:8000 tripmate:test
docker compose config -q
```

- `pytest`：123 passed in 6.14s（全部离线）。
- 本地 Uvicorn：`/health` 200、`POST /api/trips` 201 且 `status=completed`、`/api/trips/{id}/events?follow=false` 返回 SSE 事件、`/docs` 200。
- Streamlit：`/_stcore/health` 200、首页 200。
- Docker：镜像构建成功；容器内 `/health` 200、`POST /api/trips` 201（澄清分支 `awaiting_clarification`）；`docker compose config -q` 通过。

当前已知限制（截至 M5）：

- `POST /api/trips` 同步运行到完成或暂停，不提供后台任务队列；SSE 对已完成/已暂停 trip 主要用于事件回放，`follow=true` 可跟踪并发的创建/恢复/修改运行。
- UI 修改表单仅暴露预算、人数、节奏与反馈；其它字段可通过 API 的 `updates`/`request` 提交。
- 单进程 SQLite + 内存 EventBus；多实例部署、实时跨进程事件不在当前范围。

## M6 — Evaluation and Delivery（已完成）

实现内容：

- 评估数据集 `eval/datasets/requests.json`（version 1.0，10 个用例）：标准单城市、多城市自然语言、紧预算触发重规划、缺失字段澄清恢复、高密度紧凑行程、冲突约束/重试上限、Provider 超时部分失败、持续规划缺陷/重试上限、评审触发重规划成功、用户修改后重新规划。
- `eval/metrics.py`：纯函数计算 8 项确定性指标（Task Completion / Constraint Satisfaction / Budget Violation / Schedule Conflict / Tool Success / Replanning Success / Average Execution Steps / Average Latency），处理零分母。
- `eval/runner.py`：固定 Mock 评估配置（不受本地 `.env` 真实 Provider 影响）；按用例构建 Provider/图/Checkpointer，支持 provider 超时注入、合成规划缺陷注入、澄清/确认 resume 动作、用户 patch 动作与约束保留检查；输出 JSON 与 Markdown 报告；全部期望满足退出码 0，否则列出未满足用例并返回 1；支持 `--limit` 与 `--case`。
- 生成并提交 `eval/reports/results.json` 与 `eval/reports/summary.md`（Mock 模式，不联网、无凭据）。
- 测试：`tests/unit/test_eval_metrics.py`（指标计算、零分母、归一化、数据集完整性/非法输入拒绝）、`tests/integration/test_eval_runner.py`（完整 10 用例期望、报告写出、limit/case 过滤）。
- 文档交付：重写 `README.md`（状态、能力、架构、快速开始、配置、结构、限制、文档索引）；新增 `docs/EVALUATION.md`（数据集、指标定义、运行、结果解读、限制）与 `docs/DEMO.md`（CLI/API/UI/HITL/重规划/持久化/Docker 演示步骤与预期）；更新 `docs/PROGRESS.md`；确保 `docs/ARCHITECTURE.md`、`docs/API.md`、`docs/SETUP.md`、`docs/HARNESS.md`、`docs/RELIABILITY.md` 与实现一致。

验证命令与结果（2026-12-25，本机）：

```bash
uv run pytest
uv run python -m eval.runner
uv run python -m app.cli demo
```

- `pytest`：130 passed in 6.22s（全部离线；包含 unit/integration/e2e/UI smoke）。
- `eval.runner`：退出码 0，10/10 用例满足期望；task_completion_rate=1.0、constraint_satisfaction_rate=0.8、budget_violation_rate=0.1、schedule_conflict_rate=0.1、tool_success_rate=0.9792、replanning_success_rate=0.5、average_execution_steps=9.4、average_latency_ms=45.0（延迟为机器相关观测值）。
- `app.cli demo`：退出码 0，生成 5 天结构化行程与执行轨迹。
- Docker（M5 已实测）：镜像构建成功；容器内 `/health` 200、`POST /api/trips` 201；`docker compose config -q` 通过。

交付说明：

- 新开发者可按 [../README.md](../README.md) 与 [SETUP.md](SETUP.md) 使用 `uv sync` 复现 CLI、API、UI 与 Docker 演示。
- 测试使用声明命令即可离线运行；评估结果可复现（Mock 模式除延迟/时间戳外确定性）。
- 已知限制已在 README 与 [EVALUATION.md](EVALUATION.md) 记录：仅 Mock 数据 Provider、真实 LLM 未自动评估、单进程同步 API/EventBus、SQLite 仅单实例演示、Token 预算依赖 Provider usage、不实现真实预订/支付/汇率换算、UI 不包含地图等。

## 后续增强 — 真实 LLM 与 Live 开放数据模式（2026-12-25）

> 该增强取代 M6 阶段“仅 Mock 数据 Provider”的状态；M6 的评估/测试基线保持不变。

实现内容：

- 新增 `app/services/live_provider.py`：实现 `TravelDataProvider` 六类接口的真实版本：
  - Nominatim 地理编码/范围（带节流与缓存）；
  - OpenStreetMap Overpass 景点/餐厅/地点详情（notable 查询 + 兜底查询，主/备 Overpass 实例，摘要缓存）；
  - Open-Meteo 预报/近期与历史归档天气；
  - routing.openstreetmap.de 的 OSRM 兼容步行/驾车路线（`transit` 明确不可用，不编造）；
  - Wikipedia 中文/英文目的地简介（标题直查、英文回退）。
  - 所有记录带真实 `source_name`、`source_url`、`retrieved_at`、`data_origin=provider`；价格/评分/时长缺失时保持 `None`，仅在 `fee=no` 或 `charge` 明确带三位币种代码时解析费用；不做猜测。
  - HTTP 422/5xx/超时映射为可重试 Provider 错误；GET 与 Overpass 有有限重试/备用实例，Nominatim 遵守最小间隔；Wikimedia User-Agent 使用带可联系 URL 的默认值，并可通过 `LIVE_USER_AGENT` 覆盖。
- 配置/工厂：`Settings` 增加 live 端点、UA、HTTP 超时、Nominatim 间隔；`create_travel_provider` 支持 `TOOL_PROVIDER=live`；`.env.example` 记录可用变量。
- 真实模式不静默混用 Mock：`PlannerAgent` 在 live 模式禁用固定 CNY 交通票价表；`assemble_plan` 对开放数据与“未估算本地交通费用”给出明确警告。
- 真实 LLM 适配：Research 提示词增加“每个目的地每类搜索一次、避免重复/过多 `get_place_details`”等约束；工具默认候选数提高（景点 8、餐厅 6），以支持多天行程并控制真实模型工具循环；CLI 统一 UTF-8 输出（`errors=replace`），修复 Windows 下真实内容（如 Wikipedia 含非 GBK 字符）打印 JSON 失败的问题。
- 测试：新增 `tests/unit/test_live_provider.py`（MockTransport 覆盖搜索/缓存/详情/天气/路线/百科/错误映射/备用 Overpass/规划组装 live 模式）与 `tests/unit/test_cli.py`（stdio 配置）；总测试数 142。
- 文档：新增 [LIVE.md](LIVE.md)；更新 `README.md`、`SETUP.md`、`DEMO.md`、`ARCHITECTURE.md`、`.env.example`，补充来源/署名、汇率与价格规则、真实模式配置、限制与演示步骤。
- Docker Compose：API 容器的 `LLM_*`、`TOOL_PROVIDER`、`LIVE_USER_AGENT` 与真实模式超时/重试参数改为从项目根目录 `.env` 插值（未设置时仍默认 Mock），因此本地 `.env` 切换为 live 后 `docker compose up --build` 同样使用真实模式；`docker compose config -q` 验证通过。

验证命令与结果（2026-12-25，本机）：

```bash
uv run pytest
uv run python -m app.cli plan "计划 2026-12-26 到 2026-12-26 去大阪旅行，2人，总预算50000日元，喜欢历史和美食，行程轻松一点，要求：包含本地美食" --json
```

- `pytest`：142 passed in 9.56s（全部离线；Live Provider 测试使用 `httpx.MockTransport`，不访问网络）。
- Live Provider 手动冒烟（真实网络，不进入 pytest）：大阪景点、餐厅、Open-Meteo 预报、Wikipedia 摘要、地点详情、步行路线均返回真实来源；例如大阪城 `osm:way:34619038`，`source_url=https://www.openstreetmap.org/way/34619038`，费用 700 JPY，天气来源 Open-Meteo forecast API。
- 真实 LLM + Live 端到端（本地 `.env`：`LLM_PROVIDER=openai`、模型 `deepseek-flash`、`TOOL_PROVIDER=live`；请求：大阪 1 天、2 人、总预算 50000 JPY、兴趣历史/美食、轻松、要求包含本地美食）：
  - 最终状态 `completed`，`plan_version=1`，`review_status=passed_with_warnings`；
  - 费用总额 1400 JPY（大阪城门票 700 JPY × 2 人），其余地点价格未知按 0 计并给出警告；
  - 6 条 Agent 记录均 completed（Supervisor、3 个 Research 分支、Planner、Reviewer）；7 次工具调用均 success（search_attractions、search_restaurants、get_weather、2×search_destination_info、2×get_place_details）；无模型/工具错误；
  - 计划来源包含 OpenStreetMap（具体 OSM 对象 URL）、Open-Meteo 预报、Wikipedia（中文）条目 URL；
  - 语义 Reviewer 给出 8 条 warning/info 级建议（折返、名称音译、雨天备选、价格缺失等），未伪装通过错误。
  - 说明：真实 LLM 调用较慢（本机单次规划/审核约 1–2 分钟，整趟数分钟）；首次 2 天验证因 CLI 在 Windows 重定向输出时 GBK 编码失败而退出，已通过 CLI UTF-8 配置修复后重跑上述 1 天请求成功。

已知限制（真实模式）：见 [LIVE.md](LIVE.md) 与 README；真实公开数据不保证完整/实时，当前不支持汇率换算、本地交通费用估算和 `transit` 路线；真实 LLM 行为的确定性/质量不在自动 Mock 评估覆盖范围。


## M8 — Live data freshness and cache observability（已完成）

实现内容：

- Live Provider 的地理编码、地点详情、Overpass 原始查询与聚合结果均改为 TTL 缓存；默认 TTL 分别为 24 小时、6 小时、30 分钟。未命中/空结果采用 5 分钟短 TTL，防止短暂性数据缺失长期污染缓存。
- TTL 可通过 `LIVE_GEOCODE_CACHE_TTL_SECONDS`、`LIVE_PLACE_CACHE_TTL_SECONDS`、`LIVE_OVERPASS_CACHE_TTL_SECONDS`、`LIVE_NEGATIVE_CACHE_TTL_SECONDS` 调整；使用单调时钟计算过期时间，不依赖系统墙上时钟。
- 增加 `LiveOpenDataProvider.cache_stats`，统计命中、未命中、过期与当前条目数；读取统计不会改变命中/未命中计数。
- 保留同一次 notable + fallback 合并查询中地点对象的一致性，避免重复 OSM 条目因不同抓取时间戳产生不必要差异。
- 计划生成时附带调研质量摘要：候选地点数、目的地覆盖数、价格/开放时间/坐标缺失数、已查询路线中的可用数。仅报告可观测的完整性指标，不构造主观质量分数，不补造缺失事实。
- 测试覆盖正向缓存命中、Overpass TTL 过期后刷新、地理编码缓存复用、负向缓存短 TTL、数据质量摘要与原有异常响应行为。

验证（GitHub Actions，commit `15a811d6c7ef5e6b32268bf19ccf70daa55b257e`）：

- Python 3.11：**157 passed**。
- Python 3.12：**157 passed**。
- 两个环境均通过依赖安装、compileall 与完整离线 pytest。
- CI：[run 51777613800](https://github.com/2530270770/TripMate-Multi-Agent/actions/runs/51777613800)。


## M9 — Live data acceptance and delivery close-out（进行中）

目标：把真实数据验收从“临时手动请求”变成可复现、可留档的操作流程，同时继续将真实网络检查与离线 CI 分离。

已实现：

- 新增 `scripts.live_smoke`：显式构造 Live Provider，不受本地 `TOOL_PROVIDER` Mock 覆盖影响；按城市检查景点、餐厅、次日天气、Wikipedia 简介，并可选检查两个候选景点之间的步行路线。
- 输出带时间戳的 JSON/Markdown 报告，记录来源、各数据类别覆盖、缓存统计、地点重复率，以及价格/开放时间/坐标缺失率；不生成虚构数据或主观综合评分。
- 新增纯离线测试，验证质量指标计算和 partial 报告内容；真实网络请求不放入 pytest，避免公共服务限流和 CI 不稳定。
- README 与 LIVE 文档更新了收尾状态和可复制的验收命令。

离线验证（GitHub Actions，commit `80d2cf6e6915ca55484cd4dd809e0aa0550e8069`）：

- Python 3.11：**159 passed**。
- Python 3.12：**159 passed**。
- 两个环境均通过依赖安装、compileall 与完整 pytest。
- CI：[run 51779395082](https://github.com/2530270770/TripMate-Multi-Agent/actions/runs/51779395082)。

待完成的最终验收：

1. 在可联网环境运行 `uv run python -m scripts.live_smoke`，检查报告中的大阪/京都数据覆盖与错误。
2. 若要验证完整真实 LLM 工作流，配置支持 tool calling 的模型后运行真实 CLI 请求；确认 Agent/Tool 轨迹、来源与 Reviewer 结果，不把 Mock LLM 测试当作真实模型验收。
3. 将实际 Live Smoke 报告中的关键结果整理进交付记录。网络检查必须由真实运行环境执行，CI 只验证离线逻辑与脚本可编译。

## M10 — MCP 高德工具与 Milvus 长期偏好记忆（已完成）

**缺口分析**：对照项目描述，LangGraph 多 Agent、三路并行调研、双层审核、工具白名单、FastAPI/SQLite 持久化等均已实现；缺失的两项核心能力是 **MCP 协议接入高德地图** 与 **基于 Milvus 的用户长期记忆**。

实现内容：

- 依赖与配置：新增 `mcp>=2.4,<3`（使用 MCP 2.x `MCPServer`/`ClientSession` API）与 `pymilvus>=2.5`；`Settings` 增加高德 MCP（开关/传输/端点/Key/工具子集/超时）与记忆（Milvus/集合/embedding/top-k/阈值）配置；`.env.example` 与 Compose 环境变量同步。
- MCP 集成（`app/mcp/`）：
  - `amap.py`：高德 Web 服务适配器（天气、地理编码、逆地理编码、输入提示）；显式错误映射，Key 只经请求参数/环境变量传递。
  - `amap_server.py`：随仓库提供的 MCP Server（四个工具，stdio），未知/缺失字段不补造。
  - `client.py`：官方 MCP Python SDK 客户端，支持 `stdio` 与 `streamable_http`；工具发现分页、结果解析、安全错误分类与生命周期管理。
  - `tools.py`：MCP `inputSchema` → 严格 Pydantic 参数模型；结果归一化为 `WeatherInfo` / `Place`；注册为 Harness `ToolSpec`（`allowed_agents={research}`，分支白名单在 `ResearchAgent` 中限制）。
  - `runtime.py`：启动时连接并发现工具；不可用/缺失工具只产生安全 warning，写入 `/api/system/status`，不崩溃、不静默降级为合成数据。
  - `ResearchAgent._collect` 支持 MCP 工具结果；Mock LLM 在工具可用时会发起 MCP 调用以便离线演示；提示词补充 MCP 使用规则与数据未知项约束。Harness 的执行循环仍负责模型决策 → 工具执行 → 结果回写 → Agent 汇总。
- 长期记忆（`app/memory/` + 工作流/API/UI/CLI）：
  - 确定性偏好提取（`pace`/`origin`/`interest`/`requirement`/`transport`/`accommodation`/`budget_style`/`feedback`），利用 draft 显式字段避免把默认节奏误记为偏好；稳定 `memory_id` 实现重复偏好 upsert。
  - OpenAI 兼容 embeddings 客户端（严格校验响应数量/维度/有限值，错误安全映射）。
  - `MilvusMemoryStore`：惰性建集合、按 `user_id` 过滤、COSINE 检索、相似度阈值、维度不一致显式失败；使用 `consistency_level="Strong"` 修复写后立即召回不可见的问题（真实 Milvus 验证发现并修复）。
  - `UserMemoryService`：recall 注入 Planner 的 `ContextManager.extra.recalled_preferences`；完成后 remember 写入；失败转为 warning，不阻塞规划、不伪造记忆。
  - 工作流：`TravelState`/`make_initial_state` 增加 `user_id`、`user_memory`；需求解析/澄清成功后召回；`finalize`/`finalize_with_warnings` 写入；新增 `memory_recalled`/`memory_recall_failed`/`memory_updated`/`memory_write_failed` 事件。
  - API/持久化：`POST /api/trips` 接受 `user_id`；`TripRecord` 暴露 `user_id`、`memory`（召回/写入摘要）；SQLite 增加 `user_id`/`memory_json` 列并为旧库自动迁移；`GET /api/memories` 查看偏好；`GET /api/system/status` 返回 MCP/记忆安全诊断；`memory_store_error` → 503。
  - UI/CLI：表单可选“用户 ID”并展示召回的长期偏好/写入条数/警告；`plan`/`demo` 支持 `--user-id`，文本输出与 JSON 状态包含记忆信息。
- 文档：新增 [MCP.md](MCP.md)、[MEMORY.md](MEMORY.md)；更新 README、ARCHITECTURE、API、SETUP、`.env.example`、`docker-compose.yml`；新增可选 [docker-compose.milvus.yml](../docker-compose.milvus.yml)。
- 测试（全部离线）：`tests/unit/test_mcp_amap.py`、`test_mcp_integration.py`（含真实 stdio MCP 协议往返，使用测试专用 fake server）、`tests/integration/test_mcp_workflow.py`；`tests/unit/test_memory.py`、`test_milvus_store.py`、`tests/integration/test_memory_workflow.py`（含跨会话召回注入、失败降级、API roundtrip、旧 SQLite 迁移）。

验证命令与结果（2026-12-26，本机）：

```bash
uv run python -m compileall -q app eval tests
uv run pytest
uv run python -m app.cli demo --json      # TOOL_PROVIDER=mock LLM_PROVIDER=mock
uv run python -m eval.runner              # 同上隔离环境
docker compose config -q
docker compose -f docker-compose.milvus.yml config -q
```

- `compileall`：通过。
- `pytest`：**199 passed**（离线；新增 MCP/记忆/本地 embedding 测试全部通过）。
- CLI / 评估：在 Mock Provider + Mock LLM 环境下，CLI demo 退出码 0；评估运行器退出码 0、10/10 用例满足期望。
- 真实 Milvus 手动集成验证（Docker：`milvusdb/milvus:v2.6.27`、`milvusdb/minio:RELEASE.2024-12-18T13-15-44Z`、etcd v3.5.18；pymilvus 3.0.7）：集合自动创建、upsert、按 `user_id` 过滤的 COSINE 检索、用户隔离、list、同 ID 覆盖、维度冲突检测、service recall/remember 全部通过；临时集合已删除。首次验证发现 Milvus 默认最终一致性导致写后检索为空，已通过创建/检索/查询使用 `Strong` 一致性修复并复验通过。
- 完整 FastAPI 应用 + 真实 Milvus 端到端验证（M10 阶段使用本地 OpenAI 兼容 embeddings 桩；M11 已改用真实本地 BGE 模型复验）：`create_app` 生命周期创建记忆服务，两次 `POST /api/trips`（同 `user_id`）分别得到 `stored_count=4 / recalled=0` 与 `recalled=4`，`GET /api/memories`、`GET /api/system/status` 正确，无 warnings；临时集合已删除。
- 内置高德 MCP Server：使用假 Key 启动 stdio 子进程并成功发现四个工具（未发起真实高德请求）。
- 未在 M10 当时环境验证：真实高德 Key 的线上回调、真实 embedding 服务与真实 LLM 的语义质量；官方托管高德 MCP 端点的输入提示可用性（后续 M11 已完成真实高德/本地 embedding/真实 LLM 验收）。

当前已知限制（截至 M10）：

- 记忆默认关闭；启用需 Milvus 与真实 embedding 服务；集合向量维度与模型绑定；无单条记忆删除/编辑 API；`user_id` 尚无认证绑定。
- MCP 仅支持四个高德工具名；官方托管端点若缺少输入提示工具，会在 `missing_tools`/warning 中显式提示；远程工具返回非 JSON 时只能保留原始文本，无法归一化。
- 真实 LLM/MCP/embedding 质量不在离线自动评估范围内；M10 验证使用真实 Milvus 与真实 MCP 协议，但高德调用使用 Mock HTTP/测试 Server。

## M11 — 全真实运行验收（2026-12-26）

用户要求实际运行与验收**不得使用 fake/mock**；仓库离线单测仍按 `AGENTS.md` 保留 fixture 做无网络回归，两者分离。

实现内容：

- **本地真实 embedding provider**：新增 `EMBEDDING_PROVIDER=local`（`app/memory/embeddings.py` 的 `LocalEmbeddings`），使用 `fastembed` (ONNX Runtime) 加载本地开源模型 `BAAI/bge-small-zh-v1.5`（512 维，约 90MB，首次下载并缓存到 `EMBEDDING_CACHE_DIR`，之后离线推理、无需 API Key）。惰性加载、工作线程串行推理、严格向量校验；新增配置 `EMBEDDING_PROVIDER`、`EMBEDDING_CACHE_DIR`，`create_memory_service` 支持 `local` 装配（缺少模型时报配置错误）；新增 `fastembed` 依赖与相关文档/Compose 环境变量。
- **真实 LLM 调研步数修复**：Research Agent 原固定 `max_steps=4`；真实 `deepseek-flash` + 高德 MCP + Live Provider 工具下 4 步不足，部分分支出现 `max_steps_exceeded`。现改为遵循 `settings.max_agent_steps`（默认 6）；在真实运行中三个 Research 分支均正常 `completed`。
- **日志密钥泄漏修复**：首次真实高德调用时发现高德 MCP 子进程的 httpx INFO 日志会输出带 `key=` 的请求 URL。新增 `SecretRedactionFilter` 与查询参数/环境变量密钥脱敏，并在应用与 MCP 子进程中将 httpx/httpcore 日志级别设为 WARNING；重新真实验证确认输出中无 Key。
- 本地 `.env`（不提交）配置为真实运行：`LLM_PROVIDER=openai`（`deepseek-flash`）、`TOOL_PROVIDER=live`、`AMAP_MCP_ENABLED=true`（stdio）、`MEMORY_BACKEND=milvus`、`MILVUS_URI=http://localhost:19530`、`EMBEDDING_PROVIDER=local`、`EMBEDDING_MODEL=BAAI/bge-small-zh-v1.5`。

真实验证结果：

- 真实 LLM 能力：使用现有 USTC 网关 Key 做函数调用探针，`deepseek-flash` 正确返回 `add(17, 25)` tool call 并给出结果。
- 真实高德 MCP：`AMAP_MCP_ENABLED=true` 启动内置 stdio MCP Server，四个工具 `maps_weather` / `maps_geo` / `maps_regeocode` / `maps_input_tips` 全部经真实高德 Web 服务调用成功（北京预报、天安门地理编码/逆地理编码、故宫输入提示），结果 `data_origin=provider`；修复日志后确认输出不含 Key。
- 真实本地 embedding：`BAAI/bge-small-zh-v1.5` 下载并加载成功（512 维）；真实 `UserMemoryService` + 真实 Milvus：首轮 recall 为空，写入 6 条，再召回 5 条（相似度 0.5308～0.7004），`other-user` 召回为空，list 返回 6 条，无 warning；临时集合随后删除。
- 真实 FastAPI + SQLite + 本地 BGE + 真实 Milvus + 真实 LLM + Live + 高德 MCP 端到端（临时集合）：
  - 周一（2026-12-28）1 天硬性要求“想看故宫”：修复步数后 Research 三分支 `completed`（steps 6/4/5），真实高德四工具全部 `success`，Planner/Reviewer 均真实完成；系统正确判定 `review_status=unresolved_issues`（故宫周一闭馆与固定日期/要求不可同时满足），并给出可执行的改期/替代建议。第二次同 `user_id` 运行召回 4 条偏好（相似度 0.4902～0.7318）；这是真实不可满足约束，不是系统故障。
  - 周二（2026-12-29）1 天：`status=completed`、`review_status=passed_with_warnings`、`review_passed=true`、`replan_attempts=0`、`plan_version=1`；Research 三分支 `completed`（steps 5/6/5），高德四工具全部 `success`，行程包含高德来源餐厅（如四季民福故宫店、南门涮肉），全部来源为 `provider`（另含未被路线服务覆盖的 `unknown` 交通证据，未伪造），无任何 `mock` 来源；`memory.stored_count=5`。
  - 另一轮 2 天真实运行同样验证：首次 store 6 条，第二次同用户召回 5 条（相似度 0.5268～0.7220）并触发真实 Reviewer 重规划（`plan_version=2`）。
- 离线回归：`uv run python -m compileall -q app eval tests` 通过；`uv run pytest -o addopts="" -q` → **199 passed**。

说明与限制：

- 上述“真实”指实际网络/模型/数据库调用；仓库自动化测试中的 fake/fixture 仅用于离线回归，不参与真实运行验收。真实高德 Key、LLM Key 未写入仓库文件（`.env` 已 gitignore；检查未发现密钥进入被跟踪/数据文件）。
- 真实高德/LLM 已消耗实测额度；高德 Key 在执行期间曾于一次 stderr 调试输出中出现，随后修复日志脱敏；建议在高德控制台重置该 Key 后继续使用。
- 本地 embedding 首次使用需下载模型（本机实测约 28 秒，之后缓存）；模型维度变化需使用新集合。真实计划的票价/开放时间仍可能缺失，系统保持 unknown 并提示。
