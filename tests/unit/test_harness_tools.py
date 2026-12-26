from __future__ import annotations

import asyncio
import json
import logging

import pytest
from pydantic import BaseModel, Field

from app.core.exceptions import (
    BudgetExceededError,
    DuplicateToolError,
    ProviderTimeoutError,
    ToolNotAllowedError,
    ToolNotFoundError,
    ToolUnavailableError,
)
from app.core.logging import SecretRedactionFilter, redact_mapping, redact_text
from app.harness.budget_manager import BudgetManager, ExecutionBudget, replanning_allowed
from app.harness.context_manager import ContextManager
from app.harness.middleware import MiddlewareChain, TraceMiddleware
from app.harness.tool_executor import ToolExecutor
from app.harness.tool_registry import ToolRegistry, ToolSpec
from app.models.execution import TokenUsage, ToolStatus


class EchoInput(BaseModel):
    text: str = Field(min_length=1)


class NumberInput(BaseModel):
    value: int


def make_registry(calls: list | None = None, *, allowed=None, available: bool = True, fail_with=None):
    registry = ToolRegistry()
    calls = calls if calls is not None else []

    async def echo(args: EchoInput):
        calls.append(args.text)
        if fail_with is not None:
            raise fail_with
        return {"echo": args.text}

    registry.register(
        ToolSpec(
            name="echo",
            description="Echo text",
            args_schema=EchoInput,
            handler=echo,
            allowed_agents=allowed,
            available=available,
        )
    )
    return registry


def make_executor(registry: ToolRegistry, **kwargs) -> ToolExecutor:
    kwargs.setdefault("default_timeout_seconds", 1.0)
    kwargs.setdefault("default_max_retries", 0)
    kwargs.setdefault("retry_backoff_seconds", 0.0)
    return ToolExecutor(registry, **kwargs)


def test_registry_registration_lookup_and_duplicates():
    registry = make_registry()
    assert "echo" in registry and len(registry) == 1
    assert registry.get("echo").name == "echo"
    with pytest.raises(DuplicateToolError):
        registry.register(registry.get("echo"))
    registry.register(registry.get("echo"), replace=True)
    with pytest.raises(ToolNotFoundError):
        registry.get("missing")


def test_registry_permissions_and_availability():
    registry = make_registry(allowed=frozenset({"research"}))
    assert registry.resolve("research", "echo").name == "echo"
    with pytest.raises(ToolNotAllowedError):
        registry.resolve("planner", "echo")
    with pytest.raises(ToolNotAllowedError):
        registry.resolve("research", "echo", allowed_tools=["other"])
    with pytest.raises(ToolNotFoundError):
        registry.resolve("research", "nope")
    unavailable = make_registry(available=False)
    with pytest.raises(ToolUnavailableError):
        unavailable.resolve("any", "echo")
    assert unavailable.names(agent_name="research") == []


def test_registry_exposes_only_authorized_langchain_tools():
    registry = make_registry(allowed=frozenset({"research"}))
    tools = registry.to_langchain_tools("research", ["echo"])
    assert [tool.name for tool in tools] == ["echo"]
    assert tools[0].args_schema is EchoInput
    assert registry.to_langchain_tools("planner") == []
    assert registry.to_langchain_tools("research", ["other"]) == []
    metadata = registry.metadata()
    assert metadata[0]["name"] == "echo"
    assert metadata[0]["allowed_agents"] == ["research"]


async def test_executor_success_and_record():
    calls: list[str] = []
    trace = TraceMiddleware()
    observed = []
    registry = make_registry(calls)
    executor = make_executor(
        registry,
        middleware=MiddlewareChain([trace]),
        on_record=observed.append,
    )
    result = await executor.execute(
        agent_name="research",
        tool_name="echo",
        arguments={"text": "hello"},
        run_id="run-1",
        call_id="call-1",
    )
    assert result.status is ToolStatus.SUCCESS and result.ok
    assert result.data == {"echo": "hello"}
    assert result.attempts == 1
    assert result.call_id == "call-1"
    assert result.duration_ms >= 0
    assert calls == ["hello"]
    assert trace.tool_results == [result]
    assert observed == [result]
    payload = json.loads(result.to_message_content())
    assert payload["ok"] is True and payload["data"] == {"echo": "hello"}


async def test_executor_invalid_arguments_do_not_execute():
    calls: list[str] = []
    executor = make_executor(make_registry(calls))
    result = await executor.execute(
        agent_name="research", tool_name="echo", arguments={"text": ""}, run_id="r"
    )
    assert result.status is ToolStatus.INVALID_ARGUMENTS
    assert result.attempts == 0
    assert "Invalid tool arguments" in (result.error_message or "")
    assert calls == []


async def test_executor_unknown_and_unauthorized_do_not_execute():
    calls: list[str] = []
    registry = make_registry(calls, allowed=frozenset({"research"}))
    executor = make_executor(registry)
    unknown = await executor.execute(agent_name="research", tool_name="nope", arguments={}, run_id="r")
    assert unknown.status is ToolStatus.NOT_FOUND
    denied = await executor.execute(agent_name="planner", tool_name="echo", arguments={"text": "x"}, run_id="r")
    assert denied.status is ToolStatus.DENIED
    not_allowlisted = await executor.execute(
        agent_name="research", tool_name="echo", arguments={"text": "x"}, run_id="r", allowed_tools=["other"]
    )
    assert not_allowlisted.status is ToolStatus.DENIED
    assert calls == []


async def test_executor_transient_retry_success_and_exhaustion():
    attempts = {"count": 0}

    registry = ToolRegistry()

    async def flaky(args: EchoInput):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise ProviderTimeoutError("temporary provider timeout")
        return {"echo": args.text}

    registry.register(ToolSpec("flaky", "Flaky tool", EchoInput, flaky))
    executor = make_executor(registry, default_max_retries=1)
    result = await executor.execute(agent_name="research", tool_name="flaky", arguments={"text": "x"}, run_id="r")
    assert result.status is ToolStatus.SUCCESS
    assert result.attempts == 2
    assert attempts["count"] == 2

    executor_no_retry = make_executor(registry, default_max_retries=0)
    attempts["count"] = 0
    # first attempt of this new call is deterministic: call 1 raises
    result = await executor_no_retry.execute(agent_name="research", tool_name="flaky", arguments={"text": "x"}, run_id="r")
    assert result.status is ToolStatus.ERROR
    assert result.attempts == 1
    assert result.error_type == "ProviderTimeoutError"


async def test_executor_timeout_and_non_retryable_error():
    registry = ToolRegistry()

    async def slow(args: EchoInput):
        await asyncio.sleep(0.2)
        return {"echo": args.text}

    async def broken(args: EchoInput):
        raise ValueError("secret internal detail")

    registry.register(ToolSpec("slow", "Slow tool", EchoInput, slow))
    registry.register(ToolSpec("broken", "Broken tool", EchoInput, broken))
    executor = make_executor(registry, default_timeout_seconds=0.02)
    timeout = await executor.execute(agent_name="research", tool_name="slow", arguments={"text": "x"}, run_id="r")
    assert timeout.status is ToolStatus.TIMEOUT
    assert timeout.attempts == 1
    assert "timed out" in (timeout.error_message or "")
    failed = await executor.execute(agent_name="research", tool_name="broken", arguments={"text": "x"}, run_id="r")
    assert failed.status is ToolStatus.ERROR
    assert failed.attempts == 1
    assert failed.error_type == "ValueError"
    assert "secret internal detail" not in (failed.error_message or "")


async def test_executor_budget_limit_and_unavailable():
    calls: list[str] = []
    registry = make_registry(calls)
    executor = make_executor(registry)
    budget = BudgetManager(ExecutionBudget(max_steps=3, max_tool_calls=0, max_duration_seconds=10))
    budget.start()
    result = await executor.execute(
        agent_name="research", tool_name="echo", arguments={"text": "x"}, run_id="r", budget=budget
    )
    assert result.status is ToolStatus.BUDGET_EXCEEDED
    assert result.error_type == "budget_tool_calls"
    assert calls == []

    unavailable = make_executor(make_registry(calls, available=False))
    result = await unavailable.execute(agent_name="research", tool_name="echo", arguments={"text": "x"}, run_id="r")
    assert result.status is ToolStatus.UNAVAILABLE


async def test_middleware_can_deny_a_tool_call_before_execution():
    calls: list[str] = []
    registry = make_registry(calls)

    class DenyMiddleware:
        async def before_tool(self, context):
            raise ToolNotAllowedError("blocked by policy middleware")

    executor = make_executor(registry, middleware=MiddlewareChain([DenyMiddleware()]))
    result = await executor.execute(
        agent_name="research", tool_name="echo", arguments={"text": "x"}, run_id="r"
    )
    assert result.status is ToolStatus.DENIED
    assert "blocked by policy" in (result.error_message or "")
    assert calls == []


def test_log_redaction_helpers():
    redacted = redact_mapping({"api_key": "super-secret", "prompt": "x" * 1000})
    assert redacted["api_key"] == "***"
    assert "truncated" in redacted["prompt"]
    assert redact_text("token=abc123", secrets=["abc123"]) == "token=***"
    assert "super-secret" not in redact_text(
        "GET https://restapi.amap.com/v3/weather?city=北京&key=super-secret&output=JSON"
    )
    assert len(redact_text("y" * 5000)) < 1100


def test_log_filter_redacts_key_query_parameters(monkeypatch):
    monkeypatch.setenv("AMAP_API_KEY", "amap-secret-value")
    record = logging.LogRecord(
        name="httpx",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="HTTP Request: GET %s",
        args=("https://restapi.amap.com/v3/weather?city=北京&key=amap-secret-value",),
        exc_info=None,
    )
    assert SecretRedactionFilter().filter(record) is True
    rendered = record.getMessage()
    assert "amap-secret-value" not in rendered
    assert "key=***" in rendered


def test_budget_manager_limits_and_tokens():
    now = {"value": 0.0}
    budget = BudgetManager(
        ExecutionBudget(max_steps=2, max_tool_calls=1, max_duration_seconds=10, max_tokens=100),
        clock=lambda: now["value"],
    )
    budget.start()
    assert budget.consume_step() == 1 and budget.consume_step() == 2
    with pytest.raises(BudgetExceededError) as exc:
        budget.consume_step()
    assert exc.value.limit_name == "steps"
    budget.consume_tool_call()
    with pytest.raises(BudgetExceededError) as exc:
        budget.consume_tool_call()
    assert exc.value.limit_name == "tool_calls"
    assert budget.add_tokens(None) is None
    assert budget.tokens == 0
    budget.add_tokens(TokenUsage(prompt_tokens=60, completion_tokens=40, total_tokens=100))
    assert budget.tokens == 100
    with pytest.raises(BudgetExceededError) as exc:
        budget.add_tokens(TokenUsage(prompt_tokens=1, completion_tokens=0, total_tokens=1))
    assert exc.value.limit_name == "tokens"
    assert budget.tokens == 101
    now["value"] = 11.0
    with pytest.raises(BudgetExceededError) as exc:
        budget.check_time()
    assert exc.value.limit_name == "duration"
    assert budget.usage().steps == 2 and budget.usage().tool_calls == 1
    assert budget.can_replan(0) and budget.can_replan(1) and not budget.can_replan(2)
    assert replanning_allowed(0, 2) and not replanning_allowed(2, 2)
    assert not replanning_allowed(0, 0)


def test_context_manager_preserves_constraints_when_truncating(sample_request):
    big_research = {
        "attractions": [
            {"place_id": f"p{i}", "name": "X" * 50, "description": "Y" * 200} for i in range(400)
        ],
        "restaurants": [{"place_id": f"r{i}", "name": "Food"} for i in range(150)],
        "warnings": ["w"] * 50,
    }
    manager = (
        ContextManager(original_constraints=sample_request, max_chars=4000)
        .set_task({"instruction": "plan"})
        .set_research(big_research)
        .set_execution_summary(["step 1", "step 2"])
        .set_extra("noise", "Z" * 20000)
    )
    payload = manager.build_payload()
    assert payload["original_constraints"] == sample_request.model_dump(mode="json")
    assert payload["task"] == {"instruction": "plan"}
    assert payload.get("_context_truncated") and "research" in payload["_context_truncated"]
    assert len(payload["research"]["attractions"]) < 400
    assert "research" in manager.truncated_sections
    assert len(manager.to_prompt_text()) <= 5200  # small allowance for the INPUT_JSON prefix
    assert "budget_basis" in manager.to_prompt_text()
    assert sample_request.destinations[0] in manager.to_prompt_text()


def test_context_manager_keeps_original_constraints_even_if_alone_too_big(sample_request):
    manager = ContextManager(original_constraints=sample_request, max_chars=50)
    payload = manager.build_payload()
    assert payload["original_constraints"] == sample_request.model_dump(mode="json")
    assert manager.truncated_sections == []


def test_context_manager_trims_feedback_tail(sample_request):
    issues = [
        {"severity": "error", "category": "budget", "description": "issue " + "A" * 100}
        for _ in range(20)
    ]
    manager = ContextManager(original_constraints=sample_request, max_chars=600)
    manager.set_feedback(issues)
    payload = manager.build_payload()
    assert payload["original_constraints"] == sample_request.model_dump(mode="json")
    assert len(payload["reviewer_feedback"]) == 1
    assert "reviewer_feedback" in manager.truncated_sections
