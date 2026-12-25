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


def route_after_review(
    state: TravelState,
    max_replanning_attempts: int,
    *,
    require_confirmation: bool = False,
) -> str:
    """Pass -> finalize (or confirmation). Fail with retry budget -> revise, else finalize with warnings."""
    review = state.get("combined_review") or {}
    if not review:
        return "finalize_with_warnings"
    if review.get("passed"):
        if require_confirmation and state.get("confirm_decision") != "approved":
            return "confirm_plan"
        return "finalize"
    attempts_used = int(state.get("replan_count") or 0)
    if replanning_allowed(attempts_used, max_replanning_attempts):
        return "revision_feedback"
    return "finalize_with_warnings"


def route_after_confirm(state: TravelState, max_replanning_attempts: int) -> str:
    """Approved -> finalize. Rejected -> revise while budget remains, else finalize with warnings."""
    if state.get("confirm_decision") == "approved":
        return "finalize"
    return route_after_review(state, max_replanning_attempts, require_confirmation=False)


def route_after_clarify(state: TravelState) -> str:
    """After a clarification answer: continue research, loop for more info, report failure, or end."""
    if state.get("travel_request"):
        return "research_start"
    if state.get("error"):
        return "finalize_with_warnings"
    if state.get("status") == "awaiting_clarification":
        return "end"
    return "clarify"
