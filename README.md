# TripMate — Multi-Agent 智能旅行规划系统

<p align="center">
  <strong>从自然语言需求到可审核、可恢复的结构化旅行计划</strong>
</p>

TripMate 是一个基于 **LangGraph、LangChain 和 FastAPI** 构建的多智能体旅行规划系统。用户提交目的地、日期、预算和兴趣偏好后，多个专业 Agent 协作完成需求解析、并行信息调研、行程生成与质量审核。系统同时提供工具调用治理、人工确认与恢复、事件流、持久化和长期用户偏好记忆等工程能力。

项目关注的不只是让 LLM 生成旅行攻略，而是如何把 Agent 应用构建成一个**职责清晰、过程可控、结果可校验、异常可恢复**的后端系统。

> **项目状态**：核心工作流、API/UI、Agent Harness、MCP、高德地图工具、Milvus 长期偏好记忆及真实数据链路均已实现。项目完成过真实 LLM + Live 旅行数据 + 高德 MCP + 本地 BGE Embedding + Milvus 的端到端验证。具体配置与验证记录见文档索引。

---

## 核心能力

| 模块 | 实现能力 |
| --- | --- |
| 多智能体协作 | Supervisor、Research、Planner、Reviewer 分工协作 |
| 工作流编排 | LangGraph StateGraph、并行调研、条件路由、有界重规划 |
| 工具治理 | 自定义 Agent Harness，统一工具注册、权限、参数校验、超时、重试和预算 |
| MCP 集成 | 通过 MCP 接入高德地图工具，支持 stdio 与 Streamable HTTP |
| 结果审核 | 确定性规则校验 + LLM 语义审核 |
| 人机协作 | 缺失信息澄清、计划确认、用户反馈与中断恢复 |
| 长期记忆 | Embedding + Milvus，按 user_id 召回和更新用户偏好 |
| 后端服务 | FastAPI、SQLite、SSE 事件回放与跟随 |
| 可视化与评估 | Streamlit 演示界面、离线测试与 Mock 评估 |

## 系统架构

~~~mermaid
flowchart TB
    U[用户 / CLI / Streamlit] --> API[FastAPI]
    API --> TS[TripService]
    TS --> G[LangGraph Workflow]

    G --> SUP[Supervisor]
    G --> RES[Research Agent]
    G --> PLAN[Planner Agent]
    G --> REV[Reviewer Agent]

    SUP --> H[Agent Harness]
    RES --> H
    PLAN --> H
    REV --> H

    H --> TR[Tool Registry / Executor]
    TR --> TP[Travel Data Provider]
    TR --> MCP[Amap MCP Server]

    G --> MEM[User Memory Service]
    MEM --> EMB[Embedding Model]
    MEM --> MIL[(Milvus)]

    G --> CP[LangGraph Checkpointer]
    TS --> DB[(SQLite Repository)]
    TS --> SSE[SSE / EventBus]
~~~

### 核心组件职责

- **LangGraph：负责工作流编排。** 管理共享状态、节点与条件边，组织并行 Research 分支，并通过 Checkpointer 和 interrupt/resume 支持中断与恢复。
- **Agents：负责专业任务。** Supervisor 解析需求，Research 收集旅行信息，Planner 生成结构化计划，Reviewer 对计划进行审核。
- **Agent Harness：负责单个 Agent 的执行治理。** 通过 ToolRegistry、ToolExecutor、ExecutionLoop、ContextManager 和 BudgetManager 管理工具权限、参数、超时、重试、上下文及执行预算。
- **Services：负责确定性业务逻辑。** 计算费用、检查时间冲突、校验预算和组装最终计划，不把算术与硬约束判断交给 LLM。
- **Storage：负责不同类型的数据持久化。** SQLite Repository 保存 Trip、计划版本和事件；LangGraph Checkpointer 保存可恢复的工作流状态；Milvus 保存长期用户偏好向量。

## 核心工作流程

~~~mermaid
flowchart TD
    A[用户提交旅行需求] --> B[Supervisor 解析需求]
    B --> C{关键信息完整?}
    C -->|否| D[interrupt 等待用户补充]
    D --> B
    C -->|是| E[Research 并行调研]
    E --> E1[景点调研]
    E --> E2[餐饮调研]
    E --> E3[天气 / 目的地 / 路线调研]
    E1 --> F[合并调研结果]
    E2 --> F
    E3 --> F
    F --> G[Planner 生成结构化计划]
    G --> H[确定性规则校验]
    H --> I[Reviewer 语义审核]
    I --> J{审核结果}
    J -->|通过| K{是否需要人工确认?}
    K -->|是| L[interrupt 等待确认]
    L -->|批准| M[保存并返回计划]
    L -->|拒绝 / 修改| N[反馈后重新规划]
    K -->|否| M
    J -->|未通过且未超限| N
    N --> G
    J -->|达到重规划上限| O[返回最佳方案及未解决问题]
~~~

1. **需求解析**：Supervisor 将自然语言转换为结构化请求，并由确定性逻辑检查必填信息；缺少关键信息时暂停工作流，等待用户补充。
2. **并行调研**：Research 拆分为景点、餐饮和目的地上下文三个分支，并行调用工具获取信息，合并后形成统一调研结果。
3. **计划生成**：Planner 根据需求和调研证据生成结构化 PlanDraft，业务服务进一步组装 TravelPlan，计算费用并关联数据来源。
4. **双层审核**：先执行预算、日期、时间冲突、目的地覆盖等确定性校验，再由 Reviewer 进行语义审核。
5. **有限重规划**：审核不通过时，将问题反馈给 Planner；达到重规划上限后返回当前最佳方案，并明确保留未解决问题。
6. **人工确认**：根据配置，审核通过后可进入人工确认环节；用户批准、拒绝或补充反馈后，工作流通过 Checkpoint 恢复执行。

## 技术亮点

### 1. LangGraph 多 Agent 编排与状态管理

使用 StateGraph 定义工作流，TravelState 保存需求、调研结果、计划、审核结果、执行轨迹和用户记忆等信息。

- 三个 Research 分支通过图中的并行节点执行，完成后统一合并。
- 通过条件边控制澄清、审核、重规划和最终收尾。
- 使用 interrupt() 暂停等待用户输入，通过 Command(resume=...) 恢复。
- 使用稳定的 thread_id 关联工作流状态；配置 SQLite Checkpointer 后，支持进程重启后的中断恢复。

### 2. Agent Harness：统一管理 Agent 执行过程

不让每个 Agent 各自实现一套工具调用逻辑，而是抽象出统一执行层：

| 组件 | 职责 |
| --- | --- |
| ToolRegistry | 工具注册、Schema 管理、Agent 级调用白名单 |
| ToolExecutor | 参数校验、权限检查、超时、重试与结果归一化 |
| ExecutionLoop | 管理模型调用、工具调用循环和结构化输出 |
| ContextManager | 管理上下文分区与长度预算，优先保留原始约束 |
| BudgetManager | 限制执行步数、工具调用数、任务时长及可用 Token 预算 |
| Middleware | 记录执行轨迹并对敏感信息进行脱敏 |

MCP 发现的工具也会注册到同一套工具治理体系中，复用权限、参数校验、超时、重试和执行记录能力。

### 3. MCP 高德地图工具集成

通过 MCP Python SDK 连接高德地图 MCP Server，支持内置 stdio Server 和远程 Streamable HTTP 端点。

- 启动时发现 MCP Server 暴露的工具，并将工具 Schema 转换为可校验的参数模型。
- 将发现的工具注册到 Agent Harness，由 Research Agent 在授权范围内调用。
- 将天气、地点等结果归一化为系统内部的数据模型。
- MCP 工具调用保留执行记录，并对密钥等敏感信息进行日志脱敏。

### 4. 确定性校验与语义审核相结合

Reviewer 采用两层审核机制：

- **确定性校验**：由代码检查预算上限、时间重叠、日期范围、目的地覆盖、地点归属和必填字段等硬约束。
- **语义审核**：由 LLM 检查行程安排是否合理，以及是否满足用户的兴趣和特殊要求。

两类结果合并为结构化 ReviewResult，由代码根据错误级问题决定审核状态。语义审核异常或未完成时，不会被默认当作审核通过。

### 5. Milvus 长期用户偏好记忆

通过 UserMemoryService 实现跨行程的用户偏好记忆：

1. 从用户明确提供的请求和反馈中确定性提取偏好。
2. 使用 Embedding 模型将偏好文本向量化。
3. 将向量与用户、偏好类别等元数据写入 Milvus。
4. 新行程开始时按 user_id 过滤并进行向量相似度检索。
5. 将召回偏好作为低优先级上下文注入 Planner，不覆盖当前请求中的明确约束。
6. 行程完成后通过稳定 ID upsert 更新偏好。

Embedding 支持 OpenAI 兼容接口和本地 FastEmbed 模型。记忆服务不可用时会显式产生 warning，不阻塞主要规划流程。

### 6. API、持久化与 SSE

- FastAPI 提供行程创建、恢复、修改、查询、记忆查询和系统诊断等接口。
- SQLite Repository 保存行程状态、计划版本和事件记录。
- SSE 支持事件实时跟随和历史回放，并通过 Last-Event-ID / after_id 恢复消费位置。
- Streamlit 通过 HTTP 调用 API，不直接访问数据库，展示计划、审核结果、数据来源和执行轨迹。

## 技术栈

| 类别 | 技术 |
| --- | --- |
| 语言与数据校验 | Python 3.11+、Pydantic v2 |
| Agent 与工作流 | LangChain、LangGraph |
| Agent 工具治理 | Agent Harness、LangChain Tools |
| 工具协议 | MCP Python SDK |
| 地图与旅行数据 | 高德 MCP、OpenStreetMap、Open-Meteo、OSRM、Wikipedia |
| 向量记忆 | Milvus、FastEmbed / OpenAI 兼容 Embeddings |
| 后端服务 | FastAPI、Uvicorn |
| 持久化与事件 | SQLite、aiosqlite、SSE |
| 演示界面 | Streamlit |
| 测试 | pytest、pytest-asyncio |
| 工程化 | uv、Docker Compose、GitHub Actions |

## 快速开始

### 环境要求

- Python 3.11+（仓库默认使用 Python 3.12）
- [uv](https://docs.astral.sh/uv/)
- 如需容器化运行：Docker 与 Docker Compose

### 安装与运行

~~~bash
git clone https://github.com/2530270770/TripMate-Multi-Agent.git
cd TripMate-Multi-Agent

uv sync

# 运行离线测试
uv run pytest

# CLI 示例
uv run python -m app.cli demo
~~~

### 配置真实 LLM

默认 LLM Provider 为 Mock，便于离线运行和测试。若要使用真实模型，在项目根目录创建 .env，配置支持 Tool Calling 的 OpenAI 兼容模型：

~~~dotenv
LLM_PROVIDER=openai
LLM_MODEL=你的模型名称
LLM_API_BASE=你的接口地址
LLM_API_KEY=你的密钥

# 默认使用真实开放旅行数据
TOOL_PROVIDER=live
~~~

真实旅行数据默认通过公开数据服务获取，不需要单独的数据 API Key。数据覆盖、时效和限制见 [真实数据模式说明](docs/LIVE.md)。

### 启动 Web 服务

~~~bash
# 终端一：启动 API
uv run uvicorn app.main:app --reload

# 终端二：启动 Streamlit
uv run streamlit run frontend/app.py
~~~

- Streamlit：<http://localhost:8501>
- FastAPI：<http://127.0.0.1:8000>
- OpenAPI：<http://127.0.0.1:8000/docs>

### Docker Compose

~~~bash
docker compose up --build
~~~

如需启用 Milvus 长期记忆，可叠加 Milvus Compose 配置，并按 [记忆模块文档](docs/MEMORY.md) 配置 Embedding：

~~~bash
docker compose -f docker-compose.yml -f docker-compose.milvus.yml up -d --build
~~~

## 测试与评估

运行离线测试：

~~~bash
uv run python -m compileall -q app eval tests
uv run pytest
~~~

测试覆盖模型与业务规则、工具权限和执行限制、并行调研、LangGraph 工作流、澄清与恢复、审核和重规划、MCP 协议交互、Milvus 存储适配、API、SSE、SQLite 持久化及 Streamlit 页面。

项目另提供 Mock 评估数据集与运行器：

~~~bash
uv run python -m eval.runner
~~~

评估指标由代码计算，包括任务完成率、约束满足率、预算违规率、日程冲突率、工具成功率和重规划成功率。**Mock 评估用于验证流程与工程行为，不代表真实旅行信息准确率或真实 LLM 的语义质量。**

## 项目结构

~~~text
app/
  agents/          # Supervisor / Research / Planner / Reviewer
  orchestration/   # LangGraph State、Nodes、Routing、Graph、Runner
  harness/         # AgentExecutor、ToolExecutor、ContextManager、BudgetManager
  tools/           # 旅行调研工具
  mcp/             # MCP 客户端、运行时及高德工具适配
  memory/          # 用户偏好提取、Embedding、Milvus 存储
  services/        # 规划、预算、校验、Provider、TripService
  models/          # Pydantic 数据契约
  api/             # FastAPI 路由与 Schema
  storage/         # SQLite Repository、Checkpointer 工厂
  observability/   # EventBus 与事件记录
  llm/             # LLM Factory、模型调用与结构化输出
frontend/          # Streamlit UI
eval/              # 评估数据集、指标与运行器
tests/             # 单元、集成与端到端测试
docs/              # 架构、配置、演示与模块文档
~~~

## 已知限制

- 旅行数据依赖开放数据服务，可能存在覆盖不全、限流、延迟，以及价格、评分、开放时间等字段缺失。
- 真实模式不提供酒店/机票库存、预订和支付；不做跨币种汇率换算。
- 真实 LLM、MCP 与 Embedding 的语义质量不在离线 Mock 测试中自动评估。
- 当前 EventBus 面向单进程运行，多实例部署下的跨进程事件广播不在项目范围内。
- 长期记忆按 user_id 隔离，但当前项目没有完整用户认证体系；生产部署需要将用户标识绑定到认证身份。

## 文档索引

| 文档 | 内容 |
| --- | --- |
| [架构设计](docs/ARCHITECTURE.md) | 分层设计、工作流、状态与组件边界 |
| [环境与运行](docs/SETUP.md) | CLI、API、UI 与 Docker 配置 |
| [API 文档](docs/API.md) | 接口定义与错误格式 |
| [Agent Harness](docs/HARNESS.md) | 工具执行治理、上下文与预算管理 |
| [可靠性与 HITL](docs/RELIABILITY.md) | Checkpoint、interrupt/resume、确认与恢复 |
| [MCP 集成](docs/MCP.md) | 高德 MCP Server 与工具接入 |
| [长期记忆](docs/MEMORY.md) | Embedding、Milvus Schema、召回与写入 |
| [真实数据模式](docs/LIVE.md) | 数据来源、缓存与限制 |
| [演示指南](docs/DEMO.md) | 项目演示步骤 |
| [评估说明](docs/EVALUATION.md) | 数据集、指标与结果解释 |
| [开发进度](docs/PROGRESS.md) | 里程碑与验证记录 |

---

## License

License 待定。
