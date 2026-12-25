# TripMate — Multi-Agent 智能旅行规划系统

> 基于 Multi-Agent 与轻量级 Agent Harness 的智能旅行规划系统。项目目标是探索 Agent 协作、工具调用、上下文管理、执行控制与可靠性设计。

**项目状态：M1–M5 已完成（MVP + LangGraph Multi-Agent + Agent Harness + Checkpoint/HITL + FastAPI/SQLite/Streamlit）；M6（评估与交付）按 `docs/DEVELOPMENT_SPEC.md` 收尾中。**

## 快速开始（M1–M5 已可用）

默认使用离线 Mock LLM 与 Mock 旅行数据，无需任何 API Key：

```bash
uv sync
uv run python -m app.cli demo                         # 内置的大阪+京都 5 天示例
uv run python -m app.cli plan "2026-05-01 到 2026-05-03 去大阪和京都旅行，2人，人均预算8000元，喜欢动漫、美食、自然和历史，行程轻松一点，要求：不要安排太满"
uv run pytest                                         # 单元 + 集成 + 端到端测试
```

Web 演示（两个终端，或使用 Docker Compose）：

```bash
# 终端 A：API（OpenAPI 文档：http://127.0.0.1:8000/docs）
uv run uvicorn app.main:app --reload
# 终端 B：Streamlit UI（http://localhost:8501）
uv run streamlit run frontend/app.py
# 或者一键启动 API + UI
docker compose up --build
```

- M1 已实现：集中配置、LLM Factory、Mock LLM/Provider、Pydantic 数据契约、工具注册/执行（超时、重试、权限、预算）、执行循环、单 Agent 端到端流程、CLI、确定性预算/行程校验。
- M2 已实现：LangGraph 类型化工作流状态、Supervisor / Research / Planner / Reviewer 四个 Agent 角色、三个并行研究分支（景点/餐厅/天气与目的地信息）与确定性合并、确定性校验 + LLM 语义审核、条件路由与有界重规划（默认最多 2 次）、部分失败降级与高可观察性事件。
- M4 已实现：LangGraph Checkpointer（内存 / SQLite）、缺失信息的 `interrupt` 暂停与用户补充后恢复、计划确认（`--confirm` / `require_confirmation`）、拒绝确认触发有界重规划、用户局部修改校验并保留未修改的原始约束、失败状态明确报告。详见 [docs/RELIABILITY.md](docs/RELIABILITY.md)。
- M5 已实现：FastAPI 接口（创建/查询/修改/恢复/版本/SSE 事件）、SQLite 计划与版本/事件持久化、应用重启后计划仍可检索、Streamlit 表单/澄清/确认/每日行程/费用/审核/来源/执行轨迹/修改重规划页面、Dockerfile 与 Docker Compose。详见 [docs/API.md](docs/API.md) 与 [docs/SETUP.md](docs/SETUP.md)。
- 当前进度与每阶段验证结果见 [docs/PROGRESS.md](docs/PROGRESS.md)，环境说明见 [docs/SETUP.md](docs/SETUP.md)。
- 架构说明见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)，Harness 治理细节见 [docs/HARNESS.md](docs/HARNESS.md)。后续阶段将加入 Checkpoint/HITL、FastAPI/SQLite/Streamlit 与评估报告。

TripMate 不只是一个根据提示词生成旅游攻略的聊天机器人。它通过多个专业 Agent 协作完成旅行信息收集、行程规划和方案审核，并通过轻量级 Harness 统一管理 Agent 的工具调用、上下文、执行预算和异常处理。

---

## 1. 项目目标

用户输入目的地、日期、预算、兴趣偏好和出行节奏，系统完成：

1. 解析旅行需求，提取结构化约束。
2. 搜索景点、餐厅、天气和交通等信息。
3. 根据搜索结果制定每日行程。
4. 计算预算并检查时间安排。
5. 审核行程，必要时触发有限次数的重新规划。
6. 支持用户提出修改，并在保留原始约束的前提下更新计划。
7. 记录 Agent、工具和工作流执行过程，便于调试与评估。

### 示例

用户：

> 计划去日本关西旅行 5 天，预算 8000 元，喜欢动漫、美食和自然风景，希望行程不要太赶。

预期输出包括：

- 每日行程和活动时间段
- 景点、餐厅及地点信息
- 地点之间的交通路线和预计耗时
- 每日及总预算估算
- 时间冲突、预算超限等约束检查结果
- 数据来源和信息可信度提示

**设计原则：LLM 负责理解、规划和语义判断；确定性代码负责计算、校验和执行控制。** 例如预算汇总、时间重叠检测和工具调用次数限制由代码完成，不依赖模型自由心算。

---

## 2. 核心能力

| 模块 | 主要能力 |
|---|---|
| Travel Requirement Parsing | 将自然语言需求转换为结构化旅行约束 |
| Multi-Agent Orchestration | Supervisor 协调 Research、Planner、Reviewer |
| Tool Calling | 搜索景点、餐厅、天气和路线等外部信息 |
| Structured Output | 使用 Pydantic 定义 Agent 间的数据契约 |
| Agent Harness | 统一管理工具、上下文、执行预算和异常 |
| Itinerary Validation | 检查时间冲突、预算超限和行程约束 |
| Replanning | 根据审核意见或用户反馈调整计划 |
| Checkpoint & HITL | 保存工作流状态，并支持用户确认/修改 |
| Observability & Evaluation | 记录执行轨迹，评估任务完成情况和可靠性 |

---

## 3. 系统架构

系统按职责划分为五层：

1. **API Layer**：接收旅行需求、查询计划和提交修改。
2. **Multi-Agent Orchestration**：通过 LangGraph 管理 Agent 工作流和共享状态。
3. **Agent Harness**：统一管理单个 Agent 的执行、工具调用、上下文和预算。
4. **Tools & Services**：封装外部数据源及确定性业务逻辑。
5. **Persistence & Observability**：持久化旅行计划和工作流状态，记录日志与执行轨迹。

```mermaid
flowchart TB
    U[User / Frontend] --> API[FastAPI]
    API --> GRAPH[LangGraph Orchestration]

    subgraph MA[Multi-Agent Layer]
      SUP[Supervisor]
      RES[Research Agent]
      PLAN[Planner Agent]
      REV[Reviewer Agent]
      SUP --> RES
      RES --> PLAN
      PLAN --> REV
      REV -->|通过| SUP
      REV -->|需要调整| PLAN
    end

    GRAPH --> MA
    MA --> H[Agent Harness]

    subgraph HARNESS[Harness Components]
      LOOP[Execution Loop]
      REG[Tool Registry]
      EXEC[Tool Executor]
      CTX[Context Manager]
      BUD[Budget Manager]
      MW[Middleware / Retry / Timeout]
    end

    H --> HARNESS
    HARNESS --> TOOLS[Travel Tools & Services]
    TOOLS --> EXT[Maps / Places / Weather APIs]
    GRAPH --> STORE[SQLite / Checkpointer]
    H --> OBS[Logging / Tracing / Metrics]
```

### 关键边界

- **LangGraph 负责跨 Agent 工作流**：State、Node、Edge、条件路由、并行分支和 Checkpoint。
- **Harness 负责单个 Agent 的执行治理**：工具注册与执行、调用限制、上下文访问、超时、重试和执行记录。
- **Tools / Services 负责业务能力**：外部 API 适配、预算计算、行程校验。
- 不重复实现 LangGraph 已提供的图调度和 Checkpoint 能力；自研 Harness 聚焦可复用的执行控制机制。

---

## 4. Multi-Agent 设计

第一版采用一个 Supervisor 和三个专业 Agent。控制 Agent 数量，优先保证职责清晰和协作闭环。

### 4.1 Supervisor Agent

**职责：工作流协调者**

- 理解用户目标并提取旅行约束。
- 决定需要收集的信息和执行步骤。
- 将任务分派给专业 Agent。
- 根据审核结果决定通过、重新规划或返回调整建议。
- 汇总结构化结果并生成最终响应。

Supervisor 主要负责决策和调度，不直接承担所有搜索、计算和校验工作。

### 4.2 Research Agent

**职责：旅行信息收集**

收集 Planner 所需的候选信息：

- 景点、餐厅和活动
- 地址、经纬度和所属城市
- 开放时间、门票等可获得信息
- 天气信息
- 数据来源、更新时间和字段可信度

候选工具：

| Tool | 功能 |
|---|---|
| `search_attractions` | 按城市和兴趣搜索景点 |
| `search_restaurants` | 搜索餐厅 |
| `get_place_details` | 获取地点详情 |
| `get_weather` | 查询天气 |
| `search_destination_info` | 搜索目的地补充信息 |

Research 可以并行执行互相独立的搜索任务，并在汇总时保留来源信息。未知或无法确认的数据应标记为未知，不能让模型编造。

### 4.3 Planner Agent

**职责：行程规划**

根据用户约束和 Research 结果生成结构化行程：

- 将景点分配到不同日期。
- 根据地理位置安排访问顺序。
- 考虑开放时间、游玩时长和交通耗时。
- 平衡用户兴趣、预算和每日活动强度。
- 输出每日活动、时间段、地点和费用估算。

Planner 输出 Pydantic 模型，而不是只有自然语言攻略。

### 4.4 Reviewer Agent

**职责：行程质量审核**

审核维度：

| 维度 | 检查方式 |
|---|---|
| 时间冲突 | Python 规则检查活动时间是否重叠 |
| 预算约束 | 使用预算服务汇总并比较预算上限 |
| 路线合理性 | 根据地图路线和交通时间检查 |
| 用户偏好 | LLM 结合需求检查兴趣覆盖和出行节奏 |
| 数据完整性 | 检查地点、时间、价格等关键字段是否缺失 |

采用 **确定性规则校验 + LLM 语义审核**。审核失败时返回明确的问题列表和修改建议；重规划次数必须受限。

---

## 5. LangGraph 工作流

核心流程：

```mermaid
flowchart TD
    A[用户提交旅行需求] --> B[解析需求 / Supervisor]
    B --> C[Research Agent]
    C --> D[Planner Agent]
    D --> E[Reviewer Agent]
    E --> F{审核通过?}
    F -->|是| G[生成最终计划]
    F -->|否| H{重规划次数是否耗尽?}
    H -->|否| D
    H -->|是| I[返回问题与调整建议]
    G --> J[展示计划 / 等待用户反馈]
    J --> K{用户提出修改?}
    K -->|是| B
    K -->|否| L[保存计划]
```

### 关键工作流能力

- **State**：在节点之间传递结构化旅行约束、搜索结果、行程和审核结果。
- **Conditional Routing**：根据审核结果选择结束或重新规划。
- **Parallel Execution**：并行执行独立的景点、餐厅和天气查询。
- **Checkpoint**：持久化工作流状态，支持中断后恢复。
- **Human-in-the-loop**：在需要用户确认或补充信息时暂停工作流。

### 初步 State 设计

```python
class TravelState(TypedDict):
    session_id: str
    user_request: dict
    travel_constraints: dict
    research_results: dict
    itinerary: dict | None
    review_result: dict | None
    revision_count: int
    status: str
    final_response: dict | None
```

实际实现时，字段内容由 Pydantic 模型约束；State 仅作为 LangGraph 工作流的数据容器。

---

## 6. Agent Harness 设计

Harness 是本项目的重要工程模块。目标不是重新实现一个完整 Agent Runtime，而是抽象出可复用、可测试的执行管理能力。

### 6.1 Execution Loop

管理单个 Agent 的执行过程：

1. 接收 Agent 任务和上下文。
2. 调用模型获取响应。
3. 判断是否需要调用工具或返回最终结果。
4. 通过 Tool Executor 执行工具。
5. 将工具结果写回上下文。
6. 继续执行，直到完成或达到限制。

限制最大执行步数，并处理异常和终止条件。LangGraph 仍然负责 Agent 之间的工作流调度。

### 6.2 Tool Registry

统一注册和发现工具：

- 工具名称、描述和参数 Schema
- 工具实现及可用状态
- Agent 可访问的工具范围
- 重复注册和未知工具处理

### 6.3 Tool Executor

统一执行工具调用：

1. 检查工具是否存在。
2. 检查 Agent 是否有调用权限。
3. 校验输入参数。
4. 执行超时控制。
5. 处理异常和有限重试。
6. 记录耗时、状态和结果摘要。
7. 返回统一的 ToolExecutionResult。

### 6.4 Context Manager

管理不同类型的执行上下文：

| Context | 内容 |
|---|---|
| User Context | 原始需求、偏好和长期约束 |
| Task Context | 当前任务目标和执行状态 |
| Research Context | 搜索结果及来源 |
| Itinerary Context | 当前行程版本 |
| Execution Context | Agent 步骤和工具调用摘要 |

重点保证用户修改计划时，原始预算、日期、出行人数等约束不会意外丢失。第一版先实现结构化存取和更新；上下文压缩作为后续优化。

### 6.5 Budget Manager

控制 Agent 执行资源，而不是用户的旅行预算。

| 限制项 | 初始策略（可配置） |
|---|---|
| Agent 最大执行步数 | 每个 Agent 设置上限 |
| 工具调用次数 | 每个任务设置总量上限 |
| 重规划次数 | 设置有限次数 |
| 总执行时间 | 设置任务级超时 |
| Token 使用量 | 在模型返回 usage 时累计并限制 |

第一版优先实现执行步数、工具调用次数、重规划次数和超时；Token 预算在模型接口能够稳定返回 usage 后接入。

### 6.6 Middleware / Retry / Timeout

提供可组合的执行钩子：

- Before Agent：检查输入、上下文和预算。
- Before Tool：检查权限、参数和调用限制。
- After Tool：记录执行结果和耗时。
- After Agent：校验输出、更新执行状态。
- On Error：分类异常，决定重试、降级或终止。

只对适合重试的暂时性错误进行有限重试；参数错误、权限错误等不可恢复错误不应盲目重试。

---

## 7. Tools & Services

工具层分为外部信息工具和确定性业务工具。

### 7.1 外部信息工具

| Tool | 功能 | 数据来源 |
|---|---|---|
| Attraction Search | 景点搜索 | Places / 搜索服务适配器 |
| Restaurant Search | 餐厅搜索 | Places / 搜索服务适配器 |
| Place Details | 地点详情 | 地点服务 |
| Weather | 天气查询 | 天气服务 |
| Route | 地点间路线 | 地图路线服务 |

外部服务通过 Adapter 封装，避免 Agent 直接依赖某一家 API。具体供应商、配额和费用在实现阶段确认，并通过环境变量配置密钥。

### 7.2 确定性业务工具

| Tool | 功能 |
|---|---|
| `calculate_budget` | 汇总交通、门票、餐饮等费用 |
| `validate_schedule` | 检查活动时间冲突 |
| `validate_budget` | 检查预算是否超限 |
| `validate_itinerary` | 汇总行程约束检查结果 |

第一版不实现真实机票、酒店或门票支付。系统提供信息查询和规划，不代替用户完成交易。

---

## 8. 核心数据模型

使用 Pydantic 建立 Agent 间的数据契约。以下为核心模型的概念示例，具体字段会在实现阶段逐步完善。

### TravelRequest

表示用户旅行需求：

- 出发地、目的地列表
- 开始日期和结束日期
- 预算及币种
- 出行人数
- 兴趣偏好
- 出行节奏

### Attraction / Place

表示候选地点：

- 名称、城市、地址、经纬度
- 地点类型和兴趣标签
- 门票价格、预计游玩时长
- 开放时间（可选）
- 来源和数据更新时间

### ItineraryItem

表示一天中的一个活动：

- 地点和活动类型
- 开始时间、结束时间
- 预计花费
- 到达该地点的交通信息

### DailyItinerary / TravelPlan

表示每日计划和完整旅行计划：

- 日期、城市和活动列表
- 每日预算
- 总预算估算
- 审核状态和问题列表
- 使用的数据来源

### AgentExecutionRecord / ToolExecutionResult

记录 Agent 和工具执行信息：

- 执行 ID、Agent / Tool 名称
- 执行状态、开始和结束时间
- 调用次数、耗时、Token usage（可用时）
- 错误类型和错误摘要

---

## 9. 项目目录规划

目录按阶段逐步创建，不要求第一天就实现所有模块。

```text
TripMate/
├── app/
│   ├── main.py
│   ├── config.py
│   ├── api/
│   │   ├── routes/
│   │   │   ├── travel.py
│   │   │   ├── itinerary.py
│   │   │   └── session.py
│   │   └── schemas/
│   ├── agents/
│   │   ├── base.py
│   │   ├── supervisor.py
│   │   ├── researcher.py
│   │   ├── planner.py
│   │   ├── reviewer.py
│   │   └── prompts/
│   ├── orchestration/
│   │   ├── graph.py
│   │   ├── state.py
│   │   ├── nodes.py
│   │   └── routing.py
│   ├── harness/
│   │   ├── execution_loop.py
│   │   ├── tool_registry.py
│   │   ├── tool_executor.py
│   │   ├── context_manager.py
│   │   ├── budget_manager.py
│   │   ├── middleware.py
│   │   └── retry.py
│   ├── tools/
│   │   ├── attraction_search.py
│   │   ├── restaurant_search.py
│   │   ├── weather.py
│   │   ├── route.py
│   │   ├── budget.py
│   │   └── itinerary_validator.py
│   ├── services/
│   │   ├── map_service.py
│   │   ├── weather_service.py
│   │   ├── budget_service.py
│   │   └── itinerary_service.py
│   ├── models/
│   │   ├── travel.py
│   │   ├── itinerary.py
│   │   └── execution.py
│   ├── storage/
│   │   ├── database.py
│   │   ├── checkpoint.py
│   │   └── repositories/
│   └── observability/
│       ├── logging.py
│       ├── tracing.py
│       └── metrics.py
├── frontend/
├── tests/
│   ├── unit/
│   ├── integration/
│   └── evaluation/
├── eval/
│   ├── datasets/
│   └── reports/
├── docs/
├── scripts/
├── .env.example
├── pyproject.toml
├── docker-compose.yml
└── README.md
```

### 依赖方向约定

- `models` 放置公共数据结构，不依赖 Agent。
- `orchestration` 管理工作流，不实现具体外部 API 逻辑。
- `agents` 负责角色职责和提示词，不直接操作数据库。
- `harness` 管理执行机制，不耦合旅游业务细节。
- `tools` 定义 Agent 可调用的工具。
- `services` 封装外部 API 和业务服务。
- `storage` 负责持久化。
- `observability` 提供统一日志、追踪和指标。

---

## 10. 技术栈

| 层次 | 技术 | 用途 |
|---|---|---|
| Language | Python 3.11+ | 核心开发 |
| LLM / Tools | LangChain | 模型调用、工具定义、结构化输出 |
| Orchestration | LangGraph | Multi-Agent 工作流、状态和路由 |
| Data Validation | Pydantic | 数据模型和参数校验 |
| Backend | FastAPI | HTTP API 和 SSE |
| HTTP Client | httpx | 异步调用外部服务 |
| Concurrency | asyncio | 并行搜索与异步执行 |
| Persistence | SQLite（初期） | 保存旅行计划和会话数据 |
| Checkpoint | LangGraph Checkpointer | 工作流状态持久化与恢复 |
| Database Upgrade | PostgreSQL（后期） | 多用户和长期数据存储 |
| Frontend | Streamlit 或 React（二选一） | 旅行需求和计划展示 |
| Testing | pytest | 单元、集成和评估测试 |
| Observability | logging；后续 LangSmith / OpenTelemetry | 执行日志和链路追踪 |
| Deployment | Docker Compose（后期） | 本地服务编排 |

模型通过统一的 LLM Factory 创建，模型名称、Provider、API Base 和密钥由配置管理，不在各 Agent 中写死。

---

## 11. API 与前端规划

### 后端 API（目标接口）

| Method | Endpoint | 功能 |
|---|---|---|
| POST | `/api/trips` | 创建旅行规划任务 |
| GET | `/api/trips/{trip_id}` | 查询旅行计划 |
| GET | `/api/trips/{trip_id}/events` | SSE 获取执行事件 |
| PATCH | `/api/trips/{trip_id}` | 提交旅行需求或计划修改 |
| POST | `/api/trips/{trip_id}/resume` | 用户确认后恢复暂停的工作流 |

### 前端页面

1. **需求输入**：目的地、日期、预算、兴趣和出行节奏。
2. **Agent 执行过程**：展示 Agent 状态、工具调用和阶段性进度。
3. **旅行计划**：每日行程、地点地图、路线和活动详情。
4. **预算与审核**：预算明细、约束检查结果和修改建议。

前端以清晰展示和交互为目标，不追求复杂视觉效果。

---

## 12. 测试与 Evaluation

项目不仅要能运行，还需要验证 Agent 是否完成任务、是否遵守约束，以及 Harness 是否正确限制执行。

### 12.1 Unit Tests

| 模块 | 测试内容 |
|---|---|
| Tool Registry | 注册、查询、重复注册、未知工具 |
| Tool Executor | 成功、参数错误、权限拒绝、异常、超时 |
| Context Manager | 创建、读取、更新和约束保留 |
| Budget Manager | 步数、工具次数和时间超限 |
| Budget Service | 费用汇总和预算边界 |
| Itinerary Validator | 时间重叠、预算超限和缺失字段 |

### 12.2 Integration Tests

- Research Agent 能否调用工具并返回结构化结果。
- Planner Agent 能否消费 Research 结果。
- Reviewer 能否识别预设的行程问题。
- LangGraph 是否正确执行条件路由和重规划上限。
- 用户修改后是否保留原始约束。
- 外部工具失败时工作流是否按预期降级或终止。

外部 API 测试使用 Mock 或录制的固定响应，避免测试依赖实时服务和产生不可控费用。

### 12.3 Agent Evaluation

建立固定旅行需求数据集，覆盖普通规划、预算不足、时间紧张、多城市路线、用户修改和工具失败等场景。

| 指标 | 含义 |
|---|---|
| Task Completion Rate | 任务完成率 |
| Constraint Satisfaction Rate | 用户约束满足率 |
| Budget Violation Rate | 预算超限率 |
| Schedule Conflict Rate | 时间冲突率 |
| Tool Success Rate | 工具执行成功率 |
| Average Execution Steps | 平均 Agent 执行步数 |
| Average Latency | 平均任务耗时 |

预算、时间冲突等指标优先由确定性规则计算；语义质量可结合人工抽样或 LLM-as-a-Judge 评估，并记录评估标准。

---

## 13. 分阶段开发路线

目标是先完成可运行的 MVP，再逐步加入 Multi-Agent、Harness 和可靠性能力。每个阶段都要有可运行结果和测试，不提前实现所有目录。

| 阶段 | 主要实现内容 | 验收标准 |
|---|---|---|
| Phase 1：Single-Agent MVP | 项目初始化、LLM Factory、Pydantic 模型、基础工具、单 Agent 工具调用 | 输入旅行需求，调用工具并生成结构化行程 |
| Phase 2：Multi-Agent | Supervisor、Research、Planner、Reviewer、LangGraph State、条件路由、并行搜索 | 多个 Agent 完成协作，审核失败能触发有限重规划 |
| Phase 3：Harness Core | Tool Registry、Tool Executor、Execution Loop、Context Manager、Budget Manager、Middleware | Agent 通过统一执行机制调用工具，执行限制和异常处理生效 |
| Phase 4：Reliability | Checkpoint、用户确认/修改、状态恢复、重试策略 | 计划可修改，暂停的工作流能够恢复 |
| Phase 5：API & UI | FastAPI、持久化、SSE、地图和行程展示 | 浏览器可完成一次旅行规划和修改 |
| Phase 6：Evaluation & Delivery | pytest、评估数据集、指标报告、文档和 Demo | 测试可重复运行，项目具备可展示的评估结果 |

**时间预估：** 在每周约 15–20 小时投入的情况下，MVP 到较完整版本可按约 4–8 周规划，具体取决于外部 API 接入、前端范围和调试情况。

---

## 14. 明确不做的内容（控制项目范围）

第一版聚焦 Agent 应用和 Harness，不建设完整的分布式 Agent Runtime。

| 功能 | 计划 |
|---|---|
| Multi-Agent 协作 | 必须 |
| Tool Calling / Structured Output | 必须 |
| 轻量级 Harness | 必须 |
| Context / Budget / Retry / Timeout | 必须 |
| 行程确定性校验 | 必须 |
| Checkpoint / Human-in-the-loop | 建议 |
| MCP 工具接入 | 后续选做 |
| Redis / Kafka | 暂不实现 |
| Kubernetes / 分布式调度 | 不实现 |
| 自建代码 Sandbox | 不实现 |
| 机票酒店支付和自动预订 | 不实现 |
| 自建模型推理服务 | 不实现 |

---

## 15. 项目完成标准

达到以下标准后，项目才算具备较完整的展示价值：

- [ ] 用户能够提交结构化或自然语言旅行需求。
- [ ] 系统能调用真实或可替换的外部信息工具。
- [ ] Research、Planner、Reviewer 能通过 LangGraph 协作。
- [ ] Reviewer 能发现预设的时间和预算问题。
- [ ] 系统能在重规划次数限制内修正方案。
- [ ] Agent 工具调用统一经过 Tool Registry / Executor。
- [ ] Context Manager 能在多轮修改中保留原始约束。
- [ ] Budget Manager 能限制执行步数和工具调用次数。
- [ ] Retry / Timeout 能处理可恢复和不可恢复错误。
- [ ] 工作流状态可以持久化，并支持用户确认或修改。
- [ ] 有单元测试、集成测试和 Agent Evaluation 报告。
- [ ] 有可运行 Demo、架构文档和启动说明。

---

## 16. 学习与面试重点

项目完成后，应能够结合代码解释：

- LangGraph 的 State、Node、Edge、Conditional Routing 和 Checkpoint。
- Supervisor 如何分解任务、调度 Agent 和汇总结果。
- 为什么 Agent 间应该使用结构化数据契约。
- Tool Registry 与 Tool Executor 的职责边界。
- Execution Loop 与 LangGraph 工作流的区别。
- Context Manager 如何维护多轮任务状态和原始约束。
- Budget、Retry、Timeout 如何防止 Agent 无限执行。
- 为什么预算计算和时间冲突检测应使用确定性代码。
- 如何通过 Evaluation 衡量任务完成率、约束满足率和执行成本。

## License

License 待定。
