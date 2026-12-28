"""Experimental CrewAI implementation of the TripMate multi-agent workflow.

This module deliberately lives beside the LangGraph implementation. It reuses
TripMate's provider adapters, Pydantic contracts, and deterministic business
services, while CrewAI owns agent/task orchestration.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Any

from pydantic import ValidationError

from app.agents.research import ResearchBranchResult, merge_research_branches
from app.core.config import Settings
from app.core.exceptions import ConfigurationError, PlanAssemblyError
from app.models.itinerary import PlanDraft, PlanReviewStatus, TravelPlan
from app.models.review import ReviewResult, SemanticReviewOutput, combine_reviews
from app.models.travel import ResearchBundle, TravelRequest
from app.services.planning import assemble_plan
from app.services.providers import TravelDataProvider, create_travel_provider
from app.services.validation import validate_plan


logger = logging.getLogger(__name__)


class CrewAIWorkflowError(RuntimeError):
    """Raised when CrewAI cannot produce a valid structured workflow result."""


def split_csv(value: str | None) -> list[str]:
    """Parse a comma-separated tool argument without returning empty values."""
    return [part.strip() for part in (value or "").split(",") if part.strip()]


def _run_async(coro: Any) -> Any:
    """Run the existing async provider API from CrewAI's synchronous tool call."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    close = getattr(coro, "close", None)
    if callable(close):
        close()
    raise RuntimeError(
        "CrewAI sync tools cannot run inside an active event loop; call from a sync worker."
    )


def _json(value: Any) -> str:
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    elif isinstance(value, list):
        value = [item.model_dump(mode="json") if hasattr(item, "model_dump") else item for item in value]
    return json.dumps(value, ensure_ascii=False, default=str)


def _build_research_tools(provider: TravelDataProvider) -> dict[str, list[Any]]:
    """Adapt TripMate's provider protocol to CrewAI's custom-tool contract."""
    from crewai.tools import tool

    @tool("search_attractions")
    def search_attractions(destination: str, interests: str = "") -> str:
        """Search sourced attraction candidates in a destination, ranked by comma-separated interests."""
        result = _run_async(provider.search_attractions(destination, split_csv(interests), 10))
        return _json(result)

    @tool("search_restaurants")
    def search_restaurants(destination: str, preferences: str = "") -> str:
        """Search sourced restaurant candidates in a destination, optionally ranked by food preferences."""
        result = _run_async(provider.search_restaurants(destination, split_csv(preferences), 8))
        return _json(result)

    @tool("get_place_details")
    def get_place_details(place_id: str) -> str:
        """Fetch complete details for a place_id previously returned by an attraction or restaurant search."""
        result = _run_async(provider.get_place_details(place_id))
        return _json(result) if result is not None else "{}"

    @tool("get_weather")
    def get_weather(location: str, start_date: str, end_date: str) -> str:
        """Get weather records for a location and ISO date range (YYYY-MM-DD)."""
        from datetime import date

        result = _run_async(
            provider.get_weather(location, date.fromisoformat(start_date), date.fromisoformat(end_date))
        )
        return _json(result)

    @tool("search_destination_info")
    def search_destination_info(destination: str, query: str = "") -> str:
        """Get supplementary destination information and source metadata."""
        result = _run_async(provider.search_destination_info(destination, query or None))
        return _json(result)

    @tool("search_route")
    def search_route(origin: str, destination: str, mode: str = "transit") -> str:
        """Estimate a route between two places; supported modes include walking, transit, and driving."""
        result = _run_async(provider.search_route(origin, destination, mode))
        return _json(result)

    return {
        "attractions": [search_attractions, get_place_details],
        "restaurants": [search_restaurants, get_place_details],
        "context": [get_weather, search_destination_info, search_route],
    }


def _build_llm(settings: Settings) -> Any:
    """Create a CrewAI LLM from the same OpenAI-compatible settings as TripMate."""
    from crewai import LLM

    if settings.llm_provider not in {"openai", "openai-compatible", "openai_compatible"}:
        raise ConfigurationError(
            "CrewAI mode currently requires LLM_PROVIDER=openai and an OpenAI-compatible endpoint. "
            "The default LangGraph MockTravelChatModel is not a CrewAI LLM backend."
        )
    api_key = settings.llm_api_key_value or os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise ConfigurationError("CrewAI mode requires LLM_API_KEY (or OPENAI_API_KEY).")
    if not settings.llm_model_name:
        raise ConfigurationError("CrewAI mode requires LLM_MODEL.")
    model = settings.llm_model_name
    kwargs: dict[str, Any] = {
        "model": model if settings.llm_api_base else (model if model.startswith("openai/") else f"openai/{model}"),
        "api_key": api_key,
        "temperature": settings.llm_temperature,
    }
    if settings.llm_api_base:
        kwargs["base_url"] = settings.llm_api_base
        kwargs["custom_openai"] = True
    return LLM(**kwargs)


def _make_agent(
    Agent: Any,
    *,
    role: str,
    goal: str,
    backstory: str,
    llm: Any,
    tools: list[Any] | None = None,
    max_iter: int = 8,
) -> Any:
    return Agent(
        role=role,
        goal=goal,
        backstory=backstory,
        llm=llm,
        tools=tools or [],
        verbose=False,
        allow_delegation=False,
        max_iter=max_iter,
    )


def _task_model(
    task: Any,
    model_type: type[Any],
    label: str,
    *,
    expected_branch: str | None = None,
) -> Any:
    output = getattr(task, "output", None)
    parsed = getattr(output, "pydantic", None)
    if parsed is None:
        raw = getattr(output, "raw", None)
        raise CrewAIWorkflowError(f"{label} did not return valid {model_type.__name__} output: {raw!r}")
    try:
        result = model_type.model_validate(parsed)
    except ValidationError as exc:
        raise CrewAIWorkflowError(
            f"{label} returned invalid {model_type.__name__}: {exc}"
        ) from exc
    if expected_branch is not None and getattr(result, "branch", None) != expected_branch:
        actual = getattr(result, "branch", None)
        raise CrewAIWorkflowError(
            f"{label} returned branch={actual!r}; expected {expected_branch!r}."
        )
    return result


def _review_plan(
    plan: TravelPlan,
    request: TravelRequest,
    semantic_output: SemanticReviewOutput,
    model_name: str,
) -> tuple[TravelPlan, ReviewResult]:
    deterministic = validate_plan(plan, request)
    semantic = ReviewResult(
        passed=semantic_output.passed,
        issues=list(semantic_output.issues),
        summary=semantic_output.summary,
        reviewer="crewai_semantic",
        model=model_name,
    )
    combined = combine_reviews([deterministic, semantic])
    status = (
        PlanReviewStatus.PASSED
        if combined.passed and not combined.warnings
        else PlanReviewStatus.PASSED_WITH_WARNINGS
        if combined.passed
        else PlanReviewStatus.UNRESOLVED_ISSUES
    )
    updated = plan.model_copy(
        update={"review_status": status, "issues": combined.issues, "warnings": list(plan.warnings)}
    )
    return updated, combined


class CrewAITripRunner:
    """Run Supervisor -> Research -> Planner -> Reviewer using CrewAI sequential crews.

    Research and planning outputs are Pydantic-validated. Deterministic budget,
    schedule, provenance, and plan-assembly logic remains in TripMate services.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        provider: TravelDataProvider | None = None,
        llm: Any | None = None,
    ) -> None:
        self.settings = settings
        self.provider = provider or create_travel_provider(settings)
        self.llm = llm or _build_llm(settings)
        self.model_name = settings.llm_model_name or "configured-crewai-model"
        self.tools = _build_research_tools(self.provider)

    def _build_initial_crew(self, request: TravelRequest) -> tuple[Any, dict[str, Any]]:
        from crewai import Agent, Crew, Process, Task

        supervisor = _make_agent(
            Agent,
            role="Travel Requirements Supervisor",
            goal="Clarify and preserve every explicit travel constraint before downstream work.",
            backstory="You coordinate a travel-planning team and never invent missing dates, budgets, or preferences.",
            llm=self.llm,
            max_iter=self.settings.max_agent_steps,
            max_iter=self.settings.max_agent_steps,
        )
        attraction_researcher = _make_agent(
            Agent,
            role="Attraction Research Specialist",
            goal="Find sourced attractions for every destination and preserve place identifiers.",
            backstory="You research attractions only and use provider-backed tools; never invent a place.",
            llm=self.llm,
            max_iter=self.settings.max_agent_steps,
            tools=self.tools["attractions"],
        )
        restaurant_researcher = _make_agent(
            Agent,
            role="Restaurant Research Specialist",
            goal="Find sourced restaurants for every destination and preserve place identifiers.",
            backstory="You research restaurants only and use provider-backed tools; never invent a restaurant.",
            llm=self.llm,
            max_iter=self.settings.max_agent_steps,
            tools=self.tools["restaurants"],
        )
        context_researcher = _make_agent(
            Agent,
            role="Travel Context Research Specialist",
            goal="Collect weather, destination context, and route estimates for the trip.",
            backstory="You collect contextual travel data and preserve source metadata and uncertainty.",
            llm=self.llm,
            max_iter=self.settings.max_agent_steps,
            tools=self.tools["context"],
        )
        planner = _make_agent(
            Agent,
            role="Travel Itinerary Planner",
            goal="Create a feasible structured itinerary using only researched place identifiers.",
            backstory="You optimize travel pace and preferences. You never invent place IDs or calculate costs yourself.",
            llm=self.llm,
            max_iter=self.settings.max_agent_steps,
        )
        reviewer = _make_agent(
            Agent,
            role="Travel Plan Reviewer",
            goal="Find semantic gaps and practical problems in the proposed itinerary.",
            backstory="You are a strict reviewer. Deterministic code separately checks budget and schedule arithmetic.",
            llm=self.llm,
            max_iter=self.settings.max_agent_steps,
        )
        supervisor_task = Task(
            description=(
                "Review this structured travel request and produce a concise constraint brief. "
                "Preserve all dates, destinations, traveler count, budget/currency/budget basis, interests, "
                "pace, transport and accommodation preferences, and hard requirements. Do not change values.\n"
                "REQUEST: {request_json}"
            ),
            expected_output="A concise, complete travel constraint brief with no invented details.",
            agent=supervisor,
        )
        attractions_task = Task(
            description=(
                "Research attractions for EVERY destination. Call search_attractions for each destination, "
                "then use get_place_details for useful candidates. Preserve returned place_id and all source "
                "metadata. Return ResearchBranchResult with branch='attractions' and place records in places. "
                "Do not include restaurants, weather, or invented records.\nREQUEST: {request_json}"
            ),
            expected_output="A valid ResearchBranchResult for the attractions branch.",
            agent=attraction_researcher,
            tools=self.tools["attractions"],
            context=[supervisor_task],
            async_execution=True,
            output_pydantic=ResearchBranchResult,
        )
        restaurants_task = Task(
            description=(
                "Research restaurants for EVERY destination. Call search_restaurants for each destination, "
                "then use get_place_details for useful candidates. Preserve returned place_id and all source "
                "metadata. Return ResearchBranchResult with branch='restaurants' and place records in places. "
                "Do not include attractions, weather, or invented records.\nREQUEST: {request_json}"
            ),
            expected_output="A valid ResearchBranchResult for the restaurants branch.",
            agent=restaurant_researcher,
            tools=self.tools["restaurants"],
            context=[supervisor_task],
            async_execution=True,
            output_pydantic=ResearchBranchResult,
        )
        context_task = Task(
            description=(
                "For EVERY destination call get_weather for the full trip date range and "
                "search_destination_info. Use search_route when useful. Preserve source metadata and uncertainty. "
                "Return ResearchBranchResult with branch='context', weather, destination_info, routes and warnings. "
                "Do not invent records.\nREQUEST: {request_json}"
            ),
            expected_output="A valid ResearchBranchResult for the context branch.",
            agent=context_researcher,
            tools=self.tools["context"],
            context=[supervisor_task],
            async_execution=True,
            output_pydantic=ResearchBranchResult,
        )
        planner_task = Task(
            description=(
                "Create a PlanDraft for the complete trip. Use only place_id values present in the three "
                "research branch outputs. Schedule activities within the requested dates, respect the requested "
                "pace and preferences, and avoid overfilling each day. Do not invent place IDs, prices, or "
                "provenance.\nREQUEST: {request_json}"
            ),
            expected_output="A valid PlanDraft JSON object.",
            agent=planner,
            context=[supervisor_task, attractions_task, restaurants_task, context_task],
            output_pydantic=PlanDraft,
        )
        reviewer_task = Task(
            description=(
                "Review the proposed itinerary against the original travel request and research. "
                "Focus on preference fit, geographic coherence, realistic pacing, missing information, "
                "and unsupported assumptions. Return SemanticReviewOutput with passed, issues, summary. "
                "Do not recalculate budget or time overlaps; deterministic code handles those.\n"
                "REQUEST: {request_json}"
            ),
            expected_output="A valid SemanticReviewOutput JSON object.",
            agent=reviewer,
            context=[supervisor_task, attractions_task, restaurants_task, context_task, planner_task],
            output_pydantic=SemanticReviewOutput,
        )
        crew = Crew(
            agents=[
                supervisor,
                attraction_researcher,
                restaurant_researcher,
                context_researcher,
                planner,
                reviewer,
            ],
            tasks=[
                supervisor_task,
                attractions_task,
                restaurants_task,
                context_task,
                planner_task,
                reviewer_task,
            ],
            process=Process.sequential,
            verbose=False,
        )
        return crew, {
            "supervisor": supervisor_task,
            "attractions": attractions_task,
            "restaurants": restaurants_task,
            "context": context_task,
            "planner": planner_task,
            "reviewer": reviewer_task,
        }

    def _build_revision_crew(
        self,
        request: TravelRequest,
        research: ResearchBundle,
        previous_plan: TravelPlan,
        feedback: ReviewResult,
    ) -> tuple[Any, Any, Any]:
        from crewai import Agent, Crew, Process, Task

        planner = _make_agent(
            Agent,
            role="Travel Itinerary Planner",
            goal="Revise the itinerary while preserving all original travel constraints.",
            backstory="You revise plans using structured review feedback and researched place identifiers.",
            llm=self.llm,
            max_iter=self.settings.max_agent_steps,
        )
        reviewer = _make_agent(
            Agent,
            role="Travel Plan Reviewer",
            goal="Reassess the revised itinerary and identify remaining semantic issues.",
            backstory="You are a strict reviewer and never mark unresolved errors as passed.",
            llm=self.llm,
            max_iter=self.settings.max_agent_steps,
        )
        planner_task = Task(
            description=(
                "Revise the itinerary using the feedback. Preserve the original request and use only known "
                "place_id values from the research.\nREQUEST: {request_json}\n"
                "RESEARCH: {research_json}\nPREVIOUS PLAN: {previous_plan_json}\n"
                "REVIEW FEEDBACK: {feedback_json}"
            ),
            expected_output="A valid revised PlanDraft JSON object.",
            agent=planner,
            output_pydantic=PlanDraft,
        )
        reviewer_task = Task(
            description=(
                "Review the revised plan against the original request and research. Focus on semantic quality "
                "and unresolved issues. Return passed, issues and summary.\nREQUEST: {request_json}\n"
                "RESEARCH: {research_json}\nPREVIOUS REVIEW: {feedback_json}"
            ),
            expected_output="A valid SemanticReviewOutput JSON object.",
            agent=reviewer,
            context=[planner_task],
            output_pydantic=SemanticReviewOutput,
        )
        crew = Crew(
            agents=[planner, reviewer],
            tasks=[planner_task, reviewer_task],
            process=Process.sequential,
            verbose=False,
        )
        return crew, planner_task, reviewer_task

    def run(self, request: TravelRequest) -> dict[str, Any]:
        """Execute a complete CrewAI trip-planning run and return typed results."""
        logger.info(
            "Starting CrewAI trip workflow: destination_count=%d, agent_step_limit=%d, max_replans=%d",
            len(request.destinations),
            self.settings.max_agent_steps,
            self.settings.max_replanning_attempts,
        )
        crew, tasks = self._build_initial_crew(request)
        inputs = {
            "request_json": request.model_dump_json(indent=2),
            "destinations": ", ".join(request.destinations),
            "start_date": request.start_date.isoformat(),
            "end_date": request.end_date.isoformat(),
        }
        logger.info("CrewAI initial crew kickoff started")
        crew.kickoff(inputs=inputs)
        logger.info("CrewAI initial crew kickoff completed")
        branches = [
            _task_model(
                tasks[name],
                ResearchBranchResult,
                f"{name.title()} Research Agent",
                expected_branch=name,
            )
            for name in ("attractions", "restaurants", "context")
        ]
        research = merge_research_branches(branches)
        logger.info(
            "CrewAI research merged: attractions=%d, restaurants=%d, context_warnings=%d",
            len(branches[0].places),
            len(branches[1].places),
            len(research.warnings),
        )
        branch_errors = [
            f"{branch.branch} research failed: {branch.error or 'unspecified error'}"
            for branch in branches
            if not branch.ok
        ]
        if branch_errors:
            logger.warning("CrewAI research branch failures: %s", "; ".join(branch_errors))
            research = research.model_copy(
                update={"warnings": list(dict.fromkeys([*research.warnings, *branch_errors]))}
            )
        draft = _task_model(tasks["planner"], PlanDraft, "Planner Agent")
        semantic = _task_model(tasks["reviewer"], SemanticReviewOutput, "Reviewer Agent")

        try:
            plan = assemble_plan(
                draft,
                request,
                research,
                plan_version=1,
                enable_transport_estimates=(self.settings.tool_provider == "mock"),
            )
        except PlanAssemblyError as exc:
            raise CrewAIWorkflowError(exc.message) from exc
        plan, review = _review_plan(plan, request, semantic, self.model_name)

        replans = 0
        while not review.passed and replans < self.settings.max_replanning_attempts:
            replans += 1
            logger.info("CrewAI revision attempt %d/%d started", replans, self.settings.max_replanning_attempts)
            revision_crew, planner_task, reviewer_task = self._build_revision_crew(
                request, research, plan, review
            )
            revision_crew.kickoff(
                inputs={
                    "request_json": request.model_dump_json(indent=2),
                    "research_json": research.model_dump_json(indent=2),
                    "previous_plan_json": plan.model_dump_json(indent=2),
                    "feedback_json": review.model_dump_json(indent=2),
                }
            )
            revised_draft = _task_model(planner_task, PlanDraft, "Planner Agent")
            revised_semantic = _task_model(reviewer_task, SemanticReviewOutput, "Reviewer Agent")
            try:
                plan = assemble_plan(
                    revised_draft,
                    request,
                    research,
                    plan_version=replans + 1,
                    enable_transport_estimates=(self.settings.tool_provider == "mock"),
                )
            except PlanAssemblyError as exc:
                raise CrewAIWorkflowError(exc.message) from exc
            plan, review = _review_plan(plan, request, revised_semantic, self.model_name)
            logger.info(
                "CrewAI revision attempt %d completed: passed=%s, issue_count=%d",
                replans,
                review.passed,
                len(review.issues),
            )

        logger.info(
            "CrewAI trip workflow finished: passed=%s, replans=%d, issue_count=%d",
            review.passed,
            replans,
            len(review.issues),
        )
        return {
            "request": request,
            "research": research,
            "plan": plan,
            "review": review,
            "replan_count": replans,
            "framework": "crewai",
        }


def run_crewai_trip(request: TravelRequest, settings: Settings | None = None) -> dict[str, Any]:
    """Convenience entry point mirroring the existing settings/provider composition."""
    from app.core.config import get_settings

    return CrewAITripRunner(settings or get_settings()).run(request)
