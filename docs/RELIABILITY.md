# 可靠性与 Human-in-the-loop

## Checkpointer 与线程恢复

- 使用 LangGraph 官方 Checkpointer，而非自研图状态存储：
  - `CHECKPOINT_BACKEND=memory`：`MemorySaver`，进程内有效（默认）。
  - `CHECKPOINT_BACKEND=sqlite`：`AsyncSqliteSaver`，存于 `CHECKPOINT_PATH`（默认 `data/checkpoints.sqlite`），进程重启后仍可恢复中断的工作流。
- `WorkflowRunner`（`app/orchestration/runner.py`）使用 `thread_id = session_id`：
  - `start(session_id=..., user_request=...|structured_request=...)`：创建初始状态并运行。
  - `resume(session_id=..., answer=...)`：确认当前线程确有中断后，以 `Command(resume=answer)` 恢复。
  - `get_pending(session_id)`：读取待处理中断（`PendingInput`）。
- 应用计划存储与工作流 Checkpoint 是不同职责（计划仓储在 M5 实现）；二者不互相替代。

## 缺失信息中断（clarification）

1. `parse_requirements` 节点用 LLM/Mock 解析需求，并由确定性 `check_draft()` 判断缺失字段（日期、人数、预算金额、预算口径等）。
2. 若缺失且存在 Checkpointer，图进入 `clarify` 节点并调用 `interrupt({"type": "clarification", "question": ..., "missing_fields": [...]})`，运行暂停。
3. 用户调用 `resume(answer=...)`：
   - `answer` 为字符串：与原 `user_request` 拼接后重新解析，并与已有草稿合并非空字段；
   - `answer` 为字典：按 `TravelRequestDraft` 字段校验后合并（未知字段或类型错误会导致“补充信息无法解析”并再次询问）；
   - 原 `user_request` 与已确认字段始终保留；仍缺失则图再次暂停询问，不猜测。
4. 需求完整后继续并行调研 → 规划 → 审核。

CLI 示例：

```bash
uv run python -m app.cli plan --interactive "计划去大阪旅行5天，2人，人均预算8000元，喜欢美食"
```

## 计划确认（confirmation）

- 启用方式：`REQUIRE_CONFIRMATION=true`、CLI `--confirm` 或（M5）API 请求体 `require_confirmation=true`。
- 审核通过后进入 `confirm_plan` 节点并暂停，payload 含 `plan_version`、计划摘要、预计审核状态。
- 恢复值：
  - 批准：`true`、`{"approved": true}`、`"确认"`、`"approve"` 等；
  - 拒绝：`{"approved": false, "feedback": "希望...", ...}` 或任意非批准文本（文本作为反馈）。
- 拒绝会生成 `ReviewIssue` 并回到 `revision_feedback` → `plan`；修订后的计划重新经过确定性校验与语义审核，并再次请求确认。达到 `MAX_REPLANNING_ATTEMPTS` 后以 `unresolved_issues` 收尾，问题列表包含未确认原因，不会伪装通过。

CLI 示例：

```bash
uv run python -m app.cli demo --confirm --interactive
```

## 用户编辑与约束保留

`apply_user_edit(base, updates=..., replacement=..., feedback=...)`（`app/services/requirements.py`）：

- `updates`：只修改指定字段，然后对整个 `TravelRequest` 重新校验（例如结束日期早于开始日期、人数为 0 会被拒绝）；未出现在 `updates` 中的原始硬约束（目的地、日期、人数、币种、预算口径、兴趣、交通/住宿偏好、特殊要求）保持不变。
- `replacement`：用户显式提供的完整新请求；不能与 `updates` 同时使用。
- `feedback`：追加到 `requirements`（去重），作为规划与重规划的指令；旧要求不丢失。
- 没有任何变化会抛出 `ValueError`。
- 新计划版本通过 `WorkflowRunner.start(..., plan_version_start=上一版版本)` 继续递增，请求快照保存为新请求。

## 语义审核不可用时的处理

- Reviewer 的结构化模型调用失败、超时、输出校验失败，或语义审核节点抛出异常时，必须生成 `ERROR` 级 `ReviewIssue`；不能仅添加 WARNING 后继续标记审核通过。
- 该错误进入 `combined_review`，驱动 LangGraph 的有界重规划；重试耗尽后以 `review_status=unresolved_issues` 收尾，并在最终响应中保留未解决问题。若最终收尾时整个审核结果缺失，也会生成阻断级问题，而不是创建一个空的通过结果。
- 这表示“审核未完成”，不等于已经证明行程存在事实缺陷；错误级别表示系统不能在缺少必需审核环节时宣称完整通过。

## 失败与重试分类

- 工具：只重试超时与 `TransientProviderError`（如 `ProviderTimeoutError`、`ProviderUnavailableError`）；参数/权限/未知/不可用工具不执行、不重试。
- 模型：只对异常类名属暂时性类别（timeout/rate limit/connection/overloaded 等）的调用有限重试；认证、参数、校验类错误不重试。最终错误只保留安全摘要（异常类型 + 脱敏消息），不泄露原始 provider 细节。
- 工作流：解析失败、规划失败、超过重规划上限分别有明确状态（`failed`、`plan_error`、`unresolved_issues`）与问题列表；错误状态可序列化、可查询。

## 已覆盖的可靠性测试

`tests/integration/test_reliability.py`：

- 澄清中断 → 无效用户编辑被拒绝并再次询问 → 有效编辑恢复完成；
- 文本补充信息恢复；
- 确认批准；
- 确认拒绝 → 有界修订 → 再次确认 → 批准；
- 连续拒绝达到重规划上限后带未解决问题收尾；
- 用户局部编辑后原始约束保留、计划版本递增；
- SQLite Checkpointer 关闭并重开连接后，仍可读取待处理中断并恢复完成；
- 规划失败明确返回 `failed` 与错误摘要。

## 旅行数据与目的地一致性校验

- 当旅行天数不少于目的地数量时，Planner 草稿必须覆盖每个目的地；天数少于目的地数量时，允许先生成 best-effort 草稿，避免在规划阶段直接失败。
- 日程日期必须落在旅行日期范围内；日程城市必须属于请求目的地，地点城市必须与当天城市匹配，不允许把京都地点安排在大阪日程中。
- 同一天不重复安排同一个地点 ID；最终确定性审核会将重复安排标记为警告，并检查每个行程项是否保留对应地点的 `source_refs`。
- 最终审核仍会检查每个请求目的地是否至少有一天日程。天数不足导致目的地未覆盖时，该项属于 ERROR，计划会以 `unresolved_issues` 收尾；best-effort 不等于审核通过。
- 多城市行程会检查相邻城市之间是否有可用的研究路线；缺少路线、时间或同币种费用时，计划明确提示城际交通未核实/未计入预算。即使检索到路线，也会提醒用户出发前确认班次与耗时。


## SSE 断线恢复与慢客户端保护

- 每个 SSE 订阅者使用有界内存队列（默认最多 256 个待发送事件），避免慢客户端导致队列无限增长。
- 工作流事件先写入 SQLite，再广播到内存队列。队列溢出时，内存通知被折叠为 replay marker；SSE 消费端根据最后发送的 `event_id` 从 SQLite 补发缺失事件，再继续实时消费。
- 每个 SSE frame 同时包含标准 `id:` 字段和 JSON payload 中的 `event_id`。客户端重连时可发送 `Last-Event-ID`；也可使用 `after_id` 查询参数，显式查询参数优先。
- 活跃流每 15 秒发送一次注释心跳；客户端应在重连时携带最后成功处理的事件 ID，以获得至少一次投递语义，并按 `event_id` 去重。
- 该事件总线是单进程内存广播；跨进程/多实例广播仍不在当前部署范围内。
