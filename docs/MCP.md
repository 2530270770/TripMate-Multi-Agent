# MCP 工具集成（高德地图）

TripMate 通过 **Model Context Protocol (MCP)** 接入高德地图，作为 Research Agent 可选的一路真实数据来源。MCP 工具与原有的 `TravelDataProvider` 工具使用同一套 Harness 治理（注册、白名单、参数校验、超时、重试、调用预算、执行记录），但独立的模型/传输边界在 `app/mcp/`。

## 1. 架构

```text
Research Agent（LangChain Function Calling 闭环）
        │  只能调用本分支白名单中的工具
        ▼
Agent Harness: ToolRegistry / ToolExecutor
        │  参数校验 → 权限 → 预算 → 超时/重试 → 记录
        ▼
MCPSessionClient（官方 MCP Python SDK：stdio 或 streamable_http）
        │  initialize / tools/list / tools/call
        ▼
Amap MCP Server（app/mcp/amap_server.py，默认随主进程启动为 stdio 子进程）
        │
        ▼
高德 Web 服务 API：天气 / 地理编码 / 逆地理编码 / 输入提示
```

- 工具发现发生在应用启动时；只有被发现的工具才会注册进 `ToolRegistry`，模型看到的工具 schema 来自 MCP `tools/list`。
- 模型决定是否调用工具；执行循环把工具结果回写给模型，由 Agent 汇总。模型不能直接调用高德 API 或 MCP 客户端。
- 未启用 `AMAP_MCP_ENABLED` 时完全不启动 MCP 客户端/子进程。

## 2. 工具与权限

| MCP 工具 | 作用 | 输入（由 MCP schema 校验） | 结果归一化 | 仅允许的 Research 分支 |
|---|---|---|---|---|
| `maps_weather` | 城市天气预报 | `city` | `WeatherInfo` 列表 | `context` |
| `maps_geo` | 地址 → 经纬度 | `address`，可选 `city` | 保留结构化 geocode 结果并进入工具轨迹 | `context` |
| `maps_regeocode` | 经纬度 → 行政区划/地址 | `longitude`、`latitude` | 保留结构化 regeocode 结果并进入工具轨迹 | `context` |
| `maps_input_tips` | 关键词地点输入提示 / POI 候选 | `keywords`，可选 `city`、`datatype` | `Place` 候选列表 | `attractions`、`restaurants` |

权限控制有两层：

1. `ToolRegistry` 的 `allowed_agents` 只允许 `research` 使用这些 MCP 工具；Supervisor、Planner、Reviewer 既看不到 schema，也会在直接调用时得到 `denied`。
2. 每个 Research 分支还有任务级白名单（`BRANCH_TOOLS`）：例如 `context` 分支不能调用 `maps_input_tips`，`attractions` 分支不能调用 `maps_weather`。

`maps_input_tips` 返回的 `Place` 保留 `source_name`、`retrieved_at`、`data_origin=provider`、坐标/地址（若高德返回）；**价格、评分、开放时间、游玩时长缺失时保持 `None`**，不会被估算或伪造。MCP 返回的其他地点字段同样不做补造。

> `maps_geo` / `maps_regeocode` 的结果主要用于模型推理与执行轨迹（`TripRecord.trace.tool_records`），不会被伪装成景点/餐厅或写入计划。`maps_weather` 的日期由高德返回（通常为未来数天）；高德不覆盖的日期保持缺失。

## 3. 配置

| 变量 | 默认 | 说明 |
|---|---|---|
| `AMAP_MCP_ENABLED` | `false` | 设为 `true` 才启动 MCP 集成 |
| `AMAP_MCP_TRANSPORT` | `stdio` | `stdio`（内置高德 MCP Server）或 `streamable_http`（远程 MCP 端点） |
| `AMAP_API_KEY` | 空 | 高德 Web 服务 Key；stdio 模式必需，`streamable_http` 模式下会追加到未含 `key` 的 URL |
| `AMAP_MCP_URL` | `https://mcp.amap.com/mcp` | `streamable_http` 模式端点 |
| `AMAP_MCP_TOOLS` | 四个工具 | 逗号分隔的已启用工具子集 |
| `AMAP_MCP_TIMEOUT_SECONDS` | `20` | MCP 初始化/发现/单次工具调用超时 |
| `AMAP_HTTP_TIMEOUT_SECONDS` | `20` | 高德 Web 服务 HTTP 超时（内置服务器使用） |

内置 stdio 服务器（默认）：

```dotenv
AMAP_MCP_ENABLED=true
AMAP_MCP_TRANSPORT=stdio
AMAP_API_KEY=你的高德Key
AMAP_MCP_TOOLS=maps_weather,maps_geo,maps_regeocode,maps_input_tips
```

官方托管端点（streamable HTTP）：

```dotenv
AMAP_MCP_ENABLED=true
AMAP_MCP_TRANSPORT=streamable_http
AMAP_MCP_URL=https://mcp.amap.com/mcp
AMAP_API_KEY=你的高德Key
```

说明：

- 官方托管端点当前主要提供天气/地理编码等能力，**不保证提供输入提示工具**。若 `AMAP_MCP_TOOLS` 中请求了未提供的工具，应用仍可启动，但 `/api/system/status` 的 `mcp.missing_tools` / `mcp.warning` 会明确列出；需要四个工具时使用默认的内置 stdio 服务器。
- 若远程 MCP 工具返回非 JSON 文本，TripMate 会保留原始文本到工具结果/轨迹，但无法归一化为 `WeatherInfo`/`Place`；默认内置服务器返回 JSON，因此完整支持四个工具。
- Key 只通过环境变量提供，不写入日志；stdio 子进程通过环境变量收到 Key。真实 `.env` 不应提交。

## 4. 启动、失败与可观测性

- 应用启动时（FastAPI lifespan / CLI 每次运行）连接 MCP Server 并发现工具；随后按 `AMAP_MCP_TOOLS` 与实际提供的工具做交集注册。
- 若启用后配置错误、连接失败或服务没有提供任何受支持工具，**不会崩溃**：MCP 状态标记为不可用，`/api/system/status` 返回 `connected=false` 与安全 `warning`，日志记录原因；已有的开放数据/Provider 工具继续工作，规划不会使用不存在的 MCP 工具。
- 单次工具调用错误（包括 MCP `isError`、超时）会成为工具执行记录；`ToolExecutor` 只对暂时性错误做有限重试。Research 分支的失败降级为警告，不会伪造数据。
- 每次工具调用都记录在 `TripRecord.trace.tool_records`，包含 `tool_name`、`agent_name`、状态、耗时、尝试次数和安全错误摘要。
- `GET /api/system/status` 返回 `mcp.enabled`、`connected`、`available_tools`、`missing_tools`、`warning`（不包含 Key/URL 密钥）。

## 5. 离线测试与真实验收

离线测试不需要高德 Key，也不访问真实网络：

```bash
uv run pytest tests/unit/test_mcp_amap.py tests/unit/test_mcp_integration.py tests/integration/test_mcp_workflow.py
```

覆盖：高德 HTTP 响应归一化与错误映射、MCP Server 工具契约、MCP JSON Schema → Pydantic 参数模型、真实 stdio MCP 协议往返（测试用本地 fake MCP Server）、工具白名单（未知/未授权/非法参数不执行）、Research 工作流经 Harness 调用 MCP 并合并 `WeatherInfo`/`Place`、运行时缺失工具/启动失败诊断。

真实高德验收需要你自己的 `AMAP_API_KEY`。本仓库开发环境已配置真实高德 Key，并在 2026-12-26 完成真实验收：

- **四个 MCP 工具全部经真实高德 Web 服务调用成功**：`maps_weather`（北京 2026-12-26～29 预报）、`maps_geo`（天安门 → 经纬度 116.397463, 39.909187）、`maps_regeocode`（坐标 → 北京市东城区天安门）、`maps_input_tips`（北京“故宫”返回 10 个候选，`data_origin=provider`）。
- 完整真实 API 工作流（真实 `deepseek-flash` LLM + `TOOL_PROVIDER=live` + 真实高德 MCP + 本地 BGE embedding + 真实 Milvus）中，高德四个工具全部实际出现在 `trace.tool_records` 且状态为 `success`；行程中出现了高德来源的餐厅候选（`source_name=高德地图 (Amap Web Service)`）。
- 真实高德调用期间发现并修复了 httpx 日志可能暴露 `key=` 的问题：高德 MCP 子进程/应用日志现在对查询参数中的敏感值做脱敏，并抑制 httpx INFO 请求日志。

本地复现命令（需真实 Key；不要把 Key 写入脚本或提交）：

```bash
# .env 中配置 AMAP_MCP_ENABLED=true、AMAP_MCP_TRANSPORT=stdio、AMAP_API_KEY=...
uv run uvicorn app.main:app --reload
# 提交一个中国城市的行程后，检查 /api/trips/{id} 的 trace.tool_records 与 research.weather
```

高德服务可能受配额、限流、覆盖范围与条款约束；数据以高德返回为准，TripMate 不保证其完整性或实时性。真实数据与 Mock 数据仍通过 `source_name` / `data_origin` 区分。
