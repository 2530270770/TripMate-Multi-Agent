# 真实模式（Live）使用说明

TripMate 默认使用真实开放数据进行旅行调研，不需要付费数据 API Key。旅行数据 Provider 与 LLM Provider 相互独立：默认 `TOOL_PROVIDER=live`，而 `LLM_PROVIDER=mock` 仅表示使用离线规则模型，不代表旅行数据来自 Mock。若要使用真实模型进行需求解析、工具调用和语义审核，请配置支持 tool calling 的 OpenAI 兼容模型。

- **LLM**：配置 `LLM_PROVIDER=openai` 后，通过 OpenAI 兼容接口调用真实模型（如 DeepSeek、OpenAI 兼容网关等）；未配置时使用明确标识的离线 Mock LLM。
- **旅行数据**：`TOOL_PROVIDER=live` 使用 OpenStreetMap、Open-Meteo、OSRM 兼容路由与 Wikipedia 等公开服务。
- Mock Provider 仅用于隔离测试与离线评估；正常 CLI/API/UI 运行默认使用 Live Provider。真实运行遇到网络错误时不得静默回退到 Mock。

## 1. 配置

复制并修改 `.env`（该文件已被 `.gitignore` 忽略，**不要提交真实密钥**）：

```dotenv
LLM_PROVIDER=openai
LLM_MODEL=你的模型名
LLM_API_BASE=https://你的兼容接口/v1
LLM_API_KEY=你的密钥

TOOL_PROVIDER=live
# 公开数据源较慢且偶发限流；真实模式建议放宽工具超时与任务时长
TOOL_TIMEOUT_SECONDS=45
TOOL_MAX_RETRIES=2
TOOL_RETRY_BACKOFF_SECONDS=1.0
MAX_TASK_DURATION_SECONDS=360
```

其他可选的真实模式配置（均有默认值，通常无需设置）：

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `LIVE_USER_AGENT` | `TripMate/0.6 (https://github.com/2530270770/TripMate-Multi-Agent) httpx/0.28` | 请求公开服务的 User-Agent；Wikimedia 要求包含可联系 URL/邮箱。公开部署请改为真实联系信息 |
| `LIVE_HTTP_TIMEOUT_SECONDS` | `25` | 单次 HTTP 读超时（秒） |
| `NOMINATIM_URL` | `https://nominatim.openstreetmap.org` | 目的地地理编码/范围查询 |
| `NOMINATIM_MIN_INTERVAL_SECONDS` | `1.1` | Nominatim 最小请求间隔，遵守其使用政策 |
| `LIVE_GEOCODE_CACHE_TTL_SECONDS` | `86400` | 成功地理编码缓存 24 小时 |
| `LIVE_PLACE_CACHE_TTL_SECONDS` | `21600` | 单地点详情缓存 6 小时 |
| `LIVE_OVERPASS_CACHE_TTL_SECONDS` | `1800` | Overpass 搜索结果缓存 30 分钟 |
| `LIVE_NEGATIVE_CACHE_TTL_SECONDS` | `300` | 未找到地点/空结果缓存 5 分钟，避免长期缓存暂时性缺失 |
| `OVERPASS_URL` | `https://overpass.openstreetmap.fr/api/interpreter` | 主要 Overpass 实例 |
| `OVERPASS_FALLBACK_URL` | `https://overpass-api.de/api/interpreter` | 主实例暂时性失败时的备用实例 |
| `OPEN_METEO_FORECAST_URL` | `https://api.open-meteo.com/v1/forecast` | 天气预报表 |
| `OPEN_METEO_ARCHIVE_URL` | `https://archive-api.open-meteo.com/v1/archive` | 历史天气再分析 |
| `ROUTING_URL` | `https://routing.openstreetmap.de` | OSRM 兼容路由（步行/驾车） |
| `WIKIPEDIA_URL` / `WIKIPEDIA_FALLBACK_URL` | 中文 / 英文 Wikipedia API | 目的地简介；中文缺失时尝试英文 |

LLM 需要支持工具调用（tool calling），因为 Research 分支会调用景点/餐厅/天气等工具。若所选模型不支持工具调用，调研分支会降级为警告并缺少候选数据，而不是伪造结果。

## 2. 真实数据源与行为

| 数据 | 来源 | 说明 |
|---|---|---|
| 景点、餐厅、地点详情 | OpenStreetMap Overpass API | 按目的地范围查询；优先展示有 `wikidata` 或百科/官网等证据的地点；结果以 `source_name` / `source_url` 指向真实 OSM 对象。名称、地址、`opening_hours` 等来自 OSM 标签；缺失则保持 `None` |
| 目的地地理编码与查询范围 | OpenStreetMap Nominatim | 城市中心坐标与边界框；按 Nominatim 要求节流并缓存 |
| 天气 | Open-Meteo | 今天未来 16 天与最近 7 天走 forecast API；更早日期走 archive API；更远未来不编造 |
| 路线 | OSRM 兼容服务于 `routing.openstreetmap.de` | 支持 `walking`、`driving` 的距离与时长；票价为 `None`（不编造）；`transit` 暂不可用，返回 `available=false` 并说明原因 |
| 目的地简介 | Wikipedia（中文优先，英文回退） | 直接按目的地标题获取导语并返回页面 URL |

数据来源标识：
- `data_origin=provider` 表示来自真实外部服务（OSM/Open-Meteo/Wikipedia/OSRM）。
- 每个地点与天气都保留 `source_name`、`source_url`、`retrieved_at`。
- 真实数据仍然是**众包/开放数据**，不保证完整、最新或官方准确；计划中会提示以官方渠道为准。

### 价格与币种（重要）

- 开放数据通常没有价格/评分。OSM 只有在标签明确给出时才会解析：
  - `fee=no` → 费用 0；
  - `charge` 带明确三位币种代码（如 `JPY`）→ 保留金额与币种。
- 没有价格的地点显示为未知，组装计划时按 0 计入并给出警告；**不会编造或猜测价格**。
- **不做静默汇率换算**：请求币种必须与费用币种一致，否则确定性校验会报错并触发重规划/警告。计划日本行程请使用日元（请求币种 `JPY`），中国行程用 `CNY`。
- 真实模式下不再使用 Mock 固定交通票价表：本地交通费用不估算，仅保留行程中的交通方式与时长，并在计划中提示；路线工具的距离/时长来自真实路由，票价不含。

### 请求与限额

- 时间型数据（天气）使用真实当前日期：预报只覆盖有限窗口；安排很远未来日期时可正常生成行程，但天气会缺失并出现警告。
- Research 默认每个目的地调用一次景点/餐厅搜索：景点默认 8 个候选、餐厅默认 6 个候选；真实模型通常通过 `limit` 调整。
- Overpass 主实例失败会尝试备用实例；Provider 的 GET 请求（包括注入共享 `httpx.AsyncClient` 的 smoke/API 场景）对超时、连接失败、HTTP 429/5xx 执行一次有界重试；Nominatim 也保留一次重试并在两次尝试之间遵守节流间隔。HTTP 4xx 与无效 JSON 不重试。最终失败会变成调研警告，不影响其它分支（部分降级）。错误消息包含上游主机名、异常类型和底层异常摘要（不包含完整 URL/query 参数），便于区分 Nominatim、Overpass、Wikipedia、OSRM 等服务故障。
- Provider 实例内缓存带 TTL：地理编码 24 小时、地点详情 6 小时、Overpass 搜索 30 分钟；空结果/未命中使用更短的 5 分钟 TTL，避免一次暂时性缺失被长期记住。TTL 可通过上表环境变量调整。
- 缓存是进程内存级别：服务重启后清空，多 worker 之间不共享；LiveOpenDataProvider.cache_stats 提供命中、未命中、过期和当前条目数，便于本地诊断，不暴露缓存内容。
- 计划会附带调研质量摘要：候选地点数、目的地覆盖数、价格/开放时间/坐标缺失数，以及已查询路线中的可用数。它是数据完整性统计，不代表地点质量评分，也不会把缺失字段补成估计值。
- Wikipedia 的 User-Agent 必须带可联系 URL/邮箱；默认 User-Agent 仅用于本地自托管演示，公开部署请设置 `LIVE_USER_AGENT`。
- 公开服务有使用政策与限流：Nominatim 已节流，Overpass 结果有本地缓存；请勿高频批量请求。

### 署名与许可

- OpenStreetMap 数据 © OpenStreetMap contributors，ODbL 许可；来源链接为具体对象 URL。
- 天气数据由 Open-Meteo 提供（CC BY 4.0，需遵守其署名与使用条款）。
- 目的地简介来自 Wikipedia，CC BY-SA；来源链接为对应条目。
- 路线由 OpenStreetMap 路由服务 / OSRM 软件提供。使用公开服务时请遵守各服务条款。

## 3. 运行真实模式

```bash
uv sync
# 确保 .env 已设置真实 LLM 和 TOOL_PROVIDER=live
uv run python -m app.cli plan "计划 2026-12-26 到 2026-12-27 去大阪旅行，2人，总预算100000日元，喜欢历史和美食，行程轻松一点，要求：包含本地美食"
```

提示：
- 日期尽量选在真实当前日期附近（预报窗口内）；若选历史日期，会尝试 Open-Meteo 历史归档。
- 外币行程使用当地币种（日本用 `JPY`），否则含已知价格的地点会因币种不一致被确定性校验拒绝。
- 真实 LLM 响应可能比 Mock 慢很多（单次请求几十秒，整趟规划可能需要数分钟），也会产生模型调用费用；某些兼容端点可能偶发 5xx，需要重试或稍后再试。
- 真实模式下 Research 的工具调用可能较多；系统会按 prompt 尽量避免重复调用，但实际步数取决于模型。

API 与 UI 不需要改配置，直接读取同一 `.env`：

```bash
uv run uvicorn app.main:app --reload
uv run streamlit run frontend/app.py
```

Docker Compose 也会读取项目根目录 `.env` 中的 `LLM_*`、`TOOL_PROVIDER` 与真实模式超时/重试变量并传入 API 容器（不要在构建镜像时写入凭据）：

```bash
docker compose up --build
```

评估命令仍固定 Mock，不受真实模式配置影响：

```bash
uv run python -m eval.runner
```

## 4. 如何验证真实数据确实生效

1. CLI 输出中的 `sources` / 数据来源项应显示：
   - `OpenStreetMap (Overpass API)` 与 `https://www.openstreetmap.org/...`；
   - `Open-Meteo forecast API` 或 `Open-Meteo historical archive API` 与真实 API URL；
   - `Wikipedia (Chinese/English)` 与条目 URL。
2. 计划中的 `Place` 数据应带有真实坐标、地址/开放时间（若 OSM 有）与 `data_origin=provider`。
3. 在日志中可见对真实服务的 HTTP 请求（`httpx`），以及工具调用成功/重试记录。
4. 可单独运行 `LiveOpenDataProvider` 单元测试（用 HTTP Mock，不访问网络）：

```bash
uv run pytest tests/unit/test_live_provider.py
```

真实服务的冒烟测试需要网络，不放入 pytest。仓库提供独立验收脚本，固定使用 Live Provider（即使本地 .env 将 TOOL_PROVIDER 设为 mock，也不会切换到 Mock）：

```bash
# 默认检查大阪、京都的景点、餐厅、明日天气、Wikipedia 简介和可选步行路线
uv run python -m scripts.live_smoke

# 指定城市；可关闭路线请求以减少公共服务调用
uv run python -m scripts.live_smoke --destinations Singapore
uv run python -m scripts.live_smoke --destinations Osaka,Kyoto --no-routes
```

脚本会在 `eval/reports/live-smoke/` 写入带时间戳的 JSON 与 Markdown 报告，记录各城市四类数据的返回数量、路线可用情况、真实来源、缓存计数、价格/开放时间/坐标缺失率与重复地点率。退出码：`0` 表示四类核心数据在所有城市均有返回且无请求异常；`1` 表示完全没有取得任何核心数据；`2` 表示部分成功，需检查报告中的 warning/error。空结果或单一数据源缺失不会被当成合成数据补齐。

该脚本验证的是外部数据源连通性与字段完整性，不代表内容已被官方核实。真实 LLM 的完整工作流仍需配置支持 tool calling 的模型，再按本节 CLI 示例执行；这一步可能产生模型费用，不属于自动 CI。

## 5. 已知限制

- 开放数据缺少统一的价格、评分、游玩时长；真实模式下预算功能只在数据提供价格时有意义。
- 无汇率换算与服务商票价接口；交通成本在真实模式下不计入总费用。
- `transit` 真实路由未接入；仅支持步行与驾车。需要公共交通路线时需另行接入专用服务。
- 天气超过 Open-Meteo 预报窗口（约 16 天）时不会编造，只返回缺失警告。
- Wikipedia 仅使用标题匹配，非标准地名或简称可能找不到简介。
- 公开服务可能限流/宕机，结果可能比 Mock 慢或部分降级；生产使用建议自建 Nominatim/Overpass/OSRM 或改用有 SLA 的服务。
- 真实 LLM 的工具调用行为、质量和成本无法像 Mock 一样确定；自动评估报告仅覆盖 Mock 模式。
