from __future__ import annotations

import json
from pathlib import Path

from eval.runner import load_dataset, render_markdown, run_dataset, write_reports

ROOT = Path(__file__).resolve().parents[2]
DATASET = ROOT / "eval" / "datasets" / "requests.json"


async def test_full_mock_evaluation_dataset_meets_expectations(tmp_path):
    results = await run_dataset(DATASET)
    assert results["config"]["mode"] == "mock"
    assert results["config"]["llm_provider"] == "mock"
    assert results["config"]["tool_provider"] == "mock"
    assert results["dataset"]["executed_cases"] == 10
    failures = [
        f"{case['id']}: {case['failures']}"
        for case in results["cases"]
        if not case["success"]
    ]
    assert not failures, "Evaluation cases failed:\\n" + "\\n".join(failures)
    assert results["metrics"]["task_completion_rate"] == 1.0
    assert results["metrics"]["constraint_satisfaction_rate"] == 0.8
    assert results["metrics"]["budget_violation_rate"] == 0.1
    assert results["metrics"]["schedule_conflict_rate"] == 0.1
    assert results["metrics"]["replanning_success_rate"] == 0.5
    assert results["metrics"]["tool_success_rate"] > 0.9
    by_id = {case["id"]: case for case in results["cases"]}
    assert by_id["missing_fields_clarify_resume"]["clarification_first"] is True
    assert by_id["provider_timeout_partial_failure"]["tool_failure_observed"] is True
    assert by_id["conflicting_constraints_retry_limit"]["budget_violation"] is True
    assert by_id["planner_conflict_retry_limit"]["schedule_conflict"] is True
    assert by_id["planner_conflict_retry_limit"]["replan_count"] == 2
    assert by_id["reviewer_triggered_replanning"]["plan_version"] >= 2
    assert by_id["user_edit_after_plan"]["preserve_fields_ok"] is True
    assert by_id["user_edit_after_plan"]["plan_version"] >= 2

    json_path, md_path = write_reports(results, tmp_path / "reports")
    assert json_path.exists() and md_path.exists()
    data = json.loads(json_path.read_text(encoding="utf-8"))
    assert data["metrics"]["task_completion_rate"] == 1.0
    markdown = md_path.read_text(encoding="utf-8")
    assert "TripMate Evaluation Report" in markdown
    assert "Mock" in markdown and "budget_violation_rate" in markdown
    assert "standard_single_city" in markdown
    assert "Expectation failures" in markdown
    assert "trip_dummy" not in markdown
    assert render_markdown(results).startswith("# TripMate Evaluation Report")


async def test_evaluation_limit_and_case_filter():
    dataset = load_dataset(DATASET)
    first_id = dataset["cases"][0]["id"]
    results = await run_dataset(DATASET, limit=2)
    assert results["dataset"]["executed_cases"] == 2
    assert [case["id"] for case in results["cases"]] == [dataset["cases"][0]["id"], dataset["cases"][1]["id"]]
    single = await run_dataset(DATASET, case_ids=[first_id])
    assert [case["id"] for case in single["cases"]] == [first_id]
    assert single["dataset"]["total_cases"] == len(dataset["cases"])
