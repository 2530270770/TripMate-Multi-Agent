"""M1 Single-Agent MVP pipeline (no LangGraph).

This composes the governed agent building blocks in one process: parse
requirements -> run research tool calls sequentially -> generate a structured
TravelPlan -> deterministic validation. It remains useful as a minimal local
smoke path and as the basis for the richer LangGraph workflow added in M2.
"""

from __future__ import annotations

from uuid import uuid4

from pydantic import BaseModel, Field

from app.agents.planner import PlannerAgent
from app.agents.research import ResearchAgent, ResearchBranchResult, merge_research_branches
from app.agents.reviewer import ReviewerAgent
from app.agents.supervisor import SupervisorAgent
from app.models.execution import AgentExecutionRecord, ToolExecutionResult
from app.models.itinerary import TravelPlan
from app.models.review import ReviewResult
from app.models.travel import ResearchBundle, TravelRequest
from app.services.planning import finalize_plan
from app.services.requirements import RequirementCheck


class SingleAgentResult(BaseModel):
    ok: bool = True
    needs_clarification: bool = False
    request: TravelRequest | None = None
    research: ResearchBundle | None = None
    plan: TravelPlan | None = None
    review: ReviewResult | None = None
    clarification: RequirementCheck | None = None
    agent_records: list[AgentExecutionRecord] = Field(default_factory=list)
    tool_records: list[ToolExecutionResult] = Field(default_factory=list)
    error: str | None = None


class TravelAgent:
    """Single-agent MVP facade over the specialist building blocks."""

    name = "travel_agent"

    def __init__(
        self,
        supervisor: SupervisorAgent,
        research: ResearchAgent,
        planner: PlannerAgent,
        reviewer: ReviewerAgent,
    ) -> None:
        self.supervisor = supervisor
        self.research = research
        self.planner = planner
        self.reviewer = reviewer

    async def plan_request(
        self,
        *,
        request: TravelRequest | None = None,
        text: str | None = None,
        trip_id: str | None = None,
    ) -> SingleAgentResult:
        trip_id = trip_id or uuid4().hex
        records: list[AgentExecutionRecord] = []
        tool_records: list[ToolExecutionResult] = []

        parsed = await self.supervisor.parse_structured_or_text(
            request=request, text=text, run_id=f"{trip_id}:supervisor:parse"
        )
        records.extend(parsed.records)
        if not parsed.ok:
            return SingleAgentResult(
                ok=False,
                clarification=parsed.check if parsed.check.needs_clarification else None,
                agent_records=records,
                error=parsed.error or "需求解析失败。",
            )
        if parsed.check.request is None:
            return SingleAgentResult(
                ok=True,
                needs_clarification=True,
                clarification=parsed.check,
                agent_records=records,
            )
        validated_request = parsed.check.request

        branches: list[ResearchBranchResult] = []
        for branch, name in (("attractions", "attractions"), ("restaurants", "restaurants"), ("context", "context")):
            branch_result = await self.research.gather(
                branch=branch,
                request=validated_request,
                run_id=f"{trip_id}:research:{name}",
            )
            branches.append(branch_result)
            records.extend(branch_result.agent_records)
            tool_records.extend(branch_result.tool_records)
        research_bundle = merge_research_branches(branches)

        plan_result = await self.planner.plan(
            request=validated_request,
            research=research_bundle,
            feedback=None,
            previous_plan=None,
            plan_version=1,
            run_id=f"{trip_id}:planner:plan",
        )
        records.append(plan_result.record)
        if not plan_result.ok or plan_result.plan is None:
            return SingleAgentResult(
                ok=False,
                request=validated_request,
                research=research_bundle,
                agent_records=records,
                tool_records=tool_records,
                error=plan_result.error or "行程生成失败。",
            )

        deterministic = self.reviewer.deterministic_review(plan_result.plan, validated_request)
        final_plan = finalize_plan(plan_result.plan, deterministic)
        return SingleAgentResult(
            ok=True,
            request=validated_request,
            research=research_bundle,
            plan=final_plan,
            review=deterministic,
            agent_records=records,
            tool_records=tool_records,
        )


__all__ = ["SingleAgentResult", "TravelAgent"]
