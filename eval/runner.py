"""Run the TripMate evaluation dataset in deterministic Mock mode.

Usage:
    uv run python -m eval.runner
    uv run python -m eval.runner --dataset eval/datasets/requests.json --output-dir eval/reports

All LLM and travel-data providers are deterministic mocks; no credentials or
network access are required. Results are written to JSON + Markdown reports.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import platform
import sys
import time
from datetime import date, datetime, time as dt_time, timezone
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any

from app.agents.planner import PlanResult
from app.bootstrap import build_agent_suite, build_core, build_workflow_dependencies
from app.core.config import Settings
from app.core.exceptions import ProviderTimeoutError
from app.models.itinerary import PlanReviewStatus, TravelPlan
from app.models.review import IssueCategory, IssueSeverity, ReviewResult
from app.models.travel import TravelRequest
from app.orchestration.graph import build_travel_graph
from app.orchestration.runner import WorkflowRunner
from app.services.faults import FaultInjectingProvider
from app.services.providers import MockTravelProvider
from app.services.requirements import apply_user_edit
from app.services.validation import validate_plan
from app.storage.checkpoint import create_checkpointer
from eval.metrics import METRIC_DEFINITIONS, compute_metrics

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATASET = ROOT / "eval" / "datasets" / "requests.json"
DEFAULT_REPORT_DIR = ROOT / "eval" / "reports"


def evaluation_settings() -> Settings:
    """Explicit deterministic evaluation configuration (independent of local .env)."""
    return Settings(
        app_env="evaluation",
        log_level="WARNING",
        llm_provider="mock",
        tool_provider="mock",
        max_agent_steps=6,
        max_tool_calls=12,
        max_task_duration_seconds=90.0,
        max_replanning_attempts=2,
        tool_timeout_seconds=10.0,
        tool_max_retries=1,
        tool_retry_backoff_seconds=0.0,
        max_context_chars=60000,
        checkpoint_backend="memory",
        require_confirmation=False,
        amap_mcp_enabled=False,
        memory_backend="disabled",
    )


def _norm(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Decimal):
        return format(value.normalize(), "f")
    if isinstance(value, (date, datetime, dt_time)):
        return value.isoformat()
    if isinstance(value, list):
        return [_norm(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _norm(item) for key, item in value.items()}
    return value


def _normalize_value(value: Any) -> Any:
    return _norm(value)


def load_dataset(path: str | Path) -> dict[str, Any]:
    dataset_path = Path(path)
    with dataset_path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict) or not isinstance(data.get("cases"), list):
        raise ValueError("dataset must be a JSON object with a 'cases' list")
    ids: set[str] = set()
    for case in data["cases"]:
        if not isinstance(case, dict) or not case.get("id"):
            raise ValueError("each dataset case needs an 'id'")
        if case["id"] in ids:
            raise ValueError(f"duplicate case id: {case['id']}")
        ids.add(case["id"])
        case_input = case.get("input") or {}
        if ("query" in case_input) == ("request" in case_input):
            raise ValueError(f"case {case['id']} must provide exactly one of input.query/input.request")
    return data


class FlakyEvalPlanner:
    """Synthetic defect injection: return overlapping plans for the first N planner calls."""

    def __init__(self, real, *, invalid_attempts: int = 0) -> None:
        self.real = real
        self.invalid_attempts = invalid_attempts
        self.calls = 0

    async def plan(self, *, plan_version: int = 1, **kwargs):
        self.calls += 1
        result = await self.real.plan(plan_version=plan_version, **kwargs)
        if result.ok and result.plan is not None and self.calls <= self.invalid_attempts:
            broken = result.plan.model_copy(deep=True)
            for day in broken.daily_itineraries:
                if len(day.items) >= 2:
                    day.items[1].start_time = dt_time(9, 30)
                    break
            return PlanResult(ok=True, plan=broken, draft=result.draft, record=result.record)
        return result


def _build_fault_provider(case: dict[str, Any]) -> Any | None:
    faults = case.get("faults") or {}
    timeouts = faults.get("provider_timeouts") or {}
    failures: dict[str, list[Exception]] = {}
    for tool_name, count in timeouts.items():
        if int(count) > 0:
            failures[str(tool_name)] = [
                ProviderTimeoutError(f"evaluation injected transient timeout for {tool_name}")
                for _ in range(int(count))
            ]
    if not failures:
        return None
    return FaultInjectingProvider(MockTravelProvider(), failures)


def _case_failure_result(case: dict[str, Any], error: str, latency_ms: float) -> dict[str, Any]:
    return {
        "id": case.get("id"),
        "name": case.get("name"),
        "category": case.get("category"),
        "description": case.get("description"),
        "input": case.get("input"),
        "status": "error",
        "success": False,
        "failures": [error],
        "plan_present": False,
        "plan_version": 0,
        "replan_count": 0,
        "review_passed": False,
        "review_status": None,
        "budget_violation": False,
        "schedule_conflict": False,
        "constraints_satisfied": False,
        "tool_success_count": 0,
        "tool_call_count": 0,
        "agent_steps": 0,
        "tool_failure_observed": False,
        "clarification_first": False,
        "preserve_fields_ok": False,
        "request_fields_ok": False,
        "requirements_include_ok": False,
        "latency_ms": latency_ms,
    }


async def run_case(case: dict[str, Any], settings: Settings) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        case_input = case.get("input") or {}
        initial_request = (
            TravelRequest.model_validate(case_input["request"])
            if case_input.get("request") is not None
            else None
        )
        query = case_input.get("query")
        faults = case.get("faults") or {}
        provider = _build_fault_provider(case)
        core = build_core(settings, provider=provider, log=False)
        suite = build_agent_suite(core)
        deps = build_workflow_dependencies(core, suite)
        invalid_attempts = int(faults.get("planner_invalid_attempts") or 0)
        if invalid_attempts > 0:
            deps.planner = FlakyEvalPlanner(deps.planner, invalid_attempts=invalid_attempts)
        checkpointer_handle = await create_checkpointer(settings)
        try:
            graph = build_travel_graph(deps, checkpointer=checkpointer_handle.saver)
            runner = WorkflowRunner(
                graph,
                default_require_confirmation=bool(case.get("require_confirmation", False)),
            )
            current_session = str(case["id"])
            current = await runner.start(
                session_id=current_session,
                trip_id=str(case["id"]),
                user_request=query,
                structured_request=initial_request,
                require_confirmation=bool(case.get("require_confirmation", False)),
            )
            first_pending_type = current.pending.type if current.pending is not None else None
            original_request = initial_request
            action_errors: list[str] = []
            base_version = 0

            for index, action in enumerate(case.get("actions") or []):
                kind = action.get("type")
                if kind == "resume":
                    if current.pending is None:
                        action_errors.append(f"action {index}: resume requested but workflow is not paused")
                        break
                    current = await runner.resume(session_id=current_session, answer=action.get("answer"))
                elif kind == "patch":
                    if current.pending is not None:
                        action_errors.append(f"action {index}: patch requested while workflow is paused")
                        break
                    base = TravelRequest.model_validate(current.state.get("travel_request") or {})
                    updated = apply_user_edit(
                        base, updates=action.get("updates"), feedback=action.get("feedback")
                    )
                    plan_data = current.state.get("plan")
                    if isinstance(plan_data, dict) and plan_data.get("plan_version"):
                        base_version = max(base_version, int(plan_data["plan_version"]))
                    current_session = f"{case['id']}-rev{index + 1}"
                    current = await runner.start(
                        session_id=current_session,
                        trip_id=str(case["id"]),
                        structured_request=updated,
                        plan_version_start=base_version,
                        require_confirmation=bool(case.get("require_confirmation", False)),
                    )
                else:
                    action_errors.append(f"action {index}: unknown action type {kind!r}")
                    break
        finally:
            await checkpointer_handle.aclose()

        state = current.state
        status = current.status
        plan = TravelPlan.model_validate(state["plan"]) if state.get("plan") else None
        review = (
            ReviewResult.model_validate(state["combined_review"])
            if state.get("combined_review")
            else None
        )
        request_final = (
            plan.request
            if plan is not None
            else (
                TravelRequest.model_validate(state["travel_request"])
                if state.get("travel_request")
                else None
            )
        )
        if original_request is None and request_final is not None:
            original_request = request_final
        agent_records = state.get("agent_records") or []
        tool_records = state.get("tool_records") or []
        tool_call_count = len(tool_records)
        tool_success_count = sum(1 for record in tool_records if record.get("status") == "success")
        tool_failure_observed = any(record.get("status") != "success" for record in tool_records)
        agent_steps = sum(int(record.get("steps") or 0) for record in agent_records)
        replan_count = int(state.get("replan_count") or 0)
        plan_version = plan.plan_version if plan is not None else 0
        review_passed = (
            plan.review_status in {PlanReviewStatus.PASSED, PlanReviewStatus.PASSED_WITH_WARNINGS}
            if plan is not None
            else False
        )

        budget_violation = False
        schedule_conflict = False
        if plan is not None:
            deterministic = validate_plan(plan, plan.request)
            budget_violation = plan.total_estimated_cost > plan.budget_cap or any(
                issue.severity is IssueSeverity.ERROR and issue.category is IssueCategory.BUDGET
                for issue in [*plan.issues, *deterministic.issues]
            )
            schedule_conflict = any(
                issue.severity is IssueSeverity.ERROR and issue.category is IssueCategory.SCHEDULE
                for issue in [*plan.issues, *deterministic.issues]
            )

        preserve_fields = case.get("preserve_fields") or []
        preserve_fields_ok = True
        if preserve_fields:
            if original_request is None or request_final is None:
                preserve_fields_ok = False
            else:
                for field in preserve_fields:
                    if _normalize_value(getattr(original_request, field, None)) != _normalize_value(
                        getattr(request_final, field, None)
                    ):
                        preserve_fields_ok = False

        expect_fields = case.get("expect_request_fields") or {}
        request_fields_ok = True
        for field, expected in expect_fields.items():
            actual = getattr(request_final, field, None) if request_final is not None else None
            if _normalize_value(actual) != _normalize_value(expected):
                request_fields_ok = False

        required_requirements = case.get("requirements_include") or []
        requirements_include_ok = (
            request_final is not None
            and all(item in request_final.requirements for item in required_requirements)
            if required_requirements
            else True
        )

        constraints_satisfied = (
            plan is not None
            and review_passed
            and not budget_violation
            and not schedule_conflict
            and preserve_fields_ok
            and request_fields_ok
            and requirements_include_ok
        )

        failures: list[str] = []
        expect = case.get("expect") or {}
        if "final_status" in expect and status != expect["final_status"]:
            failures.append(f"expected status {expect['final_status']!r}, got {status!r}")
        if "plan_present" in expect and (plan is not None) != bool(expect["plan_present"]):
            failures.append(f"expected plan_present={expect['plan_present']}, got {plan is not None}")
        if "review_passed" in expect and review_passed != bool(expect["review_passed"]):
            failures.append(f"expected review_passed={expect['review_passed']}, got {review_passed}")
        if expect.get("clarification_first") and first_pending_type != "clarification":
            failures.append("expected initial clarification interrupt")
        if "replan_count" in expect and replan_count != int(expect["replan_count"]):
            failures.append(f"expected replan_count={expect['replan_count']}, got {replan_count}")
        if "min_replan_count" in expect and replan_count < int(expect["min_replan_count"]):
            failures.append(f"expected replan_count>={expect['min_replan_count']}, got {replan_count}")
        if expect.get("replan_triggered") and replan_count < 1:
            failures.append("expected replanning to be triggered")
        if "min_plan_version" in expect and plan_version < int(expect["min_plan_version"]):
            failures.append(f"expected plan_version>={expect['min_plan_version']}, got {plan_version}")
        if expect.get("tool_failure_observed") and not tool_failure_observed:
            failures.append("expected at least one failed tool execution")
        if "budget_violation" in expect and budget_violation != bool(expect["budget_violation"]):
            failures.append(f"expected budget_violation={expect['budget_violation']}, got {budget_violation}")
        if "schedule_conflict" in expect and schedule_conflict != bool(expect["schedule_conflict"]):
            failures.append(f"expected schedule_conflict={expect['schedule_conflict']}, got {schedule_conflict}")
        if preserve_fields and not preserve_fields_ok:
            failures.append("untouched request constraints were not preserved")
        if expect_fields and not request_fields_ok:
            failures.append("final request fields did not match expectations")
        if required_requirements and not requirements_include_ok:
            failures.append("expected requirements were not present on the final request")
        failures.extend(action_errors)
        if status == "failed" and state.get("error"):
            failures.append(f"workflow error: {state['error']}")

        latency_ms = round((time.perf_counter() - started) * 1000, 1)
        return {
            "id": case["id"],
            "name": case.get("name"),
            "category": case.get("category"),
            "description": case.get("description"),
            "input": case_input,
            "status": status,
            "success": not failures,
            "failures": failures,
            "plan_present": plan is not None,
            "plan_version": plan_version,
            "replan_count": replan_count,
            "review_passed": review_passed,
            "review_status": plan.review_status.value if plan is not None else None,
            "budget_violation": budget_violation,
            "schedule_conflict": schedule_conflict,
            "constraints_satisfied": constraints_satisfied,
            "plan_total_cost": str(plan.total_estimated_cost) if plan is not None else None,
            "budget_cap": str(plan.budget_cap) if plan is not None else None,
            "currency": plan.currency if plan is not None else None,
            "tool_success_count": tool_success_count,
            "tool_call_count": tool_call_count,
            "tool_failure_observed": tool_failure_observed,
            "clarification_first": first_pending_type == "clarification",
            "agent_steps": agent_steps,
            "preserve_fields_ok": preserve_fields_ok,
            "request_fields_ok": request_fields_ok,
            "requirements_include_ok": requirements_include_ok,
            "latency_ms": latency_ms,
            "review_summary": review.summary if review is not None else None,
            "error": state.get("error"),
        }
    except Exception as exc:  # a case failure must not abort the whole evaluation
        latency_ms = round((time.perf_counter() - started) * 1000, 1)
        return _case_failure_result(case, f"{type(exc).__name__}: {str(exc)[:300]}", latency_ms)


async def run_dataset(
    dataset_path: str | Path,
    *,
    limit: int | None = None,
    case_ids: list[str] | None = None,
) -> dict[str, Any]:
    dataset = load_dataset(dataset_path)
    settings = evaluation_settings()
    cases = list(dataset["cases"])
    if case_ids:
        wanted = set(case_ids)
        cases = [case for case in cases if case["id"] in wanted]
    if limit is not None:
        cases = cases[: max(0, int(limit))]
    results = [await run_case(case, settings) for case in cases]
    metrics = compute_metrics(results)
    return {
        "dataset": {
            "version": dataset.get("version"),
            "description": dataset.get("description"),
            "path": str(Path(dataset_path)),
            "total_cases": len(dataset["cases"]),
            "executed_cases": len(results),
        },
        "config": {
            "mode": "mock",
            "llm_provider": settings.llm_provider,
            "llm_model": settings.llm_model_name,
            "tool_provider": settings.tool_provider,
            "max_agent_steps": settings.max_agent_steps,
            "max_tool_calls": settings.max_tool_calls,
            "max_replanning_attempts": settings.max_replanning_attempts,
            "tool_max_retries": settings.tool_max_retries,
        },
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
        },
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "metrics": metrics,
        "metric_definitions": METRIC_DEFINITIONS,
        "cases": results,
    }


def _fmt_rate(value: float | None) -> str:
    if value is None:
        return "N/A"
    return f"{value:.4f} ({value * 100:.1f}%)"


def render_markdown(results: dict[str, Any]) -> str:
    dataset = results.get("dataset") or {}
    config = results.get("config") or {}
    metrics = results.get("metrics") or {}
    cases = results.get("cases") or []
    lines: list[str] = []
    lines.append("# TripMate Evaluation Report")
    lines.append("")
    lines.append("> Mode: **deterministic Mock** (`llm_provider=mock`, `tool_provider=mock`). "
                 "No live LLM, live travel data, or paid credentials were used.")
    lines.append("")
    lines.append(f"- Dataset version: `{dataset.get('version')}` ({dataset.get('executed_cases')}/"
                 f"{dataset.get('total_cases')} cases executed)")
    lines.append(f"- Dataset path: `{dataset.get('path')}`")
    lines.append(f"- Generated at (UTC): `{results.get('generated_at')}`")
    lines.append(f"- Limits: max_agent_steps={config.get('max_agent_steps')}, "
                 f"max_tool_calls={config.get('max_tool_calls')}, "
                 f"max_replanning_attempts={config.get('max_replanning_attempts')}, "
                 f"tool_max_retries={config.get('tool_max_retries')}")
    lines.append("")
    lines.append("## Aggregate metrics")
    lines.append("")
    lines.append("| Metric | Value | Definition |")
    lines.append("|---|---|---|")
    definitions = results.get("metric_definitions") or METRIC_DEFINITIONS
    for name, definition in definitions.items():
        value = metrics.get(name)
        if name == "average_execution_steps":
            rendered = f"{value:.2f}" if isinstance(value, (int, float)) else "N/A"
        elif name == "average_latency_ms":
            rendered = f"{value:.1f} ms" if isinstance(value, (int, float)) else "N/A"
        else:
            rendered = _fmt_rate(value)
        lines.append(f"| `{name}` | {rendered} | {definition} |")
    lines.append("")
    lines.append("## Case results")
    lines.append("")
    lines.append("| Case | Category | Final status | Expectation met | Plan | Review | Budget violation | Schedule conflict | Replans | Plan version | Tool success | Latency |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for case in cases:
        tool_text = f"{case.get('tool_success_count')}/{case.get('tool_call_count')}"
        lines.append(
            "| {id} | {category} | {status} | {success} | {plan} | {review} | {budget} | {schedule} | "
            "{replans} | {version} | {tools} | {latency} ms |".format(
                id=case.get("id"),
                category=case.get("category") or "—",
                status=case.get("status"),
                success="yes" if case.get("success") else "NO",
                plan="yes" if case.get("plan_present") else "no",
                review=case.get("review_status") or "—",
                budget="yes" if case.get("budget_violation") else "no",
                schedule="yes" if case.get("schedule_conflict") else "no",
                replans=case.get("replan_count"),
                version=case.get("plan_version"),
                tools=tool_text,
                latency=case.get("latency_ms"),
            )
        )
    failures = [(case.get("id"), case.get("failures")) for case in cases if case.get("failures")]
    lines.append("")
    lines.append("## Expectation failures")
    lines.append("")
    if failures:
        for case_id, reasons in failures:
            lines.append(f"- `{case_id}`: " + "; ".join(str(reason) for reason in reasons or []))
    else:
        lines.append("None. Every case matched its dataset expectation.")
    lines.append("")
    lines.append("## How to read these results")
    lines.append("")
    lines.append("- All data and LLM output come from deterministic mocks; these numbers validate workflow, "
                 "governance, validation, persistence-related behaviour and fault handling, **not** real-world "
                 "travel-fact accuracy or open-ended LLM quality.")
    lines.append("- `task_completion_rate` checks whether the observed outcome matches each case's expectation "
                 "(including expected clarification, bounded unresolved warnings, or synthetic fault degradation).")
    lines.append("- Budget and schedule metrics are computed deterministically from final plans. "
                 "`conflicting_constraints_retry_limit` intentionally ends with unresolved budget errors after "
                 "the bounded retry limit; `planner_conflict_retry_limit` uses synthetic planner defect injection.")
    lines.append("- Provider timeout and planner-defect cases use explicit fault injection; they are labelled in "
                 "the dataset and are not live provider failures.")
    lines.append("- Latency is machine-dependent and varies between runs; all other metrics are deterministic in "
                 "Mock mode.")
    lines.append("")
    return "\n".join(lines)


def write_reports(results: dict[str, Any], output_dir: str | Path) -> tuple[Path, Path]:
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    json_path = output / "results.json"
    md_path = output / "summary.md"
    json_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(render_markdown(results), encoding="utf-8")
    return json_path, md_path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the TripMate evaluation dataset in deterministic Mock mode")
    parser.add_argument("--dataset", default=str(DEFAULT_DATASET), help="Path to dataset JSON")
    parser.add_argument("--output-dir", default=str(DEFAULT_REPORT_DIR), help="Directory for results.json / summary.md")
    parser.add_argument("--limit", type=int, default=None, help="Run only the first N cases")
    parser.add_argument("--case", action="append", dest="case_ids", help="Run only the specified case id (repeatable)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    results = asyncio.run(
        run_dataset(args.dataset, limit=args.limit, case_ids=args.case_ids)
    )
    json_path, md_path = write_reports(results, args.output_dir)
    print(f"Executed {results['dataset']['executed_cases']} case(s) in Mock mode")
    print("Metrics:")
    for name, value in results["metrics"].items():
        print(f"  {name}: {value}")
    print(f"JSON report: {json_path}")
    print(f"Markdown report: {md_path}")
    failed = [case["id"] for case in results["cases"] if not case.get("success")]
    if failed:
        print("Cases with unmet expectations: " + ", ".join(failed))
        return 1
    print("All dataset expectations met.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
