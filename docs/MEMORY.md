# 长期用户偏好记忆（Milvus）

TripMate 支持按用户 ID 跨会话保存与召回旅行偏好。偏好由确定性代码从已完成的 `TravelRequest`（以及确认环节的用户反馈）中提取，经 OpenAI 兼容 embedding 接口向量化后写入 Milvus；下一次规划时按 `user_id` 过滤做相似度检索，并把结果注入 Planner 上下文。记忆是可选能力，默认关闭（`MEMORY_BACKEND=disabled`），失败时规划继续但必须显式给出警告。

## 1. 端到端流程

```text
需求解析/澄清完成
        │  user_id 非空且记忆启用
        ▼
UserMemoryService.recall()
        │  build_recall_query(request) → embedding → Milvus search(filter user_id, top_k, COSINE)
        ├── 成功：recalled 列表写入 TravelState.user_memory.recalled
        └── 失败：warning 写入状态与后续计划警告；不召回、不伪造
        ▼
Planner.plan(recalled_preferences=...)
        │  作为 ContextManager.extra.recalled_preferences 注入模型输入
        │  original_constraints / reviewer_feedback 优先级更高
        ▼
工作流 finalize / finalize_with_warnings
        │  UserMemoryService.remember()：确定性提取 → embedding → Milvus upsert
        └── stored_count / warnings 写入 TripRecord.memory
```

记忆不会覆盖当前请求中的日期、预算、人数、目的地或明确要求；Planner 提示词明确要求当前约束与审核反馈优先。记忆只注入 Planner。

## 2. 记住什么

`app/memory/preferences.py` 从已验证的请求字段与用户反馈生成 `MemoryDraft`：

| `memory_type` | 内容示例 | 触发条件 |
|---|---|---|
| `pace` | `用户偏好旅行节奏：轻松（relaxed）` | 自然语言解析时仅当 draft 明确提取；结构化请求按显式字段 |
| `origin` | `用户常用出发地：上海` | 提供出发地 |
| `interest` | `用户兴趣偏好：美食` | 每项兴趣 |
| `requirement` | `用户旅行要求：尽量不折返` | 每条额外要求 |
| `transport` | `用户交通偏好：地铁` | 每项交通偏好 |
| `accommodation` | `用户住宿偏好：民宿` | 每项住宿偏好 |
| `budget_style` | `用户预算口径偏好：人均预算（per_person），常用币种 JPY` | draft 明确提供预算口径/币种 |
| `feedback` | `用户对行程的反馈：希望少走路` | 确认/拒绝环节的用户反馈 |

**不保存**：出发/返回日期、人数、具体预算金额、一次性行程细节。

为避免把解析器默认值误记为偏好，`extract_preferences` 接受解析阶段的 `TravelRequestDraft`：例如用户没有表达节奏时，draft 中 `travel_pace` 为空，就不会写入 `pace`。`requirements` 与各类偏好列表只有用户提供了非空值才会产生条目。

`memory_id = sha256(user_id + "\\n" + memory_type + "\\n" + normalized_content)[:32]`。同一用户重复出现相同偏好时触发 Milvus **upsert**，不产生重复记录；`source_trip_id` 更新为最近一次行程。

## 3. 用户标识

- 记忆按 `user_id` 隔离。格式：1–64 个字符，允许字母/数字/Unicode 字母、`_`、`.`、`@`、`:`、`-`（正则 `^[\w.@:-]{1,64}$`）。非法值由 API 返回 `422 validation_error`。
- 提供位置：
  - API：`POST /api/trips` 请求体的 `user_id`；同一 `user_id` 的不同 trip/线程共享记忆。
  - CLI：`uv run python -m app.cli plan ... --user-id demo-user` / `demo --user-id`（`--single` 不支持）。
  - Streamlit UI：需求表单“更多选项”中的“用户 ID”。
- 不提供 `user_id` 时，不召回也不写入长期记忆，其余流程不变。
- `user_id` 会随 `TripRecord.user_id` 持久化；`/api/memories?user_id=...` 可用于查看已保存偏好。

## 4. Milvus 存储

- 客户端：`pymilvus` 的 `MilvusClient`（在 `app/memory/store.py`）。连接在第一次读写时惰性建立；默认集合 `tripmate_user_memories`，首次使用时按当前 embedding 维度创建。
- 集合字段：

| 字段 | 类型 | 说明 |
|---|---|---|
| `memory_id` | VARCHAR(64)，主键 | 稳定去重键 |
| `user_id` | VARCHAR(128) | 过滤键 |
| `memory_type` | VARCHAR(64) | 偏好类别 |
| `content` | VARCHAR(8192) | 偏好文本（生成时最多 500 字符） |
| `source_trip_id` | VARCHAR(128) | 最近来源 trip |
| `created_at` | INT64 | UTC Unix 秒 |
| `embedding` | FLOAT_VECTOR | 向量（维度由首次 embedding 决定） |

- 索引：`embedding` 上 `AUTOINDEX`，`COSINE`；检索时 `filter = user_id == "..."`，`limit = MEMORY_TOP_K`，相似度低于 `MEMORY_MIN_SCORE` 的结果丢弃。
- 集合创建与检索使用 `consistency_level="Strong"`，保证刚写入的偏好在下一次召回立即可见（已在真实 Milvus 上验证过默认最终一致性会导致“写后搜不到”，因此显式使用 Strong）。
- 若已有集合的向量维度与当前 embedding 返回维度不一致，操作失败并给出说明，不混用不同维度向量；也不会静默删除/重建已有集合。
- 存储层不把向量暴露给 API/UI；列表接口只返回文本与元数据。

## 5. Embedding

`app/memory/embeddings.py` 提供两种都可用于真实运行的 provider（`EMBEDDING_PROVIDER`）：

### `openai`（默认，OpenAI 兼容 HTTP）

调用 `POST {EMBEDDING_API_BASE}/embeddings`，请求体 `{"model": EMBEDDING_MODEL, "input": [...]}`，`Authorization: Bearer EMBEDDING_API_KEY`。`EMBEDDING_API_BASE` 通常是包含 `/v1` 的前缀；若已以 `/embeddings` 结尾则直接使用。`EMBEDDING_API_KEY` / `EMBEDDING_API_BASE` 未设置时分别回退到 `LLM_API_KEY` / `LLM_API_BASE`；`EMBEDDING_MODEL` 必须显式配置。HTTP 429/5xx → 暂时性 Provider 错误；超时 → 超时错误；4xx → 非重试错误。错误不包含响应体或密钥。

### `local`（本地真实开源模型，无需 API Key）

使用 `fastembed`（ONNX Runtime）加载本地开源 embedding 模型，首次使用时自动下载到 `EMBEDDING_CACHE_DIR` 并缓存；后续离线推理，不需要任何 API Key。

- 示例配置：`EMBEDDING_PROVIDER=local`、`EMBEDDING_MODEL=BAAI/bge-small-zh-v1.5`（中文、512 维、约 90MB）、`EMBEDDING_CACHE_DIR=data/fastembed_cache`。
- 其他 fastembed 支持的中文/多语言模型：`jinaai/jina-embeddings-v2-base-zh`（768 维）、`sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`（384 维）、`BAAI/bge-small-zh-v1.5`（512 维，推荐轻量中文）等；以 `fastembed` 实际支持列表为准。
- 模型在首次召回/写入时惰性加载（下载/加载期间该次调用会变慢）；加载/推理失败转为安全 Provider 错误，再由 memory service 转为 warning。ONNX 推理在工作线程中串行执行，避免共享模型并发问题。
- 模型维度由实际向量决定；若 Milvus 已有集合维度与当前模型不一致会显式失败，需要更换集合或模型。

两种 provider 的共同约束：返回向量数量必须与输入一致、维度一致、值为有限数字；否则抛出安全错误，由 service 转为 warning。仓库离线单测使用 fake embedder 做回归，不代表真实验收；真实验收使用上述真实模型（见第 9 节）。

## 6. 配置

| 变量 | 默认 | 说明 |
|---|---|---|
| `MEMORY_BACKEND` | `disabled` | `disabled` 或 `milvus` |
| `MILVUS_URI` | `http://localhost:19530` | Milvus 地址；Zilliz Cloud/自建均可 |
| `MILVUS_TOKEN` | 空 | Zilliz/鉴权 token（可选） |
| `MILVUS_COLLECTION` | `tripmate_user_memories` | 集合名（字母/下划线开头，字母数字下划线） |
| `MEMORY_TOP_K` | `5` | 每次召回的最大条数 |
| `MEMORY_MIN_SCORE` | `0.35` | COSINE 相似度阈值（-1..1；低于阈值丢弃） |
| `MEMORY_MAX_ITEMS_PER_TRIP` | `20` | 单次行程最多写入/更新条数 |
| `EMBEDDING_PROVIDER` | `openai` | `openai`（HTTP 兼容接口）或 `local`（fastembed 本地开源模型，无需 Key） |
| `EMBEDDING_MODEL` | 空 | 启用 `milvus` 时必填 |
| `EMBEDDING_API_BASE` | LLM base 或 `https://api.openai.com/v1` | `openai` provider 的前缀 |
| `EMBEDDING_API_KEY` | LLM key | `openai` provider 的密钥（`local` 不需要） |
| `EMBEDDING_TIMEOUT_SECONDS` | `20` | `openai` provider 的 HTTP 超时 |
| `EMBEDDING_CACHE_DIR` | `data/fastembed_cache` | `local` provider 的模型下载/缓存目录（已 gitignore） |

`MEMORY_BACKEND=milvus` 但缺少 `EMBEDDING_MODEL`，或 `EMBEDDING_PROVIDER=openai` 时缺少密钥，应用/CLI 启动阶段抛出配置错误（明确失败）；Milvus 服务暂时不可用或 embedding 推理/请求失败则不会阻止规划，相关 warning 会出现在 plan.warnings、`TripRecord.memory.warnings`、SSE 事件与日志中。

## 7. 启动 Milvus

仓库提供可选的 standalone Compose：

```bash
docker compose -f docker-compose.yml -f docker-compose.milvus.yml up -d --build
```

然后在项目 `.env` 中设置：

```dotenv
MEMORY_BACKEND=milvus
MILVUS_URI=http://milvus:19530
EMBEDDING_MODEL=你的embedding模型
EMBEDDING_API_BASE=https://你的兼容接口/v1
EMBEDDING_API_KEY=你的密钥
```

或使用本地开源模型（无需 embedding Key；Docker 中模型缓存位于持久化卷 `/data/fastembed_cache`）：

```dotenv
MEMORY_BACKEND=milvus
MILVUS_URI=http://milvus:19530
EMBEDDING_PROVIDER=local
EMBEDDING_MODEL=BAAI/bge-small-zh-v1.5
EMBEDDING_CACHE_DIR=/data/fastembed_cache
```

两个 Compose 文件使用同一项目网络，API 容器默认 `MILVUS_URI=http://milvus:19530`。只用主 Compose 且 `MEMORY_BACKEND=disabled` 时 Milvus 不会启动。宿主机直接运行 CLI/API 时把 `MILVUS_URI` 设为 `http://localhost:19530`。也可以指向 Zilliz Cloud 等任何 Milvus 服务，无需本地 Docker。

## 8. 失败语义、隐私与可观测性

- 召回/写入异常由 `UserMemoryService` 捕获并转为安全 warning；`WorkflowNodes` 还会 defensive catch，保证记忆 bug 不改变规划结果。不会使用 Mock/合成偏好冒充真实记忆。
- embedding 或 Milvus 的错误只记录异常类型与安全消息，不记录偏好原文到日志。
- SSE 事件：`memory_recalled`、`memory_recall_failed`、`memory_updated`、`memory_write_failed`（公开数量/安全 warning，不包含 embedding）。
- `TripRecord.memory`（`TripMemory`）包含 `recalled`（带相似度分数）、`stored_count`、`warnings`；SQLite `trips` 表新增 `user_id` 与 `memory_json` 列，旧数据库在启动时自动 `ALTER TABLE` 迁移。
- `GET /api/memories?user_id=...` 返回 `{"enabled": bool, "items": [...]}`；关闭记忆时 `enabled=false`；Milvus 读取失败返回 `503 memory_store_error`。
- `GET /api/system/status` 返回 `memory.enabled` 与配置的 `memory.backend`（不返回 URI/token）。
- 当前没有删除/编辑单条记忆的 API；如需要可扩展仓储/服务并加审计。数据按用户 ID 隔离，但系统本身不做用户认证——生产部署应把 `user_id` 与已认证身份绑定。

## 9. 测试与验证

```bash
uv run pytest tests/unit/test_memory.py tests/unit/test_milvus_store.py tests/integration/test_memory_workflow.py
```

离线测试覆盖：偏好提取（显式字段、去重、截断）、稳定 ID、user_id 校验、embedding 请求/响应校验与错误映射、本地 `LocalEmbeddings` 惰性加载/推理/错误处理（注入 fake 模型）、Milvus schema/upsert/search filter/维度冲突/异常包装（使用 fake Milvus client）、服务层阈值与失败降级、跨会话召回并注入 Planner 输入、API roundtrip/校验/诊断、旧 SQLite schema 迁移。

真实 Milvus + 本地 BGE 验证记录（本机 Docker，`milvusdb/milvus:v2.6.27` + `milvusdb/minio` + etcd，pymilvus 3.0.7）：

- 模型 `BAAI/bge-small-zh-v1.5`（512 维）首次下载并加载约 28 秒；真实 `UserMemoryService`：首次 recall 为空，写入 6 条，再召回 5 条（相似度 0.5308～0.7004），其他用户召回为空，list 返回 6 条，无 warnings。
- 存储层创建集合、按 `user_id` 过滤的 COSINE 检索、列表、同 ID upsert 覆盖、维度冲突检测均通过；验证后临时集合已删除。

完整应用验证（真实 `deepseek-flash` LLM + `TOOL_PROVIDER=live` + 真实高德 MCP + 本地 BGE embedding + 真实 Milvus + SQLite/FastAPI）：

- 2026-12-28（周一）运行：写入 4 条偏好；第二次同 `user_id` 运行召回 4 条（相似度 0.4902～0.7318）并注入 Planner；Research 三个分支均 `completed`，高德四工具全部成功；由于故宫周一闭馆与固定日期/硬性要求冲突，Reviewer 如实返回 `unresolved_issues`。
- 2026-12-29（周二）运行：首次写入 5 条偏好；`status=completed`、`review_status=passed_with_warnings`、`replan_attempts=0`，行程包含真实 OpenStreetMap 与高德来源地点，未出现任何 `mock` 数据来源。
- 另一轮 2 天真实运行：首次写入 6 条，第二次召回 5 条（相似度 0.5268～0.7220）并触发真实 Reviewer 重规划（`plan_version=2`）。

上述验收均使用真实外部服务；验证后临时 Milvus 集合已删除。真实 LLM 的语义质量不作离线自动评分；本地 embedding 的语义质量受所选开源模型能力限制。
