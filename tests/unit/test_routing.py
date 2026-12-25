from __future__ import annotations

import json

from app.orchestration.routing import (
    route_after_clarify,
    route_after_confirm,
    route_after_parse,
    route_after_plan,
    route_after_review,
)
from app.orchestration.state import make_initial_state


def test_initial_state_is_json_serializable_and_bounded():
    state = make_initial_state(session_id="trip-1", user_request="hello")
    json.dumps(state)
    assert state["status"] == "running"
    assert state["plan_version"] == 0
    assert state["replan_count"] == 0
    assert state["research_branches"] == []
    assert state["agent_records"] == []


def test_route_after_parse():
    assert route_after_parse({"travel_request": {"destinations": ["Osaka"]}}) == "research_start"
    assert route_after_parse({"error": "parse failed", "travel_request": None}) == "finalize_with_warnings"
    assert route_after_parse({"clarification_question": "what dates?", "missing_fields": ["start_date"]}) == "clarify"


def test_route_after_plan():
    assert route_after_plan({"plan": {"x": 1}}) == "deterministic_validate"
    assert route_after_plan({"plan": None}) == "finalize_with_warnings"
    assert route_after_plan({"plan": {"x": 1}, "plan_error": "boom"}) == "finalize_with_warnings"


def test_route_after_review_bounded():
    passed = {"combined_review": {"passed": True}}
    failed = {"combined_review": {"passed": False}, "replan_count": 0}
    exhausted = {"combined_review": {"passed": False}, "replan_count": 2}
    assert route_after_review(passed, 2) == "finalize"
    assert route_after_review(failed, 2) == "revision_feedback"
    assert route_after_review(exhausted, 2) == "finalize_with_warnings"
    assert route_after_review(failed, 0) == "finalize_with_warnings"
    assert route_after_review({"replan_count": 0}, 2) == "finalize_with_warnings"


def test_route_after_review_with_confirmation():
    passed = {"combined_review": {"passed": True}}
    assert route_after_review(passed, 2, require_confirmation=True) == "confirm_plan"
    assert (
        route_after_review({**passed, "confirm_decision": "approved"}, 2, require_confirmation=True)
        == "finalize"
    )
    assert route_after_review(passed, 2, require_confirmation=False) == "finalize"
    # failed plans go to revision regardless of confirmation
    failed = {"combined_review": {"passed": False}, "replan_count": 0}
    assert route_after_review(failed, 2, require_confirmation=True) == "revision_feedback"


def test_route_after_confirm():
    assert route_after_confirm({"confirm_decision": "approved"}, 2) == "finalize"
    rejected = {
        "confirm_decision": "rejected",
        "combined_review": {"passed": False},
        "replan_count": 0,
    }
    assert route_after_confirm(rejected, 2) == "revision_feedback"
    assert route_after_confirm({**rejected, "replan_count": 2}, 2) == "finalize_with_warnings"


def test_route_after_clarify():
    assert route_after_clarify({"travel_request": {"x": 1}}) == "research_start"
    assert route_after_clarify({"error": "bad answer"}) == "finalize_with_warnings"
    assert route_after_clarify({"status": "awaiting_clarification"}) == "end"
    assert route_after_clarify({"status": "running"}) == "clarify"
