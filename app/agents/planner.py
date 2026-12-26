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


class PlannerAgent:
    name = "planner"

    def __init__(
        self,
        executor: AgentExecutor,
        *,
        max_context_chars: int = 24000,
        max_steps: int = 4,
        enable_transport_estimates: bool = True,
    ) -> None:
        self.executor = executor
        self.max_context_chars = max_context_chars
        self.max_steps = max_steps
        self.enable_transport_estimates = enable_transport_estimates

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

        context = (
            ContextManager(original_constraints=request, max_chars=self.max_context_chars)
            .set_task({"instruction": "Create or revise the daily itinerary and respond with PlanDraft JSON."})
            .set_research(research)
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
