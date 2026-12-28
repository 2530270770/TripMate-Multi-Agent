# CrewAI 多智能体实现（实验分支）

本分支在不改动原 LangGraph 主流程的前提下，增加一套独立的 CrewAI 编排实现，便于对比两种框架。

## 架构

```text
TravelRequest
    |
Supervisor Agent       提取并守护原始旅行约束
    |
Research Agent         调用 TripMate TravelDataProvider 工具
    |                  attractions / restaurants / weather / destination / route
    v
Planner Agent          输出 Pydantic PlanDraft
    |
Reviewer Agent         输出 SemanticReviewOutput
    |
TripMate deterministic services
    |                  assemble_plan / validate_plan / combine_reviews
    +---- review failed --> Planner + Reviewer revision Crew (bounded)
    |
TravelPlan
```

CrewAI 负责 Agent、Task、Crew 和顺序协作；TripMate 原有 Provider、Pydantic 契约、费用/时间确定性校验和计划组装仍由项目自身负责。原来的 LangGraph 工作流、API、Streamlit、Checkpoint/HITL 没有被替换。

## 配置

CrewAI 路径目前要求 OpenAI-compatible LLM：

```dotenv
LLM_PROVIDER=openai
LLM_MODEL=<your-model>
LLM_API_BASE=<optional-openai-compatible-base-url>
LLM_API_KEY=<your-api-key>
TOOL_PROVIDER=mock
MAX_REPLANNING_ATTEMPTS=2
```

默认 LangGraph Mock LLM 不是 CrewAI 的 LLM backend，因此默认离线模式仍走原 LangGraph 入口。

## 运行

准备一个符合 `TravelRequest` schema 的 JSON 文件，例如：

```json
{
  "origin": "上海",
  "destinations": ["大阪"],
  "start_date": "2026-05-01",
  "end_date": "2026-05-03",
  "travelers": 2,
  "total_budget": "8000",
  "currency": "CNY",
  "budget_basis": "per_person",
  "interests": ["美食", "历史"],
  "travel_pace": "moderate",
  "transport_preferences": ["transit"],
  "accommodation_preferences": [],
  "requirements": []
}
```

执行：

```bash
uv sync
uv run python -m app.crewai_cli request.json
uv run pytest
```

## 设计边界与限制

- CrewAI 通过 `Process.sequential` 编排 Supervisor → 三个 `async_execution=True` Research Task（景点、餐厅、环境信息）→ Planner → Reviewer；三个研究任务并发执行，之后由原有 `merge_research_branches` 确定性合并。审核失败时按 `MAX_REPLANNING_ATTEMPTS` 有界重规划。
- Research 工具是对既有异步 `TravelDataProvider` 的适配，返回的结构化数据会保留来源字段。
- 工具适配层通过同步 CrewAI Tool 调用异步 Provider，因此本 CLI 必须在普通同步执行上下文中运行；不要直接在已有 asyncio event loop 中调用 `CrewAITripRunner.run`。
- 当前 CrewAI 实验入口是独立 CLI，不接管现有 FastAPI/Streamlit 服务，也不提供 LangGraph 的 checkpoint/resume/HITL 能力。
- CrewAI LLM 与 LangGraph 的 `MockTravelChatModel` 目前没有统一适配；若要完全离线运行，需要另行实现 CrewAI BaseLLM adapter 或 mock Crew。
- 测试应覆盖结构化输出解析、Provider 工具适配、确定性审核与重规划边界；真实模型的输出质量仍需在配置 API 后做集成验证。
