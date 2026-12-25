from __future__ import annotations

import json
from pathlib import Path

import pytest

from eval.metrics import METRIC_DEFINITIONS, compute_metrics
from eval.runner import _norm, load_dataset

ROOT = Path(__file__).resolve().parents[2]


def case(**overrides):
    base = {
        "success": True,
        "plan_present": True,
        "constraints_satisfied": True,
        "budget_violation": False,
        "schedule_conflict": False,
        "tool_success_count": 2,
        "tool_call_count": 2,
        "replan_count": 0,
        "review_passed": True,
        "agent_steps": 4,
        "latency_ms": 10.0,
    }
    base.update(overrides)
    return base


def test_compute_metrics_rates_and_averages():
    cases = [
        case(),
        case(
            success=False,
            constraints_satisfied=False,
            budget_violation=True,
            tool_success_count=1,
            replan_count=2,
            review_passed=False,
            agent_steps=8,
            latency_ms=30.0,
        ),
        case(replan_count=1, review_passed=True, tool_call_count=0, tool_success_count=0),
    ]
    metrics = compute_metrics(cases)
    assert metrics["task_completion_rate"] == pytest.approx(2 / 3, abs=1e-4)
    assert metrics["constraint_satisfaction_rate"] == pytest.approx(2 / 3, abs=1e-4)
    assert metrics["budget_violation_rate"] == pytest.approx(1 / 3, abs=1e-4)
    assert metrics["schedule_conflict_rate"] == 0.0
    assert metrics["tool_success_rate"] == pytest.approx(3 / 4, abs=1e-4)
    assert metrics["replanning_success_rate"] == pytest.approx(0.5, abs=1e-4)
    assert metrics["average_execution_steps"] == pytest.approx((4 + 8 + 4) / 3, abs=0.01)
    assert metrics["average_latency_ms"] == pytest.approx((10 + 30 + 10) / 3, abs=0.1)
    assert set(metrics) == set(METRIC_DEFINITIONS)


def test_compute_metrics_handles_empty_and_no_tools():
    metrics = compute_metrics([])
    assert metrics["task_completion_rate"] is None
    assert metrics["budget_violation_rate"] is None
    assert metrics["tool_success_rate"] is None
    assert metrics["average_execution_steps"] == 0.0
    no_tools = compute_metrics([case(tool_call_count=0, tool_success_count=0)])
    assert no_tools["tool_success_rate"] is None


def test_norm_handles_decimal_dates_enums_and_lists():
    from datetime import date
    from decimal import Decimal
    from enum import Enum

    class Color(str, Enum):
        RED = "red"

    assert _norm(Decimal("7000.00")) == "7000"
    assert _norm(date(2026, 5, 1)) == "2026-05-01"
    assert _norm(Color.RED) == "red"
    assert _norm([Decimal("1.50"), date(2026, 1, 2)]) == ["1.5", "2026-01-02"]


def test_repository_dataset_is_complete_and_valid():
    dataset = load_dataset(ROOT / "eval" / "datasets" / "requests.json")
    assert dataset["version"] == "1.0"
    ids = {case["id"] for case in dataset["cases"]}
    assert ids == {
        "standard_single_city",
        "multi_city_osaka_kyoto",
        "tight_budget_replan",
        "missing_fields_clarify_resume",
        "dense_intensive_schedule",
        "conflicting_constraints_retry_limit",
        "provider_timeout_partial_failure",
        "planner_conflict_retry_limit",
        "reviewer_triggered_replanning",
        "user_edit_after_plan",
    }
    categories = {case["category"] for case in dataset["cases"]}
    assert {
        "standard",
        "multi_city",
        "tight_budget",
        "missing_fields",
        "dense_schedule",
        "conflicting_constraints",
        "provider_failure",
        "replanning",
        "user_edit",
    } <= categories


def test_load_dataset_rejects_invalid_inputs(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"version": "x", "cases": [{"id": "c1", "input": {}}]}), encoding="utf-8")
    with pytest.raises(ValueError):
        load_dataset(bad)
    duplicate = tmp_path / "dup.json"
    duplicate.write_text(
        json.dumps(
            {
                "cases": [
                    {"id": "c1", "input": {"query": "x"}},
                    {"id": "c1", "input": {"query": "y"}},
                ]
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        load_dataset(duplicate)
    assert load_dataset(ROOT / "eval" / "datasets" / "requests.json")["cases"]
