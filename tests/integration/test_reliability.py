from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from app.agents.planner import PlanResult
from app.bootstrap import build_agent_suite, build_core, build_workflow_dependencies
from app.core.exceptions import WorkflowStateError
from app.models.execution import AgentExecutionRecord, AgentRunStatus
from app.models.itinerary import TravelPlan
from app.models.travel import BudgetBasis, TravelPace, TravelRequest
from app.orchestration.graph import build_travel_graph
from app.orchestration.runner import WorkflowRunner
from app.services.requirements import apply_user_edit
from app.services.validation import validate_plan
from app.storage.checkpoint import create_checkpointer
from tests.helpers import demo_request


async def make_runner(settings, *, checkpointer_handle=None, default_require_confirmation=False, planner=None):
    core = build_core(settings, log=False)
    suite = build_agent_suite(core)
    deps = build_workflow_dependencies(core, suite)
    if planner is not None:
        deps.planner = planner
    handle = checkpointer_handle or await create_checkpointer(settings)
    graph = build_travel_graph(deps, checkpointer=handle.saver)
    runner = WorkflowRunner(graph, default_require_confirmation=default_require_confirmation)
    return runner, handle


def affordable_request() -> TravelRequest:
    base = demo_request()
    return TravelRequest.model_validate(
        {
            **base.model_dump(),
            "destinations": ["Osaka"],
            "end_date": date(2026, 5, 2),
            "total_budget": Decimal("50000"),
            "budget_basis": BudgetBasis.TOTAL,
            "travel_pace": TravelPace.RELAXED,
        }
    )


async def test_clarification_interrupt_then_resume_with_validated_edit(settings):
    runner, handle = await make_runner(settings)
    try:
        session = "m4-clarify-dict"
        initial = await runner.start(
            session_id=session,
            user_request="计划去大阪旅行5天，2人，人均预算8000元，喜欢美食",
        )
        assert initial.status == "awaiting_clarification"
        assert initial.pending is not None and initial.pending.type == "clarification"
        assert set(initial.pending.missing_fields) == {"start_date", "end_date"}
        assert initial.state["plan"] is None
        assert initial.state["research_branches"] == []
        assert initial.state["draft"] is not None
        original_text = initial.state["user_request"]

        # invalid user edit must be rejected, and the workflow must ask again
        invalid = await runner.resume(session_id=session, answer={"start_date": "not-a-date"})
        assert invalid.status == "awaiting_clarification"
        assert invalid.pending is not None
        assert "无法解析" in invalid.pending.question or "补充" in invalid.pending.question

        # valid structured clarification merges into the draft and continues
        resumed = await runner.resume(
            session_id=session,
            answer={"start_date": "2026-05-01", "end_date": "2026-05-05"},
        )
        assert resumed.status == "completed", resumed.state.get("error")
        assert resumed.pending is None
        plan = TravelPlan.model_validate(resumed.state["plan"])
        assert plan.request.destinations == ["Osaka"]
        assert plan.request.start_date.isoformat() == "2026-05-01"
        assert plan.request.end_date.isoformat() == "2026-05-05"
        assert plan.request.travelers == 2
        assert plan.request.budget_basis.value == "per_person"
        assert resumed.state["user_request"] == original_text
        assert any("出行节奏" in warning for warning in resumed.state["requirement_warnings"])
        assert validate_plan(plan).passed

        with pytest.raises(WorkflowStateError):
            await runner.resume(session_id=session, answer="more")
    finally:
        await handle.aclose()


async def test_clarification_resume_with_text_answer(settings):
    runner, handle = await make_runner(settings)
    try:
        session = "m4-clarify-text"
        initial = await runner.start(
            session_id=session,
            user_request="计划去大阪旅行，2人，人均预算8000元，喜欢美食",
        )
        assert initial.status == "awaiting_clarification"
        resumed = await runner.resume(
            session_id=session, answer="2026-05-01 到 2026-05-05 出发"
        )
        assert resumed.status == "completed", resumed.state.get("error")
        plan = TravelPlan.model_validate(resumed.state["plan"])
        assert plan.request.start_date.isoformat() == "2026-05-01"
        assert plan.request.end_date.isoformat() == "2026-05-05"
        assert plan.request.destinations == ["Osaka"]
        assert validate_plan(plan).passed
    finally:
        await handle.aclose()


async def test_confirmation_interrupt_approve(settings):
    runner, handle = await make_runner(settings, default_require_confirmation=True)
    try:
        session = "m4-confirm-approve"
        started = await runner.start(session_id=session, structured_request=affordable_request())
        assert started.status == "awaiting_confirmation"
        assert started.pending is not None and started.pending.type == "confirmation"
        assert started.pending.plan_version == 1
        assert started.pending.summary
        assert started.pending.review_status in {"passed", "passed_with_warnings"}
        assert started.state["final_response"] is None
        assert started.state["combined_review"]["passed"] is True
        assert TravelPlan.model_validate(started.state["plan"]).plan_version == 1

        finished = await runner.resume(session_id=session, answer={"approved": True})
        assert finished.status == "completed"
        assert finished.pending is None
        assert finished.state["confirm_decision"] == "approved"
        plan = TravelPlan.model_validate(finished.state["plan"])
        assert plan.plan_version == 1
        assert plan.review_status.value in {"passed", "passed_with_warnings"}
        assert finished.state["final_response"]["status"] == "completed"
    finally:
        await handle.aclose()


async def test_confirmation_rejection_triggers_bounded_revision_and_reconfirmation(settings):
    runner, handle = await make_runner(settings, default_require_confirmation=True)
    try:
        session = "m4-confirm-reject"
        request = affordable_request()
        started = await runner.start(session_id=session, structured_request=request)
        assert started.status == "awaiting_confirmation"

        rejected = await runner.resume(
            session_id=session,
            answer={"approved": False, "feedback": "希望减少室内活动，多安排自然景点"},
        )
        # plan v2 is generated, passes review, and asks for confirmation again
        assert rejected.status == "awaiting_confirmation"
        assert rejected.pending is not None and rejected.pending.type == "confirmation"
        assert rejected.pending.plan_version == 2
        assert rejected.state["replan_count"] == 1
        assert "希望减少室内活动，多安排自然景点" in rejected.state["user_feedback"]
        plan_v2 = TravelPlan.model_validate(rejected.state["plan"])
        assert plan_v2.plan_version == 2
        assert plan_v2.request == request  # hard constraints unchanged
        assert validate_plan(plan_v2).passed

        approved = await runner.resume(session_id=session, answer=True)
        assert approved.status == "completed"
        assert approved.pending is None
        assert approved.state["confirm_decision"] == "approved"
        final_plan = TravelPlan.model_validate(approved.state["plan"])
        assert final_plan.plan_version == 2
        assert final_plan.request == request

        with pytest.raises(WorkflowStateError):
            await runner.resume(session_id=session, answer=True)
    finally:
        await handle.aclose()


async def test_repeated_confirmation_rejections_respect_replan_limit(settings):
    runner, handle = await make_runner(settings, default_require_confirmation=True)
    try:
        session = "m4-confirm-limit"
        result = await runner.start(session_id=session, structured_request=affordable_request())
        assert result.status == "awaiting_confirmation"
        max_attempts = settings.max_replanning_attempts
        for _ in range(max_attempts):
            assert result.status == "awaiting_confirmation"
            result = await runner.resume(
                session_id=session, answer={"approved": False, "feedback": "再轻松一点"}
            )
        # one more rejection exhausts the replanning budget -> finalized with unresolved issues
        assert result.status == "awaiting_confirmation"
        final = await runner.resume(
            session_id=session, answer={"approved": False, "feedback": "还是不确认"}
        )
        assert final.status == "completed"
        assert final.pending is None
        assert final.state["replan_count"] == max_attempts
        plan = TravelPlan.model_validate(final.state["plan"])
        assert plan.review_status.value == "unresolved_issues"
        assert final.state["combined_review"]["passed"] is False
        assert any("用户未确认" in issue["description"] for issue in final.state["combined_review"]["issues"])
    finally:
        await handle.aclose()


async def test_user_edit_after_plan_versions_increment_and_preserve_constraints(settings):
    runner, handle = await make_runner(settings)
    try:
        request = demo_request()
        first = await runner.start(session_id="m4-edit-v1", structured_request=request)
        assert first.status == "completed"
        plan_v1 = TravelPlan.model_validate(first.state["plan"])

        edited = apply_user_edit(
            request,
            updates={"total_budget": Decimal("9000"), "travel_pace": TravelPace.MODERATE},
            feedback="希望安排一天自由活动",
        )
        assert edited.total_budget == Decimal("9000")
        assert edited.destinations == request.destinations
        assert edited.start_date == request.start_date and edited.end_date == request.end_date
        assert edited.travelers == request.travelers
        assert edited.budget_basis == request.budget_basis
        assert edited.requirements == [*request.requirements, "希望安排一天自由活动"]

        second = await runner.start(
            session_id="m4-edit-v2",
            structured_request=edited,
            plan_version_start=plan_v1.plan_version,
        )
        assert second.status == "completed"
        plan_v2 = TravelPlan.model_validate(second.state["plan"])
        assert plan_v2.plan_version == plan_v1.plan_version + 1
        assert plan_v2.request == edited
        assert plan_v2.request.requirements == edited.requirements
        assert plan_v2.request.destinations == request.destinations
        assert validate_plan(plan_v2).passed
    finally:
        await handle.aclose()


async def test_sqlite_checkpoint_resume_survives_restart(settings, tmp_path):
    sqlite_settings = settings.model_copy(
        update={
            "checkpoint_backend": "sqlite",
            "checkpoint_path": str(tmp_path / "checkpoints.sqlite"),
        }
    )
    session = "m4-sqlite"
    handle1 = await create_checkpointer(sqlite_settings)
    try:
        runner1, _ = await make_runner(sqlite_settings, checkpointer_handle=handle1)
        initial = await runner1.start(
            session_id=session,
            user_request="计划去大阪旅行5天，2人，人均预算8000元，喜欢美食",
        )
        assert initial.status == "awaiting_clarification"
    finally:
        await handle1.aclose()

    handle2 = await create_checkpointer(sqlite_settings)
    try:
        runner2, _ = await make_runner(sqlite_settings, checkpointer_handle=handle2)
        pending = await runner2.get_pending(session)
        assert pending is not None and pending.type == "clarification"
        resumed = await runner2.resume(
            session_id=session,
            answer={"start_date": "2026-05-01", "end_date": "2026-05-05"},
        )
        assert resumed.status == "completed", resumed.state.get("error")
        plan = TravelPlan.model_validate(resumed.state["plan"])
        assert plan.request.destinations == ["Osaka"]
        assert validate_plan(plan).passed
    finally:
        await handle2.aclose()


class FailingPlanner:
    async def plan(self, *, run_id: str = "stub", **kwargs):
        return PlanResult(
            ok=False,
            error="planner unavailable",
            record=AgentExecutionRecord(
                run_id=run_id,
                agent_name="planner",
                status=AgentRunStatus.MODEL_ERROR,
                error_type="RuntimeError",
                error_message="planner unavailable",
            ),
        )


async def test_planning_failure_is_reported_clearly(settings):
    runner, handle = await make_runner(settings, planner=FailingPlanner())
    try:
        result = await runner.start(session_id="m4-failure", structured_request=affordable_request())
        assert result.status == "failed"
        assert result.pending is None
        assert result.state["plan"] is None
        assert result.state["final_response"]["status"] == "failed"
        assert "planner unavailable" in result.state["final_response"]["error"]
        assert result.state["error"]
    finally:
        await handle.aclose()
