from types import SimpleNamespace

import pytest

from app.agents.research import ResearchBranchResult
from app.crewai_workflow import CrewAIWorkflowError, _make_agent, _run_async, _task_model, split_csv


def test_split_csv_trims_and_drops_empty_values() -> None:
    assert split_csv("food, history, , nature ") == ["food", "history", "nature"]


def test_split_csv_handles_none_and_empty_string() -> None:
    assert split_csv(None) == []
    assert split_csv("") == []


def test_task_model_parses_pydantic_output_and_checks_expected_branch() -> None:
    task = SimpleNamespace(output=SimpleNamespace(pydantic={"branch": "attractions"}, raw="{}"))

    result = _task_model(
        task,
        ResearchBranchResult,
        "Attraction Research Agent",
        expected_branch="attractions",
    )

    assert result.branch == "attractions"
    assert result.ok is True


def test_task_model_rejects_wrong_research_branch() -> None:
    task = SimpleNamespace(output=SimpleNamespace(pydantic={"branch": "restaurants"}, raw="{}"))

    with pytest.raises(CrewAIWorkflowError, match="expected 'attractions'"):
        _task_model(
            task,
            ResearchBranchResult,
            "Attraction Research Agent",
            expected_branch="attractions",
        )


def test_task_model_rejects_missing_structured_output() -> None:
    task = SimpleNamespace(output=SimpleNamespace(pydantic=None, raw="not-json"))

    with pytest.raises(CrewAIWorkflowError, match="did not return valid"):
        _task_model(task, ResearchBranchResult, "Research Agent")


def test_run_async_executes_provider_coroutine() -> None:
    async def provider_call() -> str:
        return "ok"

    assert _run_async(provider_call()) == "ok"


@pytest.mark.asyncio
async def test_run_async_closes_coroutine_when_called_inside_event_loop() -> None:
    async def provider_call() -> str:
        return "never runs"

    coroutine = provider_call()
    with pytest.raises(RuntimeError, match="active event loop"):
        _run_async(coroutine)
    assert coroutine.cr_frame is None


def test_make_agent_uses_configured_iteration_limit() -> None:
    captured = {}

    def fake_agent(**kwargs):
        captured.update(kwargs)
        return kwargs

    _make_agent(
        fake_agent,
        role="Researcher",
        goal="Research reliably",
        backstory="A focused researcher",
        llm=object(),
        max_iter=3,
    )

    assert captured["max_iter"] == 3
    assert captured["allow_delegation"] is False
