# TripMate 环境与运行说明

## 前置条件

- Python 3.11+（仓库固定 `.python-version` 为 3.12）
- [uv](https://docs.astral.sh/uv/)
- 旅行数据默认使用无需 Key 的真实开放数据，但需要网络
- 默认 LLM 为离线 Mock，无需模型 API Key；配置真实 LLM 时需要支持 tool calling 的 OpenAI 兼容接口及 API Key

## 安装

```bash
uv sync
```

## 配置

复制 `.env.example` 为 `.env` 并按需修改。默认配置使用 Mock LLM + Live 旅行数据：

- `LLM_PROVIDER=mock`：确定性 Mock LLM；`openai` 需要 `LLM_MODEL` 与 `LLM_API_KEY`（或 `OPENAI_API_KEY`）。
- `TOOL_PROVIDER=live`（默认）：真实公开数据（OpenStreetMap/Open-Meteo/OSRM/Wikipedia），需要网络；`TOOL_PROVIDER=mock` 才使用合成 Mock 数据，适合离线演示与评估。详细配置与限制见 [LIVE.md](LIVE.md)。
- Live 模式建议设置 `LIVE_USER_AGENT`（Wikimedia 要求含联系 URL/邮箱）、`TOOL_TIMEOUT_SECONDS=45`、`TOOL_MAX_RETRIES=2`、`TOOL_RETRY_BACKOFF_SECONDS=1.0`、`MAX_TASK_DURATION_SECONDS=360`。
- 执行限制：`MAX_AGENT_STEPS`、`MAX_TOOL_CALLS`、`MAX_TASK_DURATION_SECONDS`、`MAX_REPLANNING_ATTEMPTS`、`TOOL_TIMEOUT_SECONDS`、`TOOL_MAX_RETRIES`。
- `DATABASE_PATH`、`CHECKPOINT_BACKEND`（`memory`/`sqlite`）、`CHECKPOINT_PATH`、`REQUIRE_CONFIRMATION`、`MAX_CONTEXT_CHARS`。

### 真实 LLM 配置（可选）

```dotenv
LLM_PROVIDER=openai
LLM_MODEL=你的模型名
LLM_API_BASE=https://你的兼容接口/v1
LLM_API_KEY=你的密钥
TOOL_PROVIDER=live
TOOL_TIMEOUT_SECONDS=45
TOOL_MAX_RETRIES=2
TOOL_RETRY_BACKOFF_SECONDS=1.0
MAX_TASK_DURATION_SECONDS=360
```

- 不需要数据服务 API Key；数据来自 OSM Nominatim/Overpass、Open-Meteo、routing.openstreetmap.de、Wikipedia。
- Live 旅行数据会访问公共服务；若同时配置真实 LLM，整趟规划可能需要数分钟。公开服务可能限流/超时并导致部分调研降级；数据来源、价格/币种规则和限制见 [LIVE.md](LIVE.md)。
- 外币行程请使用当地币种（如日本用 `JPY`）；系统不做静默汇率换算。
- 公共部署请把 `LIVE_USER_AGENT` 改为真实可联系 URL/邮箱。

## 本地 CLI（M1）

```bash
uv run python -m app.cli demo
uv run python -m app.cli plan "2026-05-01 到 2026-05-03 去大阪和京都旅行，2人，人均预算8000元，喜欢动漫、美食、自然和历史，行程轻松一点，要求：不要安排太满"
uv run python -m app.cli plan --interactive "计划去大阪旅行5天，2人，人均预算8000元，喜欢美食"
uv run python -m app.cli demo --confirm --interactive
```

自然语言请求若缺少关键信息（日期、人数、预算金额或预算口径），系统会返回补充问题而不是猜测。

- `--interactive`：使用 Checkpointer 暂停/恢复工作流，交互回答澄清问题或确认计划。
- `--confirm`：审核通过后暂停并要求确认；拒绝时可填写反馈，触发有界重规划。
- `CHECKPOINT_BACKEND=sqlite` 时，工作流中断状态写入 `CHECKPOINT_PATH`，进程重启后可恢复。

## 测试

```bash
uv run pytest
```

测试使用 Mock LLM 与 Mock Provider，并对 Live Provider 使用 `httpx.MockTransport`；不访问真实网络、不需要 API Key。

## FastAPI 后端（M5）

```bash
uv run uvicorn app.main:app --reload
```

- API：<http://127.0.0.1:8000>；OpenAPI 文档：<http://127.0.0.1:8000/docs>；健康检查：<http://127.0.0.1:8000/health>。
- 计划、计划版本、事件存入 `DATABASE_PATH`（默认 `data/tripmate.db`）；`CHECKPOINT_BACKEND=sqlite` 时工作流检查点存入 `CHECKPOINT_PATH`（默认 `data/checkpoints.sqlite`）。
- 应用重启后已完成的计划仍可通过 `GET /api/trips/{trip_id}` 检索；待处理的中断需 SQLite Checkpoint 才能在重启后恢复。
- 接口细节、示例与错误码见 [API.md](API.md)。

## Streamlit UI（M5）

先启动 API，再在另一个终端运行：

```bash
uv run streamlit run frontend/app.py
```

- UI：<http://localhost:8501>；页面顶部/侧边栏可修改 API 地址（环境变量 `TRIPMATE_API_URL`，默认 `http://127.0.0.1:8000`）。
- 支持：填写需求、等待澄清时补充信息、确认/拒绝计划、每日行程/费用/审核/来源/执行轨迹/事件回放/版本查看、修改预算/人数/节奏/反馈并重新规划。
- 页面标注每条数据的数据来源；Mock/开放数据与模型估算（如适用）不要当作已核验的官方信息。

## Docker Compose（M5）

```bash
docker compose up --build
```

- API：<http://localhost:8000>（文档 `/docs`），UI：<http://localhost:8501>。
- 数据保存在命名卷 `tripmate_data` 中（`/data/tripmate.db`、`/data/checkpoints.sqlite`）；默认使用 Live 旅行数据 + Mock LLM，无需数据服务 API Key，但需要网络。
- 停止：`docker compose down`（加 `-v` 会删除持久化数据卷）。

## Mock 数据声明

只有显式设置 `TOOL_PROVIDER=mock` 时，景点/餐厅/天气/路线/目的地资料才来自合成演示数据（`data_origin=mock`），不是实时、已核验或官方信息；行程中的交通费用与费用范围提示均为模型估算。真实出行前必须通过官方渠道核验开放时间、价格与交通。
