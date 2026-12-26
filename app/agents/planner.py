"""Planner Agent: structured itinerary generation with deterministic assembly."""

from __future__ import annotations

from pydantic import BaseModel

from app.agents.base import make_run_id
from app.core.exceptions import PlanAssemblyError
from app.harness.agent_executor import AgentExecutor
from app.harness.context_manager import ContextManager
from app.llm.prompts import PLANNER_SYSTEM_PROMPT
from app.llm.protocol import TASK_PLAN
from app.models.execution import AgentExecutionRecord
from app.models.itinerary import PlanDraft, TravelPlan
from app.models.review import ReviewIssue
from app.models.travel import ResearchBundle, TravelRequest
from app.services.cities import city_matches
from app.services.planning import assemble_plan


class PlanResult(BaseModel):
    ok: bool
    plan: TravelPlan | None = None
    draft: PlanDraft | None = None
    error: str | None = None
    record: AgentExecutionRecord


def _compact_research_payload(research: ResearchBundle) -> dict:
    """Keep planning evidence small while preserving candidates for every city.

    The full ResearchBundle is still used for validation, cost calculation and
    provenance. Only the LLM prompt receives this compact projection.
    """
    def select_places(places, limit_per_city: int) -> list[dict]:
        counts: dict[str, int] = {}
        selected: list[dict] = []
        fields = {
            "place_id", "name", "city", "category", "address", "description",
            "tags", "estimated_visit_duration_minutes", "estimated_cost",
            "currency", "opening_hours",
        }
        for place in places:
            city = place.city
            if counts.get(city, 0) >= limit_per_city:
                continue
            counts[city] = counts.get(city, 0) + 1
            item = place.model_dump(mode="json", include=fields)
            if item.get("description"):
                item["description"] = item["description"][:180]
            item["tags"] = item.get("tags", [])[:5]
            if item.get("address"):
                item["address"] = item["address"][:120]
            selected.append(item)
        return selected

    return {
        "attractions": select_places(research.attractions, 6),
        "restaurants": select_places(research.restaurants, 4),
        "weather": [
            item.model_dump(mode="json", include={
                "location", "date", "condition", "min_temperature_c",
                "max_temperature_c", "precipitation_probability",
            })
            for item in research.weather[:10]
        ],
        "destination_info": [
            item.model_dump(mode="json", include={"destination", "summary"})
            for item in research.destination_info[:8]
        ],
        "routes": [
            item.model_dump(mode="json", include={
                "origin_name", "destination_name", "mode", "distance_km",
                "duration_minutes", "available",
            })
            for item in research.routes[:8]
        ],
        "warnings": [warning[:240] for warning in research.warnings[:8]],
    }


class PlannerAgent:
    name = "planner"

    def __init__(
        self,
        executor: AgentExecutor,
        *,
        max_context_chars: int = 16000,
        max_steps: int = 4,
        enable_transport_estimates: bool = True,
        max_output_tokens: int = 3000,
    ) -> None:
        self.executor = executor
        self.max_context_chars = max_context_chars
        self.max_steps = max_steps
        self.enable_transport_estimates = enable_transport_estimates
        self.max_output_tokens = max(512, max_output_tokens)

    async def plan(
        self,
        *,
        request: TravelRequest,
        research: ResearchBundle,
        feedback: list[ReviewIssue] | None = None,
        previous_plan: TravelPlan | None = None,
        recalled_preferences: list[dict] | None = None,
        plan_version: int = 1,
        run_id: str | None = None,
    ) -> PlanResult:
        run_id = run_id or make_run_id("plan", self.name)
        lookup = research.place_lookup()

        def validate_draft(draft: PlanDraft) -> str | None:
            unknown = sorted(
                {
                    item.place_id
                    for day in draft.daily_itineraries
                    for item in day.items
                    if item.place_id not in lookup
                }
            )
            if unknown:
                return (
                    "Unknown place_id values that are not in the research results: "
                    + ", ".join(unknown[:8])
                    + ". Use only place_id values present in research."
                )
            scheduled_cities = {day.city for day in draft.daily_itineraries}
            missing_destinations = [
                destination
                for destination in request.destinations
                if not any(city_matches(destination, city) for city in scheduled_cities)
            ]
            # When there are fewer trip days than requested destinations, the
            # planner must still produce a best-effort draft. The final deterministic
            # review reports uncovered destinations as errors, so the plan remains
            # explicitly unresolved instead of failing before a plan can be reviewed.
            if missing_destinations and request.duration_days >= len(request.destinations):
                return (
                    "The draft does not allocate any itinerary day to requested destinations: "
                    + ", ".join(missing_destinations)
                )
            for day in draft.daily_itineraries:
                if day.date < request.start_date or day.date > request.end_date:
                    return f"Day {day.date.isoformat()} is outside the requested trip dates."
                if not any(
                    city_matches(day.city, destination) for destination in request.destinations
                ):
                    return f"Day city '{day.city}' is not in the requested destinations."
                seen_place_ids: set[str] = set()
                for item in day.items:
                    if item.place_id in seen_place_ids:
                        return f"Place id '{item.place_id}' is repeated on {day.date.isoformat()}."
                    seen_place_ids.add(item.place_id)
                    place = lookup[item.place_id]
                    if not city_matches(day.city, place.city):
                        return (
                            f"Place '{place.name}' belongs to '{place.city}' but was scheduled on a "
                            f"'{day.city}' day. Keep each place in its researched city."
                        )
            if not draft.daily_itineraries:
                return "The plan must contain at least one daily itinerary."
            return None

        # The offline mock planner consumes a fully validated ResearchBundle.
        # Real LLMs receive the compact projection to reduce prompt tokens.
        research_context = (
            research.model_dump(mode="json")
            if getattr(self.executor.llm, "_llm_type", "") == "mock-travel"
            else _compact_research_payload(research)
        )
        context = (
            ContextManager(original_constraints=request, max_chars=self.max_context_chars)
            .set_task({"instruction": "Create or revise the daily itinerary and respond with PlanDraft JSON."})
            .set_research(research_context)
            .set_plan(previous_plan)
            .set_feedback(feedback or [])
        )
        if recalled_preferences:
            context.set_extra("recalled_preferences", recalled_preferences)
        result = await self.executor.run_structured(
            agent_name=self.name,
            task_channel=TASK_PLAN,
            system_prompt=PLANNER_SYSTEM_PROMPT,
            input_text=context.to_prompt_text(),
            schema=PlanDraft,
            run_id=run_id,
            max_steps=self.max_steps,
            result_validator=validate_draft,
            max_output_tokens=(
                None if getattr(self.executor.llm, "_llm_type", "") == "mock-travel"
                else self.max_output_tokens
            ),
        )
        if not result.ok or not isinstance(result.output, PlanDraft):
            return PlanResult(
                ok=False,
                error=(
                    f"行程生成未成功（{result.status.value}）："
                    f"{result.error_message or '模型未返回有效的行程草稿。'}"
                ),
                record=result.record,
            )
        draft = result.output
        try:
            plan = assemble_plan(
                draft,
                request,
                research,
                plan_version=plan_version,
                enable_transport_estimates=self.enable_transport_estimates,
            )
        except PlanAssemblyError as exc:
            return PlanResult(
                ok=False,
                draft=draft,
                error=exc.message,
                record=result.record,
            )
        return PlanResult(ok=True, plan=plan, draft=draft, record=result.record)


__all__ = ["PlanResult", "PlannerAgent"]
