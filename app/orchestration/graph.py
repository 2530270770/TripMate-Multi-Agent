"""LangGraph construction for the TripMate multi-agent workflow."""

from __future__ import annotations

from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from app.orchestration.dependencies import WorkflowDependencies
from app.orchestration.nodes import WorkflowNodes
from app.orchestration.routing import (
    route_after_clarify,
    route_after_confirm,
    route_after_parse,
    route_after_plan,
    route_after_review,
)
from app.orchestration.state import TravelState

# Re-export for callers that only import the graph module.
__all__ = ["build_travel_graph", "TravelState", "WorkflowDependencies"]


def build_travel_graph(
    deps: WorkflowDependencies,
    *,
    checkpointer: BaseCheckpointSaver | None = None,
    enable_interrupts: bool | None = None,
) -> Any:
    """Compile the workflow:

    START -> parse_requirements -> (clarify | finalize_with_warnings | research_start)
    research_start -> {research_attractions, research_restaurants, research_context} (parallel)
    research branches -> merge_research -> plan -> deterministic_validate -> semantic_review
    semantic_review -> finalize | revision_feedback -> plan (bounded) | finalize_with_warnings
    finalize / finalize_with_warnings / clarify -> END
    """
    # Interrupts require a checkpointer. By default, presence of a checkpointer enables
    # clarification/confirmation interrupts; tests may override explicitly.
    deps.hitl_enabled = (checkpointer is not None) if enable_interrupts is None else enable_interrupts
    nodes = WorkflowNodes(deps)

    def _review_route(state: TravelState) -> str:
        wants_confirmation = bool(
            state.get("require_confirmation") or deps.require_confirmation
        ) and deps.hitl_enabled
        return route_after_review(
            state,
            deps.settings.max_replanning_attempts,
            require_confirmation=wants_confirmation,
        )

    builder = StateGraph(TravelState)

    builder.add_node("parse_requirements", nodes.parse_requirements)
    builder.add_node("clarify", nodes.clarify)
    builder.add_node("research_start", nodes.research_start)
    builder.add_node("research_attractions", nodes.research_attractions)
    builder.add_node("research_restaurants", nodes.research_restaurants)
    builder.add_node("research_context", nodes.research_context)
    builder.add_node("merge_research", nodes.merge_research)
    builder.add_node("plan", nodes.plan)
    builder.add_node("deterministic_validate", nodes.deterministic_validate)
    builder.add_node("semantic_review", nodes.semantic_review)
    builder.add_node("revision_feedback", nodes.revision_feedback)
    builder.add_node("confirm_plan", nodes.confirm_plan)
    builder.add_node("finalize", nodes.finalize)
    builder.add_node("finalize_with_warnings", nodes.finalize_with_warnings)

    builder.add_edge(START, "parse_requirements")
    builder.add_conditional_edges(
        "parse_requirements",
        route_after_parse,
        {
            "clarify": "clarify",
            "research_start": "research_start",
            "finalize_with_warnings": "finalize_with_warnings",
        },
    )
    builder.add_edge("research_start", "research_attractions")
    builder.add_edge("research_start", "research_restaurants")
    builder.add_edge("research_start", "research_context")
    builder.add_edge(
        ["research_attractions", "research_restaurants", "research_context"], "merge_research"
    )
    builder.add_edge("merge_research", "plan")
    builder.add_conditional_edges(
        "plan",
        route_after_plan,
        {
            "deterministic_validate": "deterministic_validate",
            "finalize_with_warnings": "finalize_with_warnings",
        },
    )
    builder.add_edge("deterministic_validate", "semantic_review")
    builder.add_conditional_edges(
        "semantic_review",
        _review_route,
        {
            "finalize": "finalize",
            "confirm_plan": "confirm_plan",
            "revision_feedback": "revision_feedback",
            "finalize_with_warnings": "finalize_with_warnings",
        },
    )
    builder.add_conditional_edges(
        "confirm_plan",
        lambda state: route_after_confirm(state, deps.settings.max_replanning_attempts),
        {
            "finalize": "finalize",
            "revision_feedback": "revision_feedback",
            "finalize_with_warnings": "finalize_with_warnings",
        },
    )
    builder.add_edge("revision_feedback", "plan")
    builder.add_conditional_edges(
        "clarify",
        route_after_clarify,
        {
            "research_start": "research_start",
            "finalize_with_warnings": "finalize_with_warnings",
            "clarify": "clarify",
            "end": END,
        },
    )
    builder.add_edge("finalize", END)
    builder.add_edge("finalize_with_warnings", END)

    return builder.compile(checkpointer=checkpointer)
