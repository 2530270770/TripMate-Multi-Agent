from __future__ import annotations

from types import SimpleNamespace

from app.agents.reviewer import ReviewerAgent
from app.models.execution import AgentExecutionRecord, AgentRunStatus
from app.models.review import IssueSeverity, ReviewResult
from app.models.travel import ResearchBundle
from app.services.planning import assemble_plan, compose_plan_draft
from app.services.providers import MockTravelProvider


class FailedStructuredExecutor:
    llm = SimpleNamespace(model_name="test-model")

    async def run_structured(self, **kwargs):
        return SimpleNamespace(
            ok=False,
            status=AgentRunStatus.MODEL_ERROR,
            error_message="model endpoint unavailable",
            record=AgentExecutionRecord(
                run_id="review-unavailable",
                agent_name="reviewer",
                status=AgentRunStatus.MODEL_ERROR,
                error_type="ConnectionError",
                error_message="model endpoint unavailable",
            ),
        )


async def test_reviewer_marks_unavailable_semantic_review_as_blocking(sample_request):
    provider = MockTravelProvider()
    attractions = []
    restaurants = []
    for destination in sample_request.destinations:
        attractions.extend(
            await provider.search_attractions(destination, sample_request.interests, limit=5)
        )
        restaurants.extend(
            await provider.search_restaurants(destination, sample_request.interests, limit=4)
        )
    research = ResearchBundle(attractions=attractions, restaurants=restaurants)
    draft = compose_plan_draft(sample_request, research)
    plan = assemble_plan(draft, sample_request, research)
    deterministic = ReviewResult(passed=True, issues=[], summary="Deterministic checks passed.")

    reviewer = ReviewerAgent(FailedStructuredExecutor())
    result = await reviewer.review(
        request=sample_request,
        plan=plan,
        deterministic_review=deterministic,
    )

    assert result.ok is False
    assert result.review.passed is False
    assert result.review.issues
    assert result.review.issues[0].severity is IssueSeverity.ERROR
    assert "语义审核未完成" in result.review.issues[0].description
    assert result.record.status is AgentRunStatus.MODEL_ERROR
