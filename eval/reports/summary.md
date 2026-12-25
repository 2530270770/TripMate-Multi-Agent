# TripMate Evaluation Report

> Mode: **deterministic Mock** (`llm_provider=mock`, `tool_provider=mock`). No live LLM, live travel data, or paid credentials were used.

- Dataset version: `1.0` (10/10 cases executed)
- Dataset path: `D:\desktop\agent-projects\trip-agent\eval\datasets\requests.json`
- Generated at (UTC): `2026-12-25T06:23:30.671414+00:00`
- Limits: max_agent_steps=6, max_tool_calls=12, max_replanning_attempts=2, tool_max_retries=1

## Aggregate metrics

| Metric | Value | Definition |
|---|---|---|
| `task_completion_rate` | 1.0000 (100.0%) | Cases whose observed outcome matches the dataset expectation / all cases. |
| `constraint_satisfaction_rate` | 0.8000 (80.0%) | Final plans with no review error, no budget/schedule violation, and preserved expected constraints / cases with a final plan. |
| `budget_violation_rate` | 0.1000 (10.0%) | Final plans with a budget error or total above the budget cap / cases with a final plan. |
| `schedule_conflict_rate` | 0.1000 (10.0%) | Final plans with a schedule error (overlap/time validity) / cases with a final plan. |
| `tool_success_rate` | 0.9792 (97.9%) | Successful tool execution records / all tool execution records (record-level, not attempt-level). |
| `replanning_success_rate` | 0.5000 (50.0%) | Cases that entered replanning and ended with a passing final review / cases that entered replanning. |
| `average_execution_steps` | 9.40 | Average total agent steps (sum of agent execution record steps) per case. |
| `average_latency_ms` | 45.0 ms | Average wall-clock time per case in milliseconds (includes per-case graph construction). |

## Case results

| Case | Category | Final status | Expectation met | Plan | Review | Budget violation | Schedule conflict | Replans | Plan version | Tool success | Latency |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| standard_single_city | standard | completed | yes | yes | passed | no | no | 0 | 1 | 4/4 | 43.3 ms |
| multi_city_osaka_kyoto | multi_city | completed | yes | yes | passed | no | no | 0 | 1 | 8/8 | 36.9 ms |
| tight_budget_replan | tight_budget | completed | yes | yes | passed | no | no | 1 | 2 | 4/4 | 37.4 ms |
| missing_fields_clarify_resume | missing_fields | completed | yes | yes | passed_with_warnings | no | no | 0 | 1 | 4/4 | 47.1 ms |
| dense_intensive_schedule | dense_schedule | completed | yes | yes | passed_with_warnings | no | no | 0 | 1 | 4/4 | 38.0 ms |
| conflicting_constraints_retry_limit | conflicting_constraints | completed | yes | yes | unresolved_issues | yes | no | 2 | 3 | 8/8 | 52.6 ms |
| provider_timeout_partial_failure | provider_failure | completed | yes | yes | passed_with_warnings | no | no | 0 | 1 | 3/4 | 43.9 ms |
| planner_conflict_retry_limit | replanning_limit | completed | yes | yes | unresolved_issues | no | yes | 2 | 3 | 4/4 | 59.3 ms |
| reviewer_triggered_replanning | replanning | completed | yes | yes | passed | no | no | 1 | 2 | 4/4 | 44.5 ms |
| user_edit_after_plan | user_edit | completed | yes | yes | passed | no | no | 0 | 2 | 4/4 | 47.2 ms |

## Expectation failures

None. Every case matched its dataset expectation.

## How to read these results

- All data and LLM output come from deterministic mocks; these numbers validate workflow, governance, validation, persistence-related behaviour and fault handling, **not** real-world travel-fact accuracy or open-ended LLM quality.
- `task_completion_rate` checks whether the observed outcome matches each case's expectation (including expected clarification, bounded unresolved warnings, or synthetic fault degradation).
- Budget and schedule metrics are computed deterministically from final plans. `conflicting_constraints_retry_limit` intentionally ends with unresolved budget errors after the bounded retry limit; `planner_conflict_retry_limit` uses synthetic planner defect injection.
- Provider timeout and planner-defect cases use explicit fault injection; they are labelled in the dataset and are not live provider failures.
- Latency is machine-dependent and varies between runs; all other metrics are deterministic in Mock mode.
