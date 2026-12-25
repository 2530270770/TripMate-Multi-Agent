"""Deterministic evaluation metrics computed from per-case results."""

from __future__ import annotations

from typing import Any

METRIC_DEFINITIONS: dict[str, str] = {
    "task_completion_rate": "Cases whose observed outcome matches the dataset expectation / all cases.",
    "constraint_satisfaction_rate": "Final plans with no review error, no budget/schedule violation, and preserved expected constraints / cases with a final plan.",
    "budget_violation_rate": "Final plans with a budget error or total above the budget cap / cases with a final plan.",
    "schedule_conflict_rate": "Final plans with a schedule error (overlap/time validity) / cases with a final plan.",
    "tool_success_rate": "Successful tool execution records / all tool execution records (record-level, not attempt-level).",
    "replanning_success_rate": "Cases that entered replanning and ended with a passing final review / cases that entered replanning.",
    "average_execution_steps": "Average total agent steps (sum of agent execution record steps) per case.",
    "average_latency_ms": "Average wall-clock time per case in milliseconds (includes per-case graph construction).",
}


def _rate(numerator: int | float, denominator: int | float) -> float | None:
    if not denominator:
        return None
    return round(float(numerator) / float(denominator), 4)


def compute_metrics(cases: list[dict[str, Any]]) -> dict[str, Any]:
    total_cases = len(cases)
    plans = [case for case in cases if case.get("plan_present")]
    replanned = [case for case in cases if int(case.get("replan_count") or 0) > 0]
    tool_calls = sum(int(case.get("tool_call_count") or 0) for case in cases)
    tool_successes = sum(int(case.get("tool_success_count") or 0) for case in cases)
    total_steps = sum(int(case.get("agent_steps") or 0) for case in cases)
    total_latency = sum(float(case.get("latency_ms") or 0.0) for case in cases)
    return {
        "task_completion_rate": _rate(sum(1 for case in cases if case.get("success")), total_cases),
        "constraint_satisfaction_rate": _rate(
            sum(1 for case in plans if case.get("constraints_satisfied")), len(plans)
        ),
        "budget_violation_rate": _rate(
            sum(1 for case in plans if case.get("budget_violation")), len(plans)
        ),
        "schedule_conflict_rate": _rate(
            sum(1 for case in plans if case.get("schedule_conflict")), len(plans)
        ),
        "tool_success_rate": _rate(tool_successes, tool_calls),
        "replanning_success_rate": _rate(
            sum(1 for case in replanned if case.get("review_passed")), len(replanned)
        ),
        "average_execution_steps": round(total_steps / total_cases, 2) if total_cases else 0.0,
        "average_latency_ms": round(total_latency / total_cases, 1) if total_cases else 0.0,
    }


__all__ = ["METRIC_DEFINITIONS", "compute_metrics"]
