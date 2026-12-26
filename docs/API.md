# TripMate API 接口说明

基础地址：`http://127.0.0.1:8000`；交互式文档：`/docs`（OpenAPI JSON：`/openapi.json`）；健康检查：`GET /health`。

默认旅行数据 Provider 为真实开放数据模式（`TOOL_PROVIDER=live`），使用 OpenStreetMap、Open-Meteo、OSRM-compatible routing 与 Wikipedia；LLM Provider 独立配置，默认 `LLM_PROVIDER=mock`。只有显式设置 `TOOL_PROVIDER=mock` 才使用合成演示数据（`data_origin=mock`）。实时数据仍受公共服务覆盖范围、限流与更新时间影响；未知价格/时长不会伪装成已核验事实。接口不会返回原始 Provider 异常或密钥。

## 数据对象 `TripRecord`

| 字段 | 说明 |
|---|---|
| `trip_id` | 稳定的旅行 ID |
| `thread_id` | 当前工作流线程 ID（LangGraph Checkpoint）；每次 PATCH 重规划生成新线程 |
| `user_id` | 可选用户标识；用于跨会话长期偏好记忆（未提供时为 `null`） |
| `status` | `running` / `awaiting_clarification` / `awaiting_confirmation` / `completed` / `failed` |
| `request` | 已验证的 `TravelRequest` 快照（需求不完整时可能为 `null`） |
| `plan` | 最新 `TravelPlan`（含每日行程、费用、`review_status`、问题、警告、来源、`plan_version`） |
| `review` | 合并后的 `ReviewResult` |
| `warnings` | 计划级提示与数据声明 |
| `pending_input` | 暂停时的待处理输入：`{type: clarification|confirmation, question, missing_fields, plan_version, summary, review_status}` |
| `final_response` | 终点响应摘要（成功/失败/未解决问题） |
| `error` | 安全错误摘要（失败时非空） |
| `trace` | `agent_records` 与 `tool_records`（步骤、状态、尝试次数、耗时、安全错误摘要） |
| `memory` | 长期偏好摘要：`recalled`（本次召回，含 `score`）、`stored_count`（本次写入/更新条数）、`warnings` |
| `plan_version` | 当前计划版本号（从 1 开始，每次成功重新生成递增；重规划尝试次数不直接等于版本号） |
| `created_at` / `updated_at` | ISO 时间戳 |

## 端点

### `POST /api/trips` — 创建旅行规划

请求体必须且只能提供 `query`（自然语言）或 `request`（结构化 `TravelRequest`）之一，可选 `require_confirmation: true` 覆盖本 Trip 的确认策略；可选 `user_id`（1-64 位：字母/数字/Unicode 字母、`_`、`.`、`@`、`:`、`-`）用于长期偏好记忆。相同 `user_id` 的不同 trip 共享偏好；不提供时不召回也不写入。

```json
{
  "request": {
    "destinations": ["Osaka", "Kyoto"],
    "start_date": "2026-05-01",
    "end_date": "2026-05-05",
    "travelers": 2,
    "total_budget": "8000",
    "currency": "CNY",
    "budget_basis": "per_person",
    "interests": ["动漫", "美食", "自然", "历史"],
    "travel_pace": "relaxed",
    "requirements": ["尽量不折返"]
  },
  "require_confirmation": false,
  "user_id": "demo-user"
}
```

或：

```json
{"query": "计划 2026-05-01 到 2026-05-03 去大阪和京都旅行，2人，人均预算8000元，喜欢动漫、美食、自然和历史，行程轻松一点"}
```

响应 `201 Created`，返回 `TripRecord`。工作流同步运行到完成、失败或暂停：

- 需求缺失：`status=awaiting_clarification`，`pending_input.type=clarification`，`final_response=null`，`plan=null`；不猜测缺失的日期/人数/预算金额/预算口径。
- 需要确认：`status=awaiting_confirmation`，`pending_input.type=confirmation`，此时 `plan` 为待确认版本，尚未写入版本历史。
- 完成：`status=completed`；若重试耗尽仍未通过校验，`plan.review_status=unresolved_issues`、`plan.issues` 与 `final_response.unresolved_errors` 明确暴露问题。
- 失败：`status=failed`，`error` 与 `final_response` 包含安全错误摘要。
- `memory` 字段：启用记忆且提供 `user_id` 时，召回结果在需求验证后填入 `recalled`；计划完成时写入偏好并更新 `stored_count`；记忆不可用/失败时 `warnings` 与计划警告会明确说明（不阻止规划）。

### `GET /api/trips/{trip_id}` — 检索

返回 `TripRecord`；不存在时 `404`。

### `PATCH /api/trips/{trip_id}` — 修改约束 / 重新规划

请求体至少包含以下之一（`request` 与 `updates` 互斥）：

- `updates`：对已存 `request` 的局部字段更新；合并后重新校验整个 `TravelRequest`，未被更新的原始硬约束（目的地、日期、人数、预算口径、兴趣、偏好、特殊要求等）保持不变。未知字段或校验失败返回 `422 invalid_user_input`。
- `request`：显式完整替换请求。
- `feedback`：追加到 `requirements`（去重）并触发重新规划。
- `require_confirmation`：可选，覆盖本 Trip 的确认策略。

修改会更新请求快照、创建新的工作线程并重新运行完整工作流；返回 `200` 与新的 `TripRecord`，计划版本在上一成功版本基础上递增。若尚未形成已验证的需求（仍在澄清中且没有 `request`），返回 `409 invalid_workflow_state`。

```json
{"updates": {"total_budget": "9000", "travel_pace": "moderate"}, "feedback": "希望安排一天自由活动"}
```

### `POST /api/trips/{trip_id}/resume` — 恢复暂停的工作流

```json
{"answer": {"start_date": "2026-05-01", "end_date": "2026-05-05"}}
```

`answer` 可以是字符串/布尔/对象，不能为 `null` 或空白字符串：

- 澄清：字符串（自然语言补充，与原需求合并解析）或字段对象（如上面的日期；也可提供 `travelers`、`total_budget`、`budget_basis`、`destinations` 等）。
- 确认：`{"approved": true}`、`true`、`"确认"` / `"approve"` 等批准；`{"approved": false, "feedback": "..."}` 或文本拒绝。拒绝会触发有界重规划；修订后的计划重新审核并再次请求确认。

响应 `200` 返回恢复后的 `TripRecord`；再次暂停时 `pending_input` 非空。trip 未处于等待状态时返回 `409`；不存在返回 `404`。

### `GET /api/trips/{trip_id}/versions` — 计划版本历史

返回已完成的计划版本列表（按版本升序）；等待确认但未批准的版本不在其中。

### `GET /api/trips/{trip_id}/events` — 进度事件（SSE）

查询参数：

- `follow=true`（默认）：先回放已持久化事件，再跟随实时事件；当 trip 进入完成/失败/等待用户输入状态且没有更多事件时结束流。
- `follow=false`：只回放现有事件后结束。
- `after_id=N`：只返回 `event_id > N` 的事件。
- 标准 SSE 重连头 `Last-Event-ID: N`：在未提供 `after_id` 时作为恢复游标；若两者同时提供，以 `after_id` 为准。
- 实时订阅队列有界；慢客户端导致队列溢出时，服务端从 SQLite 事件日志补发遗漏事件，不会无限累积内存队列。
- 活跃连接在空闲时每 15 秒发送 SSE 注释心跳，避免代理将连接误判为空闲。

响应 `text/event-stream`，每个事件：

```text
id: 12
event: plan_created
data: {"event_id": 12, "trip_id": "...", "type": "plan_created", "message": "Plan version 1 created", "agent": "planner", "data": {"plan_version": 1}, "timestamp": "..."}
```

事件类型包括：`trip_created`、`requirements_parsed`、`clarification_required`、`clarification_waiting`、`research_branch_completed`、`research_merged`、`plan_created`、`validation_completed`、`semantic_review_completed`、`replanning`、`confirmation_requested`、`confirmation_approved`、`confirmation_rejected`、`plan_finalized`、`workflow_completed`、`workflow_failed`、`trip_updated`、`trip_resumed`，以及记忆相关的 `memory_recalled`、`memory_recall_failed`、`memory_updated`、`memory_write_failed`。

### `GET /api/memories?user_id=...` — 查看长期偏好

返回该用户已保存的偏好（最多 100 条，按创建时间倒序）：

```json
{"enabled": true, "items": [{"memory_id": "…", "user_id": "demo-user", "memory_type": "interest", "content": "用户兴趣偏好：美食", "source_trip_id": "…", "created_at": "…", "score": null}]}
```

- `MEMORY_BACKEND=disabled`（或未装配记忆服务）时返回 `{"enabled": false, "items": []}`。
- Milvus 读取失败返回 `503 memory_store_error`。
- 不返回 embedding 向量；`user_id` 校验失败返回 `422`。

### `GET /api/system/status` — 可选集成诊断

返回 MCP 与长期记忆的安全状态（不含密钥/URL Key）：

```json
{
  "mcp": {"enabled": true, "connected": true, "available_tools": ["maps_weather", "maps_geo"], "missing_tools": ["maps_input_tips"], "warning": null},
  "memory": {"enabled": true, "backend": "milvus"}
}
```

MCP 不可用/未配置时 `connected=false` 并给出安全 `warning`；应用仍可启动并使用其它工具。

## 错误格式

所有错误统一为：

```json
{"error": {"code": "trip_not_found", "message": "Trip 'x' was not found."}}
```

校验错误会附加 `details`（仅 `loc`/`msg`/`type`，不回显用户输入）：

| HTTP | code | 场景 |
|---|---|---|
| 404 | `trip_not_found` | trip 不存在；未知路由统一为 `not_found` |
| 409 | `invalid_workflow_state` | 非暂停状态调用 resume、缺少可更新请求等 |
| 422 | `validation_error` | 请求体字段/组合校验失败 |
| 422 | `invalid_user_input` | 用户修改合并后校验失败、未知字段、无变化等 |
| 503 | `memory_store_error` | `GET /api/memories` 读取 Milvus 失败 |
| 500 | `workflow_execution_failed` | 工作流执行异常（trip 标记为失败） |
| 500 | `internal_error` | 未预期错误（不返回堆栈或原始异常） |

## 同步执行与 SSE 说明

`POST /api/trips` 与 `PATCH`、`resume` 在当前请求内运行工作流直到完成或暂停，不返回后台任务 ID；因此单个客户端通常先收到 JSON 响应，再用 `GET .../events` 回放完整事件轨迹。`follow=true` 适用于另一个并发客户端正在创建/恢复/修改同一 trip 时观察实时进度。

## 数据与确定性说明

- 预算汇总、每日/分类费用、剩余预算、时间重叠、旅行间隔、开放时间证据、节奏负载、币种一致性均由确定性代码计算；LLM 只提出地点与时间。
- 未提供的信息保持为未知/警告，不编造；Mock 数据与模型估算在计划、警告、来源表和 UI 中显式标记。
- 当前不实现真实预订、支付、酒店/机票库存或跨币种汇率换算。
