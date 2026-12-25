"""Pure routing functions for conditional edges (unit-testable)."""

from __future__ import annotations

from app.harness.budget_manager import replanning_allowed
from app.orchestration.state import TravelState


def route_after_parse(state: TravelState) -> str:
    """Route after requirement parsing."""
    if state.get("travel_request"):
        return "research_start"
    if state.get("error"):
        return "finalize_with_warnings"
    return "clarify"


def route_after_plan(state: TravelState) -> str:
    """Only validate a successfully generated plan; report planning failures explicitly."""
    if state.get("plan_error") or not state.get("plan"):
        return "finalize_with_warnings"
    return "deterministic_validate"


def route_after_review(state: TravelState, max_replanning_attempts: int) -> str:
    """Pass -> finalize. Fail with retry budget -> revise. Fail without budget -> finalize with warnings."""
    review = state.get("combined_review") or {}
    if not review:
        return "finalize_with_warnings"
    if review.get("passed"):
        return "finalize"
    attempts_used = int(state.get("replan_count") or 0)
    if replanning_allowed(attempts_used, max_replanning_attempts):
        return "revision_feedback"
    return "finalize_with_warnings"
