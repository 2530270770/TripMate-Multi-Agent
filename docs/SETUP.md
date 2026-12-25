# TripMate 环境与运行说明

## 前置条件

- Python 3.11+（仓库固定 `.python-version` 为 3.12）
- [uv](https://docs.astral.sh/uv/)
- 无需任何付费 API Key（默认 Mock 模式）

## 安装

```bash
uv sync
```

## 配置

复制 `.env.example` 为 `.env` 并按需修改。默认值即可离线运行：

- `LLM_PROVIDER=mock`：确定性 Mock LLM；`openai` 需要 `LLM_MODEL` 与 `LLM_API_KEY`（或 `OPENAI_API_KEY`）。
- `TOOL_PROVIDER=mock`：当前唯一实现的旅行数据提供方（合成 Mock 数据）。
- 执行限制：`MAX_AGENT_STEPS`、`MAX_TOOL_CALLS`、`MAX_TASK_DURATION_SECONDS`、`MAX_REPLANNING_ATTEMPTS`、`TOOL_TIMEOUT_SECONDS`、`TOOL_MAX_RETRIES`。
- `DATABASE_PATH`、`CHECKPOINT_BACKEND`、`REQUIRE_CONFIRMATION`（M4/M5 使用）。

## 本地 CLI（M1）

```bash
uv run python -m app.cli demo
uv run python -m app.cli plan "2026-05-01 到 2026-05-03 去大阪和京都旅行，2人，人均预算8000元，喜欢动漫、美食、自然和历史，行程轻松一点，要求：不要安排太满"
uv run python -m app.cli plan --interactive "计划去大阪旅行5天，2人，人均预算8000元，喜欢美食"
```

自然语言请求若缺少关键信息（日期、人数、预算金额或预算口径），系统会返回补充问题而不是猜测。

## 测试

```bash
uv run pytest -q
```

测试全部使用 Mock LLM 与 Mock Provider，不访问网络、不需要 API Key。

## Mock 数据声明

Mock 景点/餐厅/天气/路线/目的地资料均为合成演示数据（`data_origin=mock`），不是实时、已核验或官方信息；行程中的交通费用与费用范围提示均为模型估算。真实出行前必须通过官方渠道核验开放时间、价格与交通。
