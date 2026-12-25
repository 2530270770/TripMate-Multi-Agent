# TripMate — Multi-Agent 智能旅行规划系统

> 基于 **LangGraph + LangChain + Pydantic v2 + FastAPI + Streamlit** 的可运行工程：多个专业 Agent 协作收集旅行信息、规划行程、审核方案，并通过轻量级 **Agent Harness** 治理工具调用、上下文、执行预算与异常；支持 Checkpoint/HITL、SQLite 持久化、评估与演示 UI。

**项目状态：M1–M8 核心工程能力已完成，当前进入 M9 真实数据验收与交付收尾。** 默认旅行数据 Provider 使用真实开放数据（`TOOL_PROVIDER=live`：OpenStreetMap / Open-Meteo / OSRM / Wikipedia，无需数据 API Key）；LLM 单独配置。测试可使用隔离的 Mock/fixture，但真实运行不应把合成数据当作旅行事实。配置见 [docs/LIVE.md](docs/LIVE.md)。

TripMate 不是只输出攻略文本的聊天机器人，也不是预订/支付平台：它输出经过 Pydantic 校验的结构化 `TravelPlan`，预算与时间冲突由确定性代码计算，数据来源与不确定性显式标注，重规划次数有上限，执行过程可检查。

---

## 1. 核心能力

| 能力 | 实现位置 | 说明 |
|---|---|---|
| 需求解析与完整性检查 | `app/agents/supervisor.py`、`app/services/requirements.py` | LLM/Mock 提取结构化字段；缺失关键信息时请求用户补充，不猜测 |
| Multi-Agent 编排 | `app/orchestration/` | LangGraph 类型化状态、条件路由、并行调研分支、有限重规划、`interrupt`/resume |
| Research 工具调用 | `app/tools/`、`app/services/providers.py`、`app/services/live_provider.py` | 景点、餐厅、地点详情、天气、路线、目的地信息；按 Provider ID/城市+名称+地址去重，并为多城市行程主动检索城际路线 |
| Planner 结构化规划 | `app/agents/planner.py`、`app/services/planning.py` | 输出 `PlanDraft`（引用 research 的 place_id），代码组装 `TravelPlan` 并计算费用与来源 |
| Reviewer 双层审核 | `app/agents/reviewer.py`、`app/services/validation.py` | 确定性规则校验 + 语义 LLM 审核，合并为结构化 `ReviewResult` |
| 有界重规划 | `app/orchestration/routing.py`、`app/orchestration/nodes.py` | 默认最多 2 次（可配置）；达到上限后返回最佳计划并保留未解决问题 |
| Agent Harness | `app/harness/` | `AgentExecutor`/`ExecutionLoop`、工具注册/执行、上下文管理、预算、Middleware、执行记录 |
| Reliability / HITL | `app/storage/checkpoint.py`、`app/orchestration/runner.py` | 内存/SQLite Checkpointer；缺失信息澄清中断、计划确认、用户修改校验与约束保留 |
| API + 持久化 | `app/api/`、`app/storage/repository.py`、`app/main.py` | FastAPI；SQLite 保存 trip、计划版本、事件；SSE 事件回放/跟随 |
| 演示 UI | `frontend/app.py` | Streamlit：提交需求、行程/费用/审核/来源/轨迹、澄清/确认、修改重规划 |
| 评估 | `eval/` | 10 个 Mock 用例的数据集、确定性指标、JSON/Markdown 报告 |
| 容器化 | `Dockerfile`、`docker-compose.yml` | API + UI 一键启动，SQLite 数据卷持久化 |

## 2. 架构

```mermaid
flowchart TB
    U[CLI / FastAPI / Streamlit] --> G[LangGraph Orchestration]
    G --> SUP[Supervisor]
    G --> RES[Research Agent]
    G --> PLAN[Planner Agent]
    G --> REV[Reviewer Agent]
    RES --> H[Agent Harness]
    PLAN --> H
    REV --> H
    SUP --> H
    H --> T[ToolRegistry / ToolExecutor]
    T --> SVC[TravelDataProvider adapter / deterministic services]
    G --> CP[LangGraph Checkpointer<br/>memory or SQLite]
    API[FastAPI] --> SVC2[TripService]
    SVC2 --> REPO[SQLite Repository<br/>trips / versions / events]
    SVC2 --> G
    SVC2 --> BUS[EventBus → SSE]
```

关键边界：
- **LangGraph** 负责跨 Agent 工作流：状态、节点、边、条件路由、并行分支、Checkpoint、interrupt/resume；没有自研图调度或 Checkpoint 引擎。
- **Agent Harness** 负责单个 Agent 的执行治理：工具注册/权限/参数校验/超时/重试、执行循环、上下文、预算、Middleware 与记录。
- **Agents** 只做各自职责内的输入输出，不直接访问数据库或 Provider SDK。
- **Services** 实现确定性业务逻辑（预算、校验、组装、需求合并）与 Provider 适配器；**LLM 不负责算术与约束判定**。
- **Storage** 分离应用计划存储（SQLite Repository）与工作流 Checkpoint 存储（LangGraph Checkpointer）。

详细说明：[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)、[docs/HARNESS.md](docs/HARNESS.md)、[docs/RELIABILITY.md](docs/RELIABILITY.md)。

### 工作流

```text
START → parse_requirements → (clarify/interrupt | finalize_with_warnings | research_start)
research_start → {research_attractions, research_restaurants, research_context} 并行
              → merge_research → plan → deterministic_validate → semantic_review
semantic_review → finalize | (需要确认时) confirm_plan/interrupt | revision_feedback → plan (有界) | finalize_with_warnings
clarify / confirm_plan 通过 LangGraph interrupt 暂停，Command(resume=...) 以稳定 thread_id 恢复
```

## 3. 快速开始

要求：Python 3.11+（仓库 `.python-version` 为 3.12）与 [uv](https://docs.astral.sh/uv/)。真实旅行数据使用公开服务，无需数据 API Key；如需模型驱动规划，需配置支持 tool calling 的 LLM。

```bash
uv sync
uv run pytest                       # 完整离线测试套件
uv run python -m app.cli demo       # 内置的大阪+京都 5 天示例
```

自然语言请求（默认真实联网检索；日本行程请使用 JPY 预算）：

```bash
uv run python -m app.cli plan "2026-12-28 到 2026-12-30 去大阪和京都旅行，2人，人均预算80000日元，喜欢动漫、美食、自然和历史，行程轻松一点，要求：不要安排太满"
```

交互式澄清 / 确认：

```bash
uv run python -m app.cli plan --interactive "计划去大阪旅行5天，2人，人均预算80000日元，喜欢美食"
uv run python -m app.cli demo --confirm --interactive
```

### Web 演示（API + Streamlit）

```bash
# 终端 A
uv run uvicorn app.main:app --reload
# 终端 B
uv run streamlit run frontend/app.py
```

- API：<http://127.0.0.1:8000>；OpenAPI 文档：<http://127.0.0.1:8000/docs>；健康检查：`/health`。
- UI：<http://localhost:8501>（可通过 `TRIPMATE_API_URL` 或侧边栏修改 API 地址）。
- 页面支持：填写需求、澄清补充、确认/拒绝并反馈、每日行程、费用明细与剩余预算、审核问题/警告、来源表、Agent/工具执行轨迹、SSE 事件回放、版本查看、修改需求并重新规划。

### Docker Compose

```bash
docker compose up --build
```

- API：<http://localhost:8000>，UI：<http://localhost:8501>；默认 Live 旅行数据 Provider + SQLite Checkpoint，数据保存在命名卷 `tripmate_data`。Compose 会把项目根目录 `.env` 中的 `LLM_*`、`TOOL_PROVIDER`、真实模式超时/重试等变量传入容器，因此默认会联网请求真实旅行数据服务。
- 已在本机验证：`docker build -t tripmate:test .`、容器内 `/health` 与 `POST /api/trips`、`docker compose config -q`。

更多演示步骤与预期结果见 [docs/DEMO.md](docs/DEMO.md)；完整环境与命令见 [docs/SETUP.md](docs/SETUP.md)。真实数据源验收命令见 [docs/LIVE.md](docs/LIVE.md)。

### 真实数据模式（默认启用）

在 `.env` 中设置真实 LLM（`LLM_PROVIDER=openai`、`LLM_MODEL`、`LLM_API_BASE`、`LLM_API_KEY`）并设置：

```dotenv
TOOL_PROVIDER=live
TOOL_TIMEOUT_SECONDS=45
TOOL_MAX_RETRIES=2
TOOL_RETRY_BACKOFF_SECONDS=1.0
MAX_TASK_DURATION_SECONDS=360
```

旅行数据默认走真实网络服务；请勿在真实出行规划中切换到 Mock Provider。真实模式需要网络，数据源、TTL 缓存策略与限制见 [docs/LIVE.md](docs/LIVE.md)。

## 4. 数据来源、Mock、真实模式与不确定性

- 每个 `Place` / `WeatherInfo` / `DestinationInfo` / `RouteEstimate` 都带 `source_name`、`retrieved_at`、`data_origin`（`provider` / `mock` / `model_estimate` / `unknown`）；未知字段保持 `None`。
- **Mock**（仅测试与离线评估使用）：景点/餐厅/天气/路线/目的地资料均为合成演示数据（`data_origin=mock`），**不是**实时或已核验信息。
- **Live**（默认 `TOOL_PROVIDER=live`）：真实公开数据源——OpenStreetMap Nominatim/Overpass（地点）、Open-Meteo（天气）、OSRM 兼容服务（步行/驾车路线）、Wikipedia（目的地简介）。每个结果保留真实 `source_name`、`source_url`、`retrieved_at`，`data_origin=provider`。开放数据是众包数据，仍需以官方渠道为准；来源署名见 [docs/LIVE.md](docs/LIVE.md)。
- **模型估算**：Mock 模式使用固定每段每人 CNY 交通票价（`model_estimate`）；真实模式不再使用该固定票价表，本地交通费用不估算，仅保留交通方式/时长。两种模式都不做静默汇率换算；费用币种不一致会被确定性校验拒绝。
- 计划警告、来源表与 UI 明确提示 Mock/估算/开放数据；真实模式没有价格的地点按未知处理并给出警告，不编造价格、评分、开放时间或来源 URL。
- 没有真实支付、预订、酒店/机票库存。

### 真实模式的已知数据限制

- OSM 通常不提供价格、评分与统一游玩时长；预算功能只在数据确实提供价格时有意义。OSM 的 `charge`/`fee` 仅在带明确币种或免费标记时使用。
- 真实模式不做汇率换算：日本行程请用 `JPY`；使用 `CNY` 预算时，已知以 JPY 计价的景点会触发币种不一致错误。
- 天气仅覆盖 Open-Meteo 可用窗口（未来约 16 天、最近约 7 天预报；更早走历史归档）；更远未来不编造天气。
- `transit` 真实路由暂不可用；仅支持 `walking`、`driving` 距离/时长，且不含票价。
- 公开服务可能限流、超时或部分失败；系统会重试、使用备用 Overpass 实例并降级为警告，但真实模式天然不如 Mock 确定。
- 没有真实支付、预订、酒店/机票库存；不编造开放时间、价格、评分或来源 URL。

## 5. 确定性校验与重规划

确定性服务（`app/services/`）在 LLM 之外独立计算并可单测：
- 费用：每项活动费用 = 单价 × 出行人数；分类/每日/总额重算；预算口径 `per_person` 时预算上限 = 单人预算 × 人数；剩余预算；币种一致性。
- 时间与路线：结束时间必须晚于开始时间、同一日不重叠、为旅行间隔预留时间、日期在行程范围内、旅行时长异常提示。
- 节奏与数据质量：每日主要活动/总活动数与 `travel_pace` 比较、开放时间证据（缺失时只给未知/警告）、重复景点、未知价格、必填字段、空日程/零活动计划等。
- 目的地一致性：Planner 草稿必须覆盖所有请求城市，地点只能安排在其实际所属城市；最终审核再次检查目的地覆盖、地点城市、同日重复地点和 `source_refs`。多城市计划会检查城际路线证据，缺少路线/时间/同币种费用时明确提示未核实、未计入预算。
- 审核汇总：确定性 `ReviewResult` + 语义 `ReviewResult`；`passed` 由 error 级问题自动推导，失败不会被伪装通过。

重规划默认最多 2 次（`MAX_REPLANNING_ATTEMPTS`）：未通过 → 收集问题/反馈 → `revision_feedback` → Planner 重新生成 → 重新校验与审核；仍失败且达到上限 → `finalize_with_warnings`：返回最佳计划、`review_status=unresolved_issues`、完整问题列表与警告。

## 6. 测试

```bash
uv run pytest
```

历史一次本地回归记录：**142 passed in ~9.6s**（全部离线；Mock LLM/Provider，另含 live Provider 的 HTTP Mock 测试）。该记录早于当前分支最近的 Live Provider 响应校验修改，不代表本次修改已通过回归；当前环境尚未完成重新运行。覆盖：
- 单元：Pydantic 校验、预算/校验规则、解析器、Provider 归一化与 Mock 来源、规划组装、工具注册/权限/参数/超时/重试/预算、ContextManager 约束保留、ExecutionLoop 限制（步数/工具调用/时长/Token/结构化修复）、候选校验器、路由、用户编辑约束保留、前端解析函数。
- 集成：单 Agent 端到端、并行研究部分失败、LangGraph 成功/澄清/评审失败重规划/重规划上限/事件序列、确认/拒绝/连续拒绝、SQLite Checkpoint 跨重启恢复、API 全端点与错误格式、SSE 回放与 `after_id`、持久化与重启检索、eval runner。
- E2E：完整请求 → 校验 → 持久化 → 检索；评审反馈触发重规划；重规划上限带未解决问题收尾。
- UI：Streamlit AppTest 渲染、表单提交与计划展示（Mock API）；纯函数测试。

详细分阶段验证记录：[docs/PROGRESS.md](docs/PROGRESS.md)。

## 7. 评估

```bash
uv run python -m eval.runner
```

10 个 Mock 用例覆盖单城市、多城市、紧预算重规划、缺失字段澄清/恢复、高密度行程、冲突约束重试上限、Provider 超时降级、评审缺陷重规划、持续缺陷重试上限、用户修改。指标全部由代码计算，结果写入 [eval/reports/results.json](eval/reports/results.json) 与 [eval/reports/summary.md](eval/reports/summary.md)。

最近一次 Mock 模式结果（延迟为机器相关观测值）：

| 指标 | 值 |
|---|---|
| Task Completion Rate | 1.0000 |
| Constraint Satisfaction Rate | 0.8000 |
| Budget Violation Rate | 0.1000 |
| Schedule Conflict Rate | 0.1000 |
| Tool Success Rate | 0.9792 |
| Replanning Success Rate | 0.5000 |
| Average Execution Steps | 9.4 |
| Average Latency | 45.0 ms |

**注意**：评估运行在确定性 Mock 模式，用于验证工程行为与故障处理，不代表真实世界事实准确率或真实 LLM 质量；完整解释与限制见 [docs/EVALUATION.md](docs/EVALUATION.md)。

## 8. 配置

复制 `.env.example` 为 `.env` 后修改。默认旅行数据源为 Live，需要网络；主要环境变量：

| 变量 | 默认 | 说明 |
|---|---|---|
| `LLM_PROVIDER` | `mock` | `mock` 或 `openai`（OpenAI 兼容 API） |
| `LLM_MODEL` / `LLM_API_BASE` / `LLM_API_KEY` | 空 | `openai` 模式需要 model 与 key；密钥只通过环境变量提供 |
| `TOOL_PROVIDER` | `live` | `live`（真实开放数据源）；Mock 仅用于隔离测试/离线评估 |
| `LIVE_USER_AGENT` / `LIVE_HTTP_TIMEOUT_SECONDS` | 见 LIVE.md / `25` | 真实模式请求公开服务的 User-Agent 与 HTTP 超时 |
| `MAX_AGENT_STEPS` | `6` | 单个 Agent 执行最大步数 |
| `MAX_TOOL_CALLS` | `12` | 单次 Agent 任务最大工具调用数 |
| `MAX_TASK_DURATION_SECONDS` | `360` | 单次 Agent 任务最大时长（模型调用超时按任务时长计） |
| `MAX_REPLANNING_ATTEMPTS` | `2` | 工作流重规划上限 |
| `TOOL_TIMEOUT_SECONDS` / `TOOL_MAX_RETRIES` | `45` / `2` | 工具超时与可重试暂时性错误的最大重试次数 |
| `MAX_CONTEXT_CHARS` | `60000` | ContextManager 字符预算（原始约束永不裁剪） |
| `DATABASE_PATH` | `data/tripmate.db` | SQLite 计划/版本/事件存储 |
| `CHECKPOINT_BACKEND` | `memory` | `memory` 或 `sqlite`（工作流中断跨重启恢复） |
| `CHECKPOINT_PATH` | `data/checkpoints.sqlite` | SQLite Checkpoint 文件 |
| `REQUIRE_CONFIRMATION` | `false` | 审核通过后是否必须人工确认 |
| `LANGSMITH_TRACING` / `LANGSMITH_API_KEY` / `LANGSMITH_PROJECT` | `false` / 空 / `tripmate` | 可选 LangSmith 追踪（默认关闭） |

## 9. 项目结构

```text
app/
  main.py              # FastAPI 入口与 lifespan（仓储、Checkpointer、图、服务）
  api/                 # 路由、请求/响应 schema、统一错误处理
  core/                # 配置、异常、日志与脱敏
  models/              # Pydantic v2 契约（TravelRequest/Place/TravelPlan/ReviewResult/执行记录...）
  llm/                 # LLM Factory、Mock LLM、解析器、提示词、任务通道协议
  agents/              # Supervisor / Research / Planner / Reviewer / 单 Agent MVP 流程
  orchestration/       # LangGraph state、nodes、routing、graph、runner、dependencies
  harness/             # AgentExecutor、ExecutionLoop、ToolRegistry、ToolExecutor、ContextManager、BudgetManager、Middleware
  tools/               # 研究工具注册（经 ToolExecutor 执行）
  services/            # 确定性预算/校验/规划/需求、Mock/Live Provider 适配器、TripService
  storage/             # SQLite 仓储、LangGraph Checkpointer 工厂
  observability/       # EventBus 与事件 sink
frontend/              # Streamlit UI 与 HTTP 客户端
eval/                  # 数据集、指标、运行器、报告
tests/                 # unit / integration / e2e
docs/                  # 架构、API、Harness、可靠性、评估、演示与进度
```

## 10. 文档索引

- [架构说明](docs/ARCHITECTURE.md)
- [环境与运行（CLI / API / UI / Docker）](docs/SETUP.md)
- [API 接口与错误格式](docs/API.md)
- [Agent Harness 说明](docs/HARNESS.md)
- [可靠性与 Human-in-the-loop](docs/RELIABILITY.md)
- [评估说明与结果](docs/EVALUATION.md)
- [演示指南](docs/DEMO.md)
- [真实模式（Live LLM + 真实开放数据）](docs/LIVE.md)
- [里程碑进度与验证记录](docs/PROGRESS.md)
- [开发规格](docs/DEVELOPMENT_SPEC.md)

## 11. 已知限制

- 真实数据源为公开众包/开放服务（OSM、Open-Meteo、OSRM、Wikipedia），存在覆盖不全、价格/评分/时长缺失、限流与延迟；不提供 SLA。详见 [docs/LIVE.md](docs/LIVE.md)。
- 真实模式不做汇率换算、本地交通费用估算和 `transit` 路线；预算/费用只能基于数据中已知的价格。
- 默认 LLM Provider 仍为 Mock（仅用于本地流程演示，不提供真实语言理解质量）；真实 LLM（OpenAI 兼容）质量未经自动评估，需自行配置端点与密钥；真实模式需要支持 tool calling 的模型。
- `POST /api/trips`、`PATCH`、`resume` 为同步执行到完成/暂停，无后台任务队列；SSE 对已有 trip 主要用于事件回放，`follow=true` 可跟踪并发运行。
- EventBus 与 SQLite 仓储面向单进程演示；多实例部署、跨进程事件与并发写扩展不在当前范围。
- 仅存储已完成的最终计划版本；待确认或被拒绝的中间计划不写入版本历史（保留在接口响应/工作流线程中）。
- Token 预算仅在 Provider 返回可靠 usage 时生效（Mock 不提供 usage，不伪造）。
- UI 修改表单暴露预算、人数、节奏与反馈；其它字段修改可通过 API `updates`/`request` 提交。不包含地图可视化。
- 评估在 Mock 模式下运行；确定性指标不等于真实业务准确性。语义质量未实现 LLM-as-a-Judge 自动评分。
- 不实现真实预订/支付、酒店/机票库存、跨币种汇率换算；单次行程上限 30 天。

## License

License 待定。
