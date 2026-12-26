# TripMate 演示指南

默认 Mock 模式无需任何 API Key，所有外部数据均为合成演示数据（`data_origin=mock`）。以下演示覆盖：多 Agent 协作、工具调用与来源、确定性校验、有限重规划、Harness 限制、澄清/确认、持久化、API 与 UI、评估。

## 0. 环境

```bash
uv sync
uv run pytest                      # 应看到 "199 passed"
```

## 1. 本地 CLI（最快）

```bash
uv run python -m app.cli demo
```

预期：走完整 LangGraph 流程，输出 5 天（大阪+京都）结构化行程，包含：
- 每日活动时间段、地点、来源标注（`mock`）；
- 费用明细、预算上限（人均预算 × 人数）、剩余预算；
- 审核状态与提示（Mock 数据声明、费用范围提示）；
- “执行轨迹”：3 个 Research 分支 + Planner + Reviewer 的 Agent 记录，以及 `search_attractions` / `search_restaurants` / `get_weather` / `search_destination_info` 工具调用记录。

自然语言请求：

```bash
uv run python -m app.cli plan "2026-05-01 到 2026-05-03 去大阪和京都旅行，2人，人均预算8000元，喜欢动漫、美食、自然和历史，行程轻松一点，要求：不要安排太满"
```

## 2. 启动 API 与 UI

两个终端：

```bash
# 终端 A
uv run uvicorn app.main:app --reload
# 终端 B
uv run streamlit run frontend/app.py
```

- API 文档：<http://127.0.0.1:8000/docs>
- UI：<http://localhost:8501>

UI 操作步骤：
1. 表单保留默认值（大阪+京都 5 天、2 人、人均 8000 元、轻松、兴趣与要求），点击“生成行程”。
2. 查看“每日行程”：每日卡片包含时间、地点、活动、费用、来源（Mock 标注）。
3. 查看费用明细、预算上限、剩余预算、审核状态与问题/警告。
4. 展开“数据来源”查看 `source_name` / `data_origin` / URL；展开“Agent 执行记录”和“工具调用记录”查看顺序、步数、耗时与状态；“进度事件（SSE 回放）”展示事件轨迹与计划版本。
5. 在“修改需求并重新规划”中修改预算或节奏、填写反馈（例如“希望安排一天自由活动”），提交后生成新版本计划；未修改的原始约束保持不变。

## 3. API / SSE 演示

### 3.1 创建并检索

```bash
curl -s -X POST http://127.0.0.1:8000/api/trips \
  -H "Content-Type: application/json" \
  -d '{"request":{"destinations":["Osaka"],"start_date":"2026-05-01","end_date":"2026-05-02","travelers":2,"total_budget":"50000","currency":"CNY","budget_basis":"total","interests":["历史","美食"],"travel_pace":"relaxed"}}'
```

记下返回的 `trip_id`（JSON 中 `status` 应为 `completed`，`plan_version` 为 1）：

```bash
curl -s http://127.0.0.1:8000/api/trips/<trip_id>
curl -s http://127.0.0.1:8000/api/trips/<trip_id>/versions
curl -s -N "http://127.0.0.1:8000/api/trips/<trip_id>/events?follow=false"
```

SSE 文本以 `event: ...` 与 `data: {...}` 成对出现；可看到 `trip_created`、`requirements_parsed`、3 次 `research_branch_completed`、`plan_created`、`validation_completed`、`semantic_review_completed`、`plan_finalized`、`workflow_completed`。

### 3.2 预算紧张触发重规划

```bash
curl -s -X POST http://127.0.0.1:8000/api/trips \
  -H "Content-Type: application/json" \
  -d '{"request":{"destinations":["Osaka"],"start_date":"2026-05-01","end_date":"2026-05-02","travelers":2,"total_budget":"1000","currency":"CNY","budget_basis":"total","interests":["历史","美食"],"travel_pace":"moderate"}}'
```

预期：`status` 仍为 `completed`，`plan_version` 为 2（首版超预算 → 评审反馈 → 重规划后通过）；事件回放中出现 `replanning`。

### 3.3 缺失信息 → 澄清 → 恢复

```bash
curl -s -X POST http://127.0.0.1:8000/api/trips \
  -H "Content-Type: application/json" \
  -d '{"query":"计划去大阪旅行5天，2人，人均预算8000元，喜欢美食"}'
```

预期：`status=awaiting_clarification`，`pending_input.type=clarification`，`missing_fields` 含 `start_date`/`end_date`，`plan=null`。

```bash
curl -s -X POST http://127.0.0.1:8000/api/trips/<trip_id>/resume \
  -H "Content-Type: application/json" \
  -d '{"answer":{"start_date":"2026-05-01","end_date":"2026-05-05"}}'
```

预期：恢复完成后 `status=completed`，计划请求快照包含日期；再次 resume 返回 `409 invalid_workflow_state`。

### 3.4 计划确认（HITL）

```bash
curl -s -X POST http://127.0.0.1:8000/api/trips \
  -H "Content-Type: application/json" \
  -d '{"request":{"destinations":["Osaka"],"start_date":"2026-05-01","end_date":"2026-05-02","travelers":2,"total_budget":"50000","currency":"CNY","budget_basis":"total","interests":["历史","美食"],"travel_pace":"relaxed"},"require_confirmation":true}'
```

预期：`status=awaiting_confirmation`，`pending_input.type=confirmation`，此时 `plan` 是待确认版本且尚未出现在 `/versions`。

```bash
# 批准
curl -s -X POST http://127.0.0.1:8000/api/trips/<trip_id>/resume \
  -H "Content-Type: application/json" -d '{"answer":{"approved":true}}'
# 或者拒绝并给反馈（触发有界修订后再次请求确认）
curl -s -X POST http://127.0.0.1:8000/api/trips/<trip_id>/resume \
  -H "Content-Type: application/json" \
  -d '{"answer":{"approved":false,"feedback":"希望增加自然景点"}}'
```

确认完成后再查 `/versions` 应出现已批准版本。

### 3.5 冲突约束 / 重规划上限

```bash
curl -s -X POST http://127.0.0.1:8000/api/trips \
  -H "Content-Type: application/json" \
  -d '{"request":{"destinations":["Osaka","Kyoto"],"start_date":"2026-05-01","end_date":"2026-05-01","travelers":2,"total_budget":"100","currency":"CNY","budget_basis":"total","interests":["动漫","美食","自然","历史"],"travel_pace":"relaxed"}}'
```

预期：`status=completed`、`plan.review_status="unresolved_issues"`，`plan.issues` 与 `final_response.unresolved_errors` 显式暴露预算问题；事件中有 2 次 `replanning`（`MAX_REPLANNING_ATTEMPTS=2`），不会无限循环，也不会伪装通过。

### 3.6 用户修改并重新规划

```bash
curl -s -X PATCH http://127.0.0.1:8000/api/trips/<trip_id> \
  -H "Content-Type: application/json" \
  -d '{"updates":{"total_budget":"60000","travel_pace":"relaxed"},"feedback":"希望安排一天自由活动"}'
```

预期：返回新计划（`plan_version` 递增）；未修改的字段（目的地、日期、人数、预算口径、兴趣等）保持原值；`requirements` 保留旧要求并追加反馈。无效修改（如结束日期早于开始日期）返回 `422 invalid_user_input`，已存 trip 不被破坏。

## 4. 持久化与重启

- 计划/版本/事件保存在 `DATABASE_PATH`（默认 `data/tripmate.db`，SQLite）。停止并重启 API 后，`GET /api/trips/<trip_id>` 仍返回原计划，`/versions` 仍可检索。
- 工作流中断状态：设置 `CHECKPOINT_BACKEND=sqlite`（`CHECKPOINT_PATH` 默认 `data/checkpoints.sqlite`）后，澄清/确认暂停状态在重启后仍可通过 resume 恢复。
- 注意：`CHECKPOINT_BACKEND=memory` 时，进程重启后未完成的中断无法恢复，已完成计划不受影响（仍在 SQLite 中）。

## 5. 评估

```bash
uv run python -m eval.runner
```

- 10 个 Mock 用例覆盖单城市、多城市、紧预算重规划、缺失字段澄清恢复、高密度行程、冲突约束重试上限、Provider 超时降级、评审缺陷重规划、持续缺陷重试上限、用户修改。
- 输出 `eval/reports/results.json` 与 `eval/reports/summary.md`；最近结果与指标解释见 [EVALUATION.md](EVALUATION.md)。

## 6. Docker Compose

```bash
docker compose up --build
```

- API：<http://localhost:8000>，UI：<http://localhost:8501>。数据卷 `tripmate_data` 持久化 SQLite；默认 Mock 模式、SQLite Checkpoint。Compose 会读取项目根目录 `.env` 的 `LLM_*`、`TOOL_PROVIDER`、真实模式超时/重试变量并传入 API 容器，因此 `.env` 为 live 时容器也使用真实模式。停止：`docker compose down`（`-v` 会删除数据卷）。

## 7. 观察 Harness 治理

- 工具只能在 `ToolRegistry` 注册并通过 `ToolExecutor` 调用；未知/未授权/参数错误工具不会执行，并作为结构化 `ToolMessage` 反馈给模型（见测试）。
- 步数、工具调用数、任务时长、Token（provider 提供 usage 时）与重规划次数都有明确上限；超限以明确状态失败（`max_steps_exceeded`、`tool_budget_exceeded`、`time_exceeded`、`token_budget_exceeded`），不静默截断。
- Mock 模式下模型/数据均为演示实现；真实模式（OpenAI 兼容 LLM + `TOOL_PROVIDER=live` 内置开放数据适配器）见下一节与 [LIVE.md](LIVE.md)。

## 8. 真实模式演示（LLM + 开放数据）

真实模式不是 Mock 的替代开关，而是两个独立维度：
- `LLM_PROVIDER=openai` + `LLM_MODEL` + `LLM_API_BASE` + `LLM_API_KEY`：真实 LLM（需支持 tool calling）。
- `TOOL_PROVIDER=live`：真实开放数据（OpenStreetMap / Open-Meteo / OSRM / Wikipedia，无需数据 API Key）。

在 `.env` 中设置这些值，并按需放入：

```dotenv
TOOL_TIMEOUT_SECONDS=45
TOOL_MAX_RETRIES=2
TOOL_RETRY_BACKOFF_SECONDS=1.0
MAX_TASK_DURATION_SECONDS=360
```

使用临近真实当前日期的短行程示例：

```bash
uv run python -m app.cli plan "计划 2026-12-26 到 2026-12-27 去大阪旅行，2人，总预算100000日元，喜欢历史和美食，行程轻松一点，要求：包含本地美食"
```

真实模式演示检查点：
1. CLI 输出中来源为 `OpenStreetMap (Overpass API)` / `Open-Meteo forecast API` / `Wikipedia (Chinese/English)`，并带有真实 `source_url`。
2. 计划活动的地点数据来自真实 OSM 对象，含真实坐标、开放时间（若有）和 `data_origin=provider`。
3. 天气来自 Open-Meteo；若日期超出预报窗口会出现缺失警告，不会编造。
4. 预算币种使用当地币种（日本用 `JPY`）；价格缺失时计划会给出警告。
5. 公开服务可能耗时较长或临时失败，日志中会看到重试；某分支失败时工作流可继续并带警告。

真实模式的限制、数据来源署名与 API/UI 用法见 [LIVE.md](LIVE.md)。

## 9. 高德 MCP 工具（可选）

需要你自己的高德 Web 服务 Key（本仓库开发环境未提供，不执行真实高德调用）。在 `.env` 中：

```dotenv
AMAP_MCP_ENABLED=true
AMAP_MCP_TRANSPORT=stdio
AMAP_API_KEY=你的高德Key
```

启动 API/CLI 后：

1. `GET /api/system/status` 中 `mcp.connected=true`，`available_tools` 列出 `maps_weather`、`maps_geo`、`maps_regeocode`、`maps_input_tips`。
2. 提交中国城市行程（例如 “2026-05-01 到 2026-05-03 去北京旅行，2人，总预算5000元，喜欢历史，行程轻松”），查看 `trace.tool_records` 中 `tool_name` 以 `maps_` 开头的调用（`agent_name=research`）。
3. `maps_input_tips` 的候选会出现在 `research.attractions`/`research.restaurants`，`source_name` 为高德来源、`data_origin=provider`；价格/评分/开放时间为空表示高德未提供，不会编造。
4. 将 `AMAP_MCP_TOOLS` 改成只含部分工具，或用 `streamable_http` 连接官方端点，可验证工具发现/缺失诊断；未授权 Agent 或分支调用会得到 `denied`（见测试）。

离线验证：`uv run pytest tests/unit/test_mcp_amap.py tests/unit/test_mcp_integration.py tests/integration/test_mcp_workflow.py`。更多说明见 [MCP.md](MCP.md)。

## 10. 长期偏好记忆（可选）

先启动 Milvus 并配置 embedding（见 [MEMORY.md](MEMORY.md)）：

```bash
docker compose -f docker-compose.yml -f docker-compose.milvus.yml up -d --build
```

```dotenv
MEMORY_BACKEND=milvus
MILVUS_URI=http://localhost:19530
EMBEDDING_PROVIDER=local
EMBEDDING_MODEL=BAAI/bge-small-zh-v1.5
EMBEDDING_CACHE_DIR=data/fastembed_cache
```

也可以使用 `EMBEDDING_PROVIDER=openai` 搭配 `EMBEDDING_MODEL` / `EMBEDDING_API_BASE` / `EMBEDDING_API_KEY`。

1. 第一次规划：`POST /api/trips` 带 `"user_id": "demo-user"`（或在 UI 表单填写用户 ID，或 CLI `--user-id demo-user`）。响应 `memory.stored_count > 0`，`memory.recalled` 为空。
2. 第二次规划：同一 `user_id`、不同 trip/会话，响应 `memory.recalled` 包含历史偏好与 `score`；Planner 的模型输入包含 `recalled_preferences`（可通过调试/测试观察）。
3. `GET /api/memories?user_id=demo-user` 查看已保存偏好；`GET /api/system/status` 查看 `memory.enabled`。
4. 断开 Milvus 或提供无效 embedding Key 再规划：流程仍完成，但 `plan.warnings`、`TripRecord.memory.warnings` 与 SSE 出现“长期偏好记忆检索/写入失败”提示，不会静默使用虚假记忆。

离线验证：`uv run pytest tests/unit/test_memory.py tests/unit/test_milvus_store.py tests/integration/test_memory_workflow.py`。
