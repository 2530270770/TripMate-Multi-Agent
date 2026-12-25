from __future__ import annotations

import json
from datetime import time
from uuid import uuid4

from app.agents.planner import PlanResult
from app.agents.reviewer import SemanticReviewResult
from app.bootstrap import build_agent_suite, build_core, build_workflow_dependencies
from app.core.exceptions import ProviderTimeoutError
from app.models.execution import AgentExecutionRecord, AgentRunStatus
from app.models.itinerary import TravelPlan
from app.models.review import IssueCategory, IssueSeverity, ReviewIssue, ReviewResult
from app.orchestration.graph import build_travel_graph
from app.orchestration.state import make_initial_state
from app.services.faults import FaultInjectingProvider
from app.services.validation import validate_plan
from tests.helpers import demo_request


async def invoke(deps, initial_state):
    graph = build_travel_graph(deps)
    return await graph.ainvoke(initial_state, {"recursion_limit": 60})


def structured_state(request=None, *, session_id: str | None = None) -> dict:
    return make_initial_state(
        session_id=session_id or uuid4().hex,
        structured_request=request or demo_request(),
    )


def make_events_sink(events: list):
    def sink(**kwargs):
        events.append(kwargs)

    return sink


async def test_workflow_happy_path(core, suite):
    events: list[dict] = []
    deps = build_workflow_dependencies(core, suite, event_sink=make_events_sink(events))
    request = demo_request()
    state = await invoke(deps, structured_state(request))
    assert state["status"] == "completed", state.get("error")
    plan = TravelPlan.model_validate(state["plan"])
    assert plan.request == request
    assert len(plan.daily_itineraries) == 5
    assert plan.plan_version == 1
    assert state["replan_count"] == 0
    assert state["deterministic_review"]["passed"] is True
    assert state["combined_review"]["passed"] is True
    assert state["semantic_review"]["reviewer"] == "semantic"
    assert state["final_response"]["status"] == "completed"
    assert "审核状态" in state["final_response"]["summary"]
    assert validate_plan(plan).passed
    # research ran through all parallel branches and merged
    assert len(state["research"]["attractions"]) == 12
    assert len(state["research"]["restaurants"]) == 8
    assert len(state["research"]["weather"]) == 10
    assert len(state["research"]["destination_info"]) == 2
    # trace: 3 research agents + planner + semantic reviewer; 8 tool calls
    names = [record["agent_name"] for record in state["agent_records"]]
    assert names.count("research") == 3
    assert names.count("planner") == 1
    assert names.count("reviewer") == 1
    assert len(state["tool_records"]) == 8
    assert all(record["status"] == "success" for record in state["tool_records"])
    # state is JSON serializable for checkpointing / persistence
    json.dumps(state, ensure_ascii=False)
    # high-level events for observability / SSE
    event_types = [event["type"] for event in events]
    for expected in (
        "requirements_parsed",
        "research_branch_completed",
        "research_merged",
        "plan_created",
        "validation_completed",
        "semantic_review_completed",
        "plan_finalized",
        "workflow_completed",
    ):
        assert expected in event_types
    assert event_types.count("research_branch_completed") == 3


async def test_workflow_natural_language_complete(core, suite):
    deps = build_workflow_dependencies(core, suite)
    text = (
        "计划 2026-05-01 到 2026-05-03 去大阪和京都旅行，2人，人均预算8000元，"
        "喜欢动漫、美食、自然和历史，行程轻松一点，要求：不要安排太满"
    )
    state = await invoke(deps, make_initial_state(session_id="nl-1", user_request=text))
    assert state["status"] == "completed", state.get("error")
    plan = TravelPlan.model_validate(state["plan"])
    assert plan.request.destinations == ["Osaka", "Kyoto"]
    assert plan.request.duration_days == 3
    assert validate_plan(plan).passed
    assert state["replan_count"] == 0


async def test_workflow_asks_clarification_when_information_missing(core, suite):
    events: list[dict] = []
    deps = build_workflow_dependencies(core, suite, event_sink=make_events_sink(events))
    state = await invoke(
        deps,
        make_initial_state(
            session_id="clarify-1",
            user_request="计划去大阪旅行5天，2人，人均预算8000元，喜欢美食",
        ),
    )
    assert state["status"] == "awaiting_clarification"
    assert state["plan"] is None
    assert state["research_branches"] == []
    assert state["tool_records"] == []
    assert state["final_response"]["question"]
    assert set(state["missing_fields"]) == {"start_date", "end_date"}
    assert state["final_response"]["pending_input"]["type"] == "clarification"
    assert any(event["type"] == "clarification_required" for event in events)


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


class FlakyReviewer:
    def __init__(self, real, *, failing_attempts: int = 1):
        self.real = real
        self.failing_attempts = failing_attempts
        self.review_calls = 0

    def deterministic_review(self, plan, request=None):
        return self.real.deterministic_review(plan, request)

    async def review(self, **kwargs):
        self.review_calls += 1
        if self.review_calls <= self.failing_attempts:
            record = AgentExecutionRecord(
                run_id="stub-review",
                agent_name="reviewer",
                status=AgentRunStatus.COMPLETED,
            )
            review = ReviewResult(
                passed=False,
                issues=[
                    ReviewIssue(
                        severity=IssueSeverity.ERROR,
                        category=IssueCategory.PREFERENCE,
                        description="Semantic defect injected for test",
                        suggested_fix="Adjust the itinerary.",
                    )
                ],
                summary="Injected semantic defect",
                reviewer="semantic",
            )
            return SemanticReviewResult(ok=True, review=review, record=record)
        return await self.real.review(**kwargs)


async def test_deterministic_review_failure_triggers_replanning(core, suite):
    deps = build_workflow_dependencies(core, suite)
    flaky = FlakyPlanner(deps.planner, invalid_attempts=1)
    deps.planner = flaky
    state = await invoke(deps, structured_state())
    assert flaky.calls == 2
    assert state["replan_count"] == 1
    assert state["status"] == "completed"
    plan = TravelPlan.model_validate(state["plan"])
    assert plan.plan_version == 2
    assert validate_plan(plan).passed
    assert state["combined_review"]["passed"] is True


async def test_replanning_never_exceeds_configured_maximum(core, suite):
    deps = build_workflow_dependencies(core, suite)
    flaky = FlakyPlanner(deps.planner, invalid_attempts=99)
    deps.planner = flaky
    state = await invoke(deps, structured_state())
    max_attempts = core.settings.max_replanning_attempts
    assert max_attempts == 2
    assert flaky.calls == max_attempts + 1
    assert state["replan_count"] == max_attempts
    assert state["status"] == "completed"
    plan = TravelPlan.model_validate(state["plan"])
    assert plan.review_status.value == "unresolved_issues"
    assert any(issue["category"] == "schedule" for issue in state["combined_review"]["issues"])
    assert not validate_plan(plan).passed
    assert any("重规划" in warning for warning in plan.warnings)
    assert state["final_response"]["unresolved_errors"] >= 1
    assert state["combined_review"]["passed"] is False


async def test_semantic_review_failure_triggers_replanning(core, suite):
    deps = build_workflow_dependencies(core, suite)
    flaky = FlakyReviewer(deps.reviewer, failing_attempts=1)
    deps.reviewer = flaky
    state = await invoke(deps, structured_state())
    assert flaky.review_calls == 2
    assert state["replan_count"] == 1
    assert state["status"] == "completed"
    assert state["combined_review"]["passed"] is True
    assert TravelPlan.model_validate(state["plan"]).plan_version == 2


async def test_parallel_research_partial_failure_degrades(settings):
    base = build_core(settings, log=False)
    # Osaka + Kyoto restaurants: each destination retried once -> 4 transient failures exhaust retries
    faulty = FaultInjectingProvider(
        base.provider,
        failures={
            "search_restaurants": [ProviderTimeoutError("mock provider timeout") for _ in range(4)]
        },
    )
    core = build_core(settings, provider=faulty, log=False)
    suite = build_agent_suite(core)
    deps = build_workflow_dependencies(core, suite)
    state = await invoke(deps, structured_state())
    assert state["status"] == "completed", state.get("error")
    assert state["research"]["restaurants"] == []
    assert state["research"]["attractions"]
    assert state["research"]["weather"]
    plan = TravelPlan.model_validate(state["plan"])
    assert validate_plan(plan).passed
    assert any("search_restaurants" in warning for warning in plan.warnings)
    assert all(item.place.category != "restaurant" for _, item in plan.all_items())


class UnavailableReviewer:
    def __init__(self):
        self.review_calls = 0

    def deterministic_review(self, plan, request=None):
        from app.services.validation import validate_plan

        return validate_plan(plan, request or plan.request)

    async def review(self, **kwargs):
        self.review_calls += 1
        record = AgentExecutionRecord(
            run_id=f"unavailable-review-{self.review_calls}",
            agent_name="reviewer",
            status=AgentRunStatus.MODEL_ERROR,
        )
        review = ReviewResult(
            passed=False,
            issues=[
                ReviewIssue(
                    severity=IssueSeverity.ERROR,
                    category=IssueCategory.OTHER,
                    description="Semantic review unavailable; review completion is required.",
                    suggested_fix="Restore the model service and rerun the review.",
                )
            ],
            summary="Semantic review did not complete.",
            reviewer="semantic",
        )
        return SemanticReviewResult(ok=False, review=review, record=record)


async def test_unavailable_semantic_review_never_marks_plan_as_passed(core, suite):
    deps = build_workflow_dependencies(core, suite)
    unavailable = UnavailableReviewer()
    deps.reviewer = unavailable

    state = await invoke(deps, structured_state())

    assert unavailable.review_calls == core.settings.max_replanning_attempts + 1
    assert state["replan_count"] == core.settings.max_replanning_attempts
    assert state["status"] == "completed"
    assert state["combined_review"]["passed"] is False
    assert any(
        "Semantic review unavailable" in issue["description"]
        for issue in state["combined_review"]["issues"]
    )
    plan = TravelPlan.model_validate(state["plan"])
    assert plan.review_status.value == "unresolved_issues"
    assert state["final_response"]["unresolved_errors"] >= 1


async def test_missing_review_result_cannot_finalize_as_passed(core, suite):
    deps = build_workflow_dependencies(core, suite)
    state = await invoke(deps, structured_state())
    state.pop("combined_review", None)

    from app.orchestration.nodes import WorkflowNodes

    patch = await WorkflowNodes(deps).finalize_with_warnings(state)
    review = ReviewResult.model_validate(patch["combined_review"])
    plan = TravelPlan.model_validate(patch["plan"])

    assert review.passed is False
    assert any(issue.severity is IssueSeverity.ERROR for issue in review.issues)
    assert plan.review_status.value == "unresolved_issues"
    assert "审核结果缺失" in review.issues[0].description
