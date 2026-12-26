from __future__ import annotations

from langchain_core.messages import AIMessage, HumanMessage

from app.harness.agent_executor import AgentExecutor
from app.harness.tool_executor import ToolExecutor
from app.harness.tool_registry import ToolRegistry, ToolSpec
from app.models.execution import AgentRunStatus, ToolStatus
from pydantic import BaseModel, Field
from tests.helpers import ScriptedChatModel


class EchoInput(BaseModel):
    text: str = Field(min_length=1)


class Answer(BaseModel):
    value: int


def build_executor(
    model,
    *,
    max_steps: int = 4,
    max_tool_calls: int = 6,
    max_duration: float = 10.0,
    max_tokens: int | None = None,
    max_llm_retries: int = 1,
    max_model_call_seconds: float = 10.0,
) -> AgentExecutor:
    registry = ToolRegistry()

    async def echo(args: EchoInput):
        return {"echo": args.text}

    registry.register(ToolSpec("echo", "Echo", EchoInput, echo, allowed_agents=frozenset({"tester"})))
    tool_executor = ToolExecutor(
        registry, default_timeout_seconds=1.0, default_max_retries=0, retry_backoff_seconds=0.0
    )
    return AgentExecutor(
        model,
        registry,
        tool_executor,
        default_max_steps=max_steps,
        default_max_tool_calls=max_tool_calls,
        default_max_duration_seconds=max_duration,
        default_max_tokens=max_tokens,
        default_max_llm_retries=max_llm_retries,
        model_retry_backoff_seconds=0.0,
        max_model_call_seconds=max_model_call_seconds,
    )


def tool_call(name: str = "echo", args: dict | None = None, call_id: str = "c1") -> dict:
    return {"name": name, "args": args if args is not None else {"text": "x"}, "id": call_id, "type": "tool_call"}


async def run_tools(executor: AgentExecutor, run_id: str = "run"):
    return await executor.run_tools(
        agent_name="tester",
        task_channel="research",
        system_prompt="test system",
        input_text="test input",
        allowed_tools=["echo"],
        run_id=run_id,
    )


async def test_tool_loop_success_and_record():
    model = ScriptedChatModel(
        script=[
            AIMessage(content="", tool_calls=[tool_call()]),
            AIMessage(content="all done"),
        ]
    )
    executor = build_executor(model)
    result = await run_tools(executor)
    assert result.ok and result.status is AgentRunStatus.COMPLETED
    assert result.final_text == "all done"
    assert result.record.steps == 2
    assert result.record.tool_calls == 1
    assert result.record.ok
    assert result.tool_results[0].status is ToolStatus.SUCCESS
    assert result.tool_results[0].data == {"echo": "x"}
    assert model.bound_tools == [["echo"]]
    # second model call must include the tool result message
    second_call = model.calls[1]
    assert any("ToolMessage" in type(message).__name__ for message in second_call)
    assert any("all done" not in str(message.content) for message in second_call)


async def test_step_limit_fails_clearly():
    def always_tool(messages):
        return AIMessage(content="", tool_calls=[tool_call(call_id=f"c{len(messages)}")])

    model = ScriptedChatModel(responder=always_tool)
    executor = build_executor(model, max_steps=2)
    result = await run_tools(executor)
    assert result.status is AgentRunStatus.MAX_STEPS_EXCEEDED
    assert not result.ok
    assert result.record.steps == 2
    assert "Maximum agent steps (2)" in (result.error_message or "")
    assert len(result.tool_results) == 2


async def test_tool_call_budget_stops_execution():
    def two_tools(messages):
        return AIMessage(
            content="",
            tool_calls=[tool_call(call_id="a1"), tool_call(call_id="a2")],
        )

    model = ScriptedChatModel(responder=two_tools)
    executor = build_executor(model, max_tool_calls=1)
    result = await run_tools(executor)
    assert result.status is AgentRunStatus.TOOL_BUDGET_EXCEEDED
    assert result.record.steps == 1
    assert len(result.tool_results) == 2
    assert result.tool_results[0].status is ToolStatus.SUCCESS
    assert result.tool_results[1].status is ToolStatus.BUDGET_EXCEEDED


async def test_model_cannot_call_tool_outside_agent_allowlist():
    registry = ToolRegistry()
    secret_calls: list[int] = []

    async def echo(args: EchoInput):
        return {"echo": args.text}

    async def secret(args: EchoInput):
        secret_calls.append(1)
        return {"secret": args.text}

    registry.register(ToolSpec("echo", "Echo", EchoInput, echo, allowed_agents=frozenset({"tester"})))
    registry.register(ToolSpec("secret", "Secret", EchoInput, secret, allowed_agents=frozenset({"other"})))
    tool_executor = ToolExecutor(registry, default_timeout_seconds=1.0, default_max_retries=0)
    model = ScriptedChatModel(
        script=[
            AIMessage(content="", tool_calls=[tool_call("secret", {"text": "x"}, "s1")]),
            AIMessage(content="recovered"),
        ]
    )
    executor = AgentExecutor(
        model,
        registry,
        tool_executor,
        default_max_steps=4,
        default_max_tool_calls=4,
        default_max_duration_seconds=10.0,
    )
    result = await executor.run_tools(
        agent_name="tester",
        task_channel="research",
        system_prompt="test",
        input_text="test",
        allowed_tools=["echo", "secret"],
        run_id="run",
    )
    assert result.ok
    assert model.bound_tools == [["echo"]]  # secret is never advertised to this agent
    assert result.tool_results[0].status is ToolStatus.DENIED
    assert secret_calls == []


async def test_unknown_and_invalid_tools_are_observable_and_not_executed():
    model = ScriptedChatModel(
        script=[
            AIMessage(
                content="",
                tool_calls=[
                    tool_call("missing_tool", {}, "u1"),
                    tool_call("echo", {}, "u2"),
                ],
            ),
            AIMessage(content="recovered"),
        ]
    )
    executor = build_executor(model)
    result = await run_tools(executor)
    assert result.ok
    statuses = [item.status for item in result.tool_results]
    assert statuses == [ToolStatus.NOT_FOUND, ToolStatus.INVALID_ARGUMENTS]
    assert result.record.tool_calls == 2
    # the model received the typed errors as tool messages
    tool_messages = [m for m in model.calls[1] if type(m).__name__ == "ToolMessage"]
    assert len(tool_messages) == 2
    assert "error" in tool_messages[0].content


async def test_structured_output_repair_then_success():
    model = ScriptedChatModel(
        script=[AIMessage(content="not-json"), AIMessage(content='{"value": 7}')]
    )
    executor = build_executor(model)
    result = await executor.run_structured(
        agent_name="tester",
        task_channel="plan_itinerary",
        system_prompt="test system",
        input_text="test input",
        schema=Answer,
        run_id="run",
    )
    assert result.ok
    assert isinstance(result.output, Answer) and result.output.value == 7
    assert result.record.steps == 2
    assert "Answer validated" in (result.record.output_summary or "")
    assert any(isinstance(message, HumanMessage) for message in model.calls[1])


async def test_structured_output_invalid_after_repair_limit():
    model = ScriptedChatModel(script=[AIMessage(content="no"), AIMessage(content="still no")])
    executor = build_executor(model)
    result = await executor.run_structured(
        agent_name="tester",
        task_channel="plan_itinerary",
        system_prompt="system",
        input_text="input",
        schema=Answer,
        run_id="run",
    )
    assert result.status is AgentRunStatus.INVALID_OUTPUT
    assert result.output is None
    assert result.record.steps == 2
    assert "JSON" in (result.error_message or "") or "validation" in (result.error_message or "").lower()


async def test_result_validator_can_reject_output():
    model = ScriptedChatModel(script=[AIMessage(content='{"value": 1}'), AIMessage(content='{"value": 2}')])
    executor = build_executor(model)
    calls = {"count": 0}

    def validator(answer: Answer):
        if answer.value < 2:
            return "value must be at least 2"
        return None

    result = await executor.run_structured(
        agent_name="tester",
        task_channel="plan_itinerary",
        system_prompt="system",
        input_text="input",
        schema=Answer,
        run_id="run",
        result_validator=validator,
    )
    assert result.ok and result.output.value == 2
    assert result.record.steps == 2


async def test_token_budget_uses_reported_usage_only():
    usage_message = AIMessage(
        content='{"value": 1}',
        usage_metadata={"input_tokens": 60, "output_tokens": 40, "total_tokens": 100},
    )
    model = ScriptedChatModel(script=[usage_message])
    executor = build_executor(model, max_tokens=50)
    result = await executor.run_structured(
        agent_name="tester",
        task_channel="plan_itinerary",
        system_prompt="system",
        input_text="input",
        schema=Answer,
        run_id="run",
    )
    assert result.status is AgentRunStatus.TOKEN_BUDGET_EXCEEDED
    assert result.record.token_usage is not None
    assert result.record.token_usage.total_tokens == 100

    # No usage metadata -> no invented tokens, and the token limit is not triggered.
    model_no_usage = ScriptedChatModel(script=[AIMessage(content='{"value": 1}')])
    executor_no_usage = build_executor(model_no_usage, max_tokens=1)
    ok_result = await executor_no_usage.run_structured(
        agent_name="tester",
        task_channel="plan_itinerary",
        system_prompt="system",
        input_text="input",
        schema=Answer,
        run_id="run",
    )
    assert ok_result.ok
    assert ok_result.record.token_usage is None


async def test_time_limit_fails_with_time_exceeded():
    model = ScriptedChatModel(script=[AIMessage(content='{"value": 1}')], delay=0.3)
    executor = build_executor(model, max_duration=0.05)
    result = await executor.run_structured(
        agent_name="tester",
        task_channel="plan_itinerary",
        system_prompt="system",
        input_text="input",
        schema=Answer,
        run_id="run",
    )
    assert result.status is AgentRunStatus.TIME_EXCEEDED
    assert "duration limit" in (result.error_message or "")


async def test_model_call_timeout_is_independent_of_task_duration():
    model = ScriptedChatModel(script=[AIMessage(content='{"value": 1}')], delay=0.3)
    executor = build_executor(model, max_duration=10.0, max_model_call_seconds=0.05)
    result = await executor.run_structured(
        agent_name="tester",
        task_channel="plan_itinerary",
        system_prompt="system",
        input_text="input",
        schema=Answer,
        run_id="run",
    )
    assert result.status is AgentRunStatus.TIME_EXCEEDED
    assert "Model call timed out after 0.05s" in (result.error_message or "")


async def test_model_error_is_safe_and_transient_error_retried():
    def failing(messages):
        raise RuntimeError("secret-provider-detail")

    model = ScriptedChatModel(responder=failing)
    executor = build_executor(model)
    result = await executor.run_structured(
        agent_name="tester",
        task_channel="plan_itinerary",
        system_prompt="system",
        input_text="input",
        schema=Answer,
        run_id="run",
    )
    assert result.status is AgentRunStatus.MODEL_ERROR
    assert result.record.error_type == "RuntimeError"
    assert "secret-provider-detail" not in (result.error_message or "")

    attempts = {"count": 0}

    def transient_then_ok(messages):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise ConnectionError("temporary network issue")
        return AIMessage(content='{"value": 3}')

    model2 = ScriptedChatModel(responder=transient_then_ok)
    executor2 = build_executor(model2, max_llm_retries=1)
    ok = await executor2.run_structured(
        agent_name="tester",
        task_channel="plan_itinerary",
        system_prompt="system",
        input_text="input",
        schema=Answer,
        run_id="run",
    )
    assert ok.ok and ok.output.value == 3
    assert attempts["count"] == 2
    assert ok.record.steps == 1
