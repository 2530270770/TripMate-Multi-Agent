# CrewAI 多智能体实现（实验分支）

本分支在保留原 LangGraph 主流程的前提下，增加一套独立的 CrewAI 实现，用于对比图编排与角色/任务驱动编排。两套实现共享旅行数据 Provider、Pydantic 数据契约和确定性业务服务，不共享运行时状态。

## 架构

```text
TravelRequest
    |
Supervisor Agent
    |  提取原始旅行约束（日期、目的地、人数、预算、偏好）
    |
    +-------------------+-------------------+
    |                   |                   |
Attraction Research  Restaurant Research  Context Research
    | async task         | async task         | async task
    +-------------------+-------------------+
                        |
            merge_research_branches
                        |
                 Planner Agent
                        |
                 Reviewer Agent
                        |
          deterministic validation + merge
                        |
          review failed? -- yes --> bounded revision Crew
                        |
                    TravelPlan
```

### Agent / Task 职责

| Agent | CrewAI Task | 职责 |
|---|---|---|
| Supervisor | requirement brief | 保留用户原始旅行约束，不自行补造关键字段 |
| Attraction Researcher | attractions | 调用景点搜索与地点详情工具 |
| Restaurant Researcher | restaurants | 调用餐厅搜索与地点详情工具 |
| Context Researcher | context | 查询天气、目的地信息和路线 |
| Planner | plan | 只使用研究结果中的 `place_id` 输出 `PlanDraft` |
| Reviewer | review | 输出语义审核结果；代码再执行确定性审核 |

三个 Research Task 设置 `async_execution=True`，由 CrewAI 并发调度；任务结束后按类型校验输出，并通过项目原有的 `merge_research_branches` 合并。任何研究分支返回错误都会保留为 ResearchBundle warning，不静默丢弃。

CrewAI 负责 Agent、Task、Crew 和执行编排；TripMate 负责 Provider 适配、Pydantic 数据契约、计划组装、预算/时间确定性校验及最终审核合并。审核失败后，Planner + Reviewer revision Crew 最多执行 `MAX_REPLANNING_ATTEMPTS` 次。

## 配置

CrewAI 路径目前要求 OpenAI-compatible LLM：

```dotenv
LLM_PROVIDER=openai
LLM_MODEL=<your-model>
LLM_API_BASE=<optional-openai-compatible-base-url>
LLM_API_KEY=<your-api-key>
TOOL_PROVIDER=mock
MAX_AGENT_STEPS=6
MAX_REPLANNING_ATTEMPTS=2
LOG_LEVEL=INFO
```

- `LLM_API_BASE` 可用于 OpenAI-compatible 服务；具体模型名和服务端兼容性取决于提供方。
- 默认 LangGraph Mock LLM 不是 CrewAI LLM backend，因此默认离线模式仍走原 LangGraph 入口。
- `TOOL_PROVIDER=mock` 使用合成旅行数据；它适合验证流程，不代表真实天气、路线或地点信息。
- 不要把 API Key 提交到仓库。

## 运行

准备一个符合 `TravelRequest` schema 的 JSON 文件：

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

CLI 会输出带时间戳的工作流日志，包括初始 Crew 启停、研究分支合并数量、分支失败 warning、每轮 revision 结果和最终审核状态。日志不输出目的地名称、请求正文、模型密钥或完整工具返回，避免把旅行请求和外部数据直接写入普通运行日志。

```bash
# 可在 .env 中调整
MAX_AGENT_STEPS=6
MAX_REPLANNING_ATTEMPTS=2
LOG_LEVEL=INFO
```

## 设计边界与已知限制

- 当前 CrewAI 实验入口是独立 CLI，不接管现有 FastAPI / Streamlit 服务，也不提供 LangGraph 的 checkpoint、resume 和 HITL 能力。
- CrewAI Tool 使用同步接口适配异步 `TravelDataProvider`。因此 `CrewAITripRunner.run` 应从同步 CLI/worker 调用，不能直接在已有 asyncio event loop 中调用。
- 目前 CrewAI 路径要求 OpenAI-compatible LLM；尚未为项目的 `MockTravelChatModel` 实现 CrewAI BaseLLM adapter。
- 研究分支输出、分支身份和 Planner / Reviewer 的 Pydantic 输出会在进入业务层前校验；模型生成内容仍需通过真实模型集成测试评估质量。
- 每个 Agent 的 `max_iter` 复用 `MAX_AGENT_STEPS`，避免 CrewAI Agent 无限迭代；revision 次数继续由 `MAX_REPLANNING_ATTEMPTS` 限制。该限制控制 Agent 迭代次数，不等同于端到端墙钟超时或严格 Token 预算。
- 工作流通过 Python logging 记录阶段级事件；当前尚未提供逐次 LLM token/cost 统计，也未对每个 provider tool call 实施全局计数器。
- 当前单元测试覆盖参数解析、结构化输出校验和 async tool bridge；真实 LLM、真实 Provider 的端到端表现需要配置服务后单独验证。
