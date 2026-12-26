"""Typed LangGraph workflow state.

State values are JSON-serializable dicts/lists so checkpointer serialization and
API/SSE output stay simple. Nodes convert to Pydantic models at boundaries.
List channels written by parallel branches use reducers.
"""

from __future__ import annotations

from typing import Annotated, Any, TypedDict

from app.models.travel import TravelRequest


def _add(left: list, right: list) -> list:
    return [*left, *right]


ListPatch = Annotated[list[Any], _add]


class TravelState(TypedDict, total=False):
    # Identity / input
    session_id: str
    trip_id: str
    user_id: str | None
    user_request: str | None
    structured_request: dict[str, Any] | None

    # Requirements
    travel_request: dict[str, Any] | None
    draft: dict[str, Any] | None
    missing_fields: list[str]
    clarification_question: str | None
    requirement_warnings: list[str]

    # Research (parallel branches append; merge step writes `research`)
    research_branches: ListPatch
    research: dict[str, Any] | None

    # Execution trace (append-only across parallel branches and revisions)
    agent_records: ListPatch
    tool_records: ListPatch

    # Plan / review
    plan: dict[str, Any] | None
    plan_version: int
    plan_error: str | None
    deterministic_review: dict[str, Any] | None
    semantic_review: dict[str, Any] | None
    combined_review: dict[str, Any] | None
    replan_count: int
    feedback: list[dict[str, Any]]

    # Outcome
    status: str
    error: str | None
    final_response: dict[str, Any] | None

    # Long-term memory recalled for this run / written when the plan finalizes
    user_memory: dict[str, Any] | None

    # Human-in-the-loop controls (M4)
    require_confirmation: bool
    confirm_decision: str | None
    user_feedback: list[str]


def make_initial_state(
    *,
    session_id: str,
    trip_id: str | None = None,
    user_id: str | None = None,
    user_request: str | None = None,
    structured_request: TravelRequest | dict[str, Any] | None = None,
    require_confirmation: bool | None = None,
) -> dict[str, Any]:
    if hasattr(structured_request, "model_dump"):
        structured = structured_request.model_dump(mode="json")
    elif isinstance(structured_request, dict):
        structured = structured_request
    else:
        structured = None
    return {
        "session_id": session_id,
        "trip_id": trip_id or session_id,
        "user_id": user_id,
        "user_request": user_request,
        "structured_request": structured,
        "travel_request": None,
        "draft": None,
        "missing_fields": [],
        "clarification_question": None,
        "requirement_warnings": [],
        "research_branches": [],
        "research": None,
        "agent_records": [],
        "tool_records": [],
        "plan": None,
        "plan_version": 0,
        "plan_error": None,
        "deterministic_review": None,
        "semantic_review": None,
        "combined_review": None,
        "replan_count": 0,
        "feedback": [],
        "status": "running",
        "error": None,
        "final_response": None,
        "user_memory": {"recalled": [], "stored_count": 0, "warnings": []},
        "require_confirmation": bool(require_confirmation) if require_confirmation is not None else False,
        "confirm_decision": None,
        "user_feedback": [],
    }


__all__ = ["TravelState", "make_initial_state"]
