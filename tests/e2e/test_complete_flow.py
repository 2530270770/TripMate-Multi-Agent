from __future__ import annotations

from datetime import time
from typing import Callable

from app.agents.planner import PlanResult
from app.bootstrap import build_agent_suite, build_core, build_workflow_dependencies
from app.models.itinerary import TravelPlan
from app.models.trip import TripStatus
from app.observability.events import EventBus, make_event_sink
from app.orchestration.graph import build_travel_graph
from app.orchestration.runner import WorkflowRunner
from app.services.trip_service import TripService
from app.services.validation import validate_plan
from app.storage.checkpoint import create_checkpointer
from app.storage.repository import SQLiteTripRepository
from tests.helpers import demo_request


async def build_service(settings, *, planner_wrapper: Callable | None = None):
    repository = SQLiteTripRepository(settings.database_path)
    handle = await create_checkpointer(settings)
    bus = EventBus()
    sink = make_event_sink(repository, bus)
    core = build_core(settings, log=False)
    suite = build_agent_suite(core)
    deps = build_workflow_dependencies(core, suite, event_sink=sink, repository=repository)
    if planner_wrapper is not None:
        deps.planner = planner_wrapper(deps.planner)
    graph = build_travel_graph(deps, checkpointer=handle.saver)
    runner = WorkflowRunner(graph, default_require_confirmation=settings.require_confirmation)
    service = TripService(repository, runner, bus, settings)
    return service, repository, handle


class FlakyPlanner:
    def __init__(self, real, *, invalid_attempts: int = 1):
        self.real = real
        self.invalid_attempts = invalid_attempts
        self.calls = 0

    async def plan(self, *, plan_version: int = 1, **kwargs):
        self.calls += 1
        result = await self.real.plan(plan_version=plan_version, **kwargs)
        if result.ok and result.plan is not None and self.calls <= self.invalid_attempts:
            broken = result.plan.model_copy(deep=True)
            for day in broken.daily_itineraries:
                if len(day.items) >= 2:
                    day.items[1].start_time = time(9, 30)
                    break
            return PlanResult(ok=True, plan=broken, draft=result.draft, record=result.record)
        return result


async def test_complete_request_to_validated_persisted_plan(settings):
    service, repository, handle = await build_service(settings)
    try:
        query = (
            "计划 2026-05-01 到 2026-05-03 去大阪和京都旅行，2人，人均预算8000元，"
            "喜欢动漫、美食、自然和历史，行程轻松一点，要求：不要安排太满"
        )
        trip = await service.create_trip(query=query, request=None, require_confirmation=False)
        assert trip.status is TripStatus.COMPLETED
        assert trip.plan is not None
        plan = trip.plan
        assert plan.plan_version == 1
        assert plan.request.destinations == ["Osaka", "Kyoto"]
        assert plan.request.duration_days == 3
        assert validate_plan(plan).passed
        assert any(ref.kind == "place" for ref in plan.provenance)
        # research tools actually executed via the harness
        tool_names = {record["tool_name"] for record in trip.trace.tool_records}
        assert {"search_attractions", "search_restaurants", "get_weather", "search_destination_info"} <= tool_names
        assert all(record["status"] == "success" for record in trip.trace.tool_records)
        # persisted and retrievable with version history and events
        fetched = repository.get_trip(trip.trip_id)
        assert fetched is not None and fetched.plan is not None
        assert fetched.plan.plan_id == plan.plan_id
        versions = repository.list_versions(trip.trip_id)
        assert [version.version for version in versions] == [1]
        events = repository.list_events(trip.trip_id)
        event_types = [event.type for event in events]
        assert "trip_created" in event_types
        assert event_types.count("research_branch_completed") == 3
        assert "plan_finalized" in event_types
        assert "workflow_completed" in event_types
    finally:
        await handle.aclose()
        repository.close()


async def test_reviewer_feedback_triggers_replanning_and_final_plan_is_persisted(settings):
    holder: dict = {}

    def wrap(real):
        holder["planner"] = FlakyPlanner(real, invalid_attempts=1)
        return holder["planner"]

    service, repository, handle = await build_service(settings, planner_wrapper=wrap)
    try:
        trip = await service.create_trip(query=None, request=demo_request(), require_confirmation=False)
        assert trip.status is TripStatus.COMPLETED
        assert holder["planner"].calls == 2
        assert trip.plan is not None
        plan = trip.plan
        assert plan.plan_version == 2
        assert plan.review_status.value in {"passed", "passed_with_warnings"}
        assert validate_plan(plan).passed
        assert plan.request == demo_request()
        assert trip.review is not None and trip.review.passed
        versions = repository.list_versions(trip.trip_id)
        assert [version.version for version in versions] == [2]
        events = repository.list_events(trip.trip_id)
        assert any(event.type == "replanning" for event in events)
    finally:
        await handle.aclose()
        repository.close()


async def test_retry_limit_returns_best_plan_with_explicit_unresolved_warnings(settings):
    holder: dict = {}

    def wrap(real):
        holder["planner"] = FlakyPlanner(real, invalid_attempts=99)
        return holder["planner"]

    service, repository, handle = await build_service(settings, planner_wrapper=wrap)
    try:
        trip = await service.create_trip(
            query=None, request=demo_request(), require_confirmation=False
        )
        max_attempts = settings.max_replanning_attempts
        assert holder["planner"].calls == max_attempts + 1
        assert trip.status is TripStatus.COMPLETED
        assert trip.plan is not None
        plan = trip.plan
        assert plan.plan_version == max_attempts + 1
        assert plan.review_status.value == "unresolved_issues"
        assert trip.review is not None and trip.review.passed is False
        assert any(issue.severity.value == "error" for issue in trip.review.issues)
        assert not validate_plan(plan).passed
        assert any("重规划" in warning for warning in plan.warnings)
        assert trip.final_response and "未解决" in trip.final_response["summary"]
        # persisted for retrieval with unresolved warnings visible
        fetched = repository.get_trip(trip.trip_id)
        assert fetched is not None and fetched.review is not None
        assert fetched.plan is not None
        assert fetched.plan.review_status.value == "unresolved_issues"
        assert fetched.final_response and fetched.final_response.get("unresolved_errors", 0) >= 1
        versions = repository.list_versions(trip.trip_id)
        assert [version.version for version in versions] == [plan.plan_version]
    finally:
        await handle.aclose()
        repository.close()
