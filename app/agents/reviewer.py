"""Reviewer Agent: deterministic validation + structured semantic review."""

from __future__ import annotations

from pydantic import BaseModel

from app.agents.base import make_run_id
from app.harness.agent_executor import AgentExecutor
from app.harness.context_manager import ContextManager
from app.llm.prompts import REVIEWER_SYSTEM_PROMPT
from app.llm.protocol import TASK_REVIEW
from app.models.execution import AgentExecutionRecord
from app.models.itinerary import TravelPlan
from app.models.review import (
    IssueCategory,
    IssueSeverity,
    ReviewIssue,
    ReviewResult,
    SemanticReviewOutput,
)
from app.models.travel import TravelRequest
from app.services.validation import validate_plan


class SemanticReviewResult(BaseModel):
    ok: bool
    review: ReviewResult
    record: AgentExecutionRecord


class ReviewerAgent:
    name = "reviewer"

    def __init__(
        self,
        executor: AgentExecutor,
        *,
        max_context_chars: int = 24000,
        max_steps: int = 3,
        model_name: str | None = None,
    ) -> None:
        self.executor = executor
        self.max_context_chars = max_context_chars
        self.max_steps = max_steps
        self.model_name = model_name or getattr(executor.llm, "model_name", None) or getattr(
            executor.llm, "model", None
        )

    def deterministic_review(self, plan: TravelPlan, request: TravelRequest | None = None) -> ReviewResult:
        """Pure deterministic checks; LLM never decides overlap/budget arithmetic."""
        return validate_plan(plan, request or plan.request)

    async def review(
        self,
        *,
        request: TravelRequest,
        plan: TravelPlan,
        deterministic_review: ReviewResult,
        run_id: str | None = None,
    ) -> SemanticReviewResult:
        run_id = run_id or make_run_id("review", self.name)
        context = (
            ContextManager(original_constraints=request, max_chars=self.max_context_chars)
            .set_task({"instruction": "Semantically review the itinerary and return ReviewResult JSON."})
            .set_plan(plan)
            .set_feedback(deterministic_review.issues)
        )
        result = await self.executor.run_structured(
            agent_name=self.name,
            task_channel=TASK_REVIEW,
            system_prompt=REVIEWER_SYSTEM_PROMPT,
            input_text=context.to_prompt_text(),
            schema=SemanticReviewOutput,
            run_id=run_id,
            max_steps=self.max_steps,
        )
        if not result.ok or not isinstance(result.output, SemanticReviewOutput):
            detail = result.error_message or result.status.value
            review = ReviewResult(
                passed=False,
                issues=[
                    ReviewIssue(
                        severity=IssueSeverity.ERROR,
                        category=IssueCategory.OTHER,
                        description=f"语义审核未完成（{result.status.value}）：{detail}",
                        suggested_fix="检查模型配置或服务可用性后重试；语义审核完成前不能将计划标记为审核通过。",
                    )
                ],
                summary="Semantic review was unavailable; the plan cannot be marked as fully reviewed.",
                reviewer="semantic",
                model=self.model_name,
            )
            return SemanticReviewResult(ok=False, review=review, record=result.record)
        output = result.output
        review = ReviewResult(
            passed=output.passed,
            issues=list(output.issues),
            summary=output.summary,
            reviewer="semantic",
            model=self.model_name,
        )
        return SemanticReviewResult(ok=True, review=review, record=result.record)


__all__ = ["ReviewerAgent", "SemanticReviewResult"]
