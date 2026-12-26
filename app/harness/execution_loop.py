"""ExecutionLoop: invoke the model, dispatch tools, enforce budgets, and validate outputs."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Callable, Sequence
from uuid import uuid4

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import BaseTool
from pydantic import BaseModel, ValidationError

from app.core.exceptions import BudgetExceededError, StructuredOutputError
from app.core.logging import redact_text
from app.harness.budget_manager import BudgetManager
from app.harness.middleware import AgentCallContext, MiddlewareChain
from app.harness.tool_executor import ToolExecutor
from app.llm.protocol import extract_json_object, find_task_channel
from app.models.execution import (
    AgentExecutionRecord,
    AgentRunResult,
    AgentRunStatus,
    TokenUsage,
    ToolStatus,
    utcnow,
)

logger = logging.getLogger("tripmate.harness.loop")

_TRANSIENT_MODEL_HINTS = (
    "timeout",
    "timedout",
    "ratelimit",
    "rate_limit",
    "connection",
    "serviceunavailable",
    "overloaded",
    "apiconnection",
    "transient",
    "temporarily",
)


def _status_for_budget(exc: BudgetExceededError) -> AgentRunStatus:
    if exc.limit_name in {"duration", "model_call"}:
        return AgentRunStatus.TIME_EXCEEDED
    if exc.limit_name == "tokens":
        return AgentRunStatus.TOKEN_BUDGET_EXCEEDED
    if exc.limit_name == "tool_calls":
        return AgentRunStatus.TOOL_BUDGET_EXCEEDED
    return AgentRunStatus.MAX_STEPS_EXCEEDED


def _content_to_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict):
                text = part.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "\n".join(parts)
    return str(content or "")


def extract_llm_usage(response: Any) -> TokenUsage | None:
    """Accumulate tokens only when the provider response includes reliable usage metadata."""
    usage = getattr(response, "usage_metadata", None)
    if isinstance(usage, dict) and usage:
        prompt = int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
        completion = int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
        total = int(usage.get("total_tokens") or (prompt + completion))
        if prompt or completion or total:
            return TokenUsage(prompt_tokens=prompt, completion_tokens=completion, total_tokens=total)
    metadata = getattr(response, "response_metadata", None) or {}
    token_usage = metadata.get("token_usage") or metadata.get("usage")
    if isinstance(token_usage, dict) and token_usage:
        prompt = int(token_usage.get("prompt_tokens") or token_usage.get("input_tokens") or 0)
        completion = int(token_usage.get("completion_tokens") or token_usage.get("output_tokens") or 0)
        total = int(token_usage.get("total_tokens") or (prompt + completion))
        if prompt or completion or total:
            return TokenUsage(prompt_tokens=prompt, completion_tokens=completion, total_tokens=total)
    return None


def _is_transient_model_error(exc: Exception) -> bool:
    name = type(exc).__name__.lower()
    if any(blocked in name for blocked in ("authentication", "permission", "badrequest", "invalid", "notfound")):
        return False
    return any(hint in name for hint in _TRANSIENT_MODEL_HINTS)


def _describe_validation_error(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        parts: list[str] = []
        for error in exc.errors()[:5]:
            location = ".".join(str(part) for part in error.get("loc", ())) or "output"
            parts.append(f"{location}: {error.get('msg', 'invalid value')}")
        return ("Output validation failed: " + "; ".join(parts))[:500]
    message = getattr(exc, "message", None) or str(exc)
    return message[:500]


class ExecutionLoop:
    """Model/tool loop with explicit stopping conditions and execution records."""

    def __init__(
        self,
        llm: BaseChatModel,
        tool_executor: ToolExecutor | None,
        *,
        middleware: MiddlewareChain | None = None,
        max_model_repairs: int = 1,
        model_retry_backoff_seconds: float = 0.05,
        max_model_call_seconds: float = 90.0,
    ) -> None:
        self.llm = llm
        self.tool_executor = tool_executor
        self.middleware = middleware or MiddlewareChain()
        self.max_model_repairs = max(0, max_model_repairs)
        self.model_retry_backoff_seconds = max(0.0, model_retry_backoff_seconds)
        self.max_model_call_seconds = max(0.01, max_model_call_seconds)

    async def _invoke_model(self, model: Any, messages: list[BaseMessage], budget: BudgetManager) -> Any:
        max_attempts = 1 + max(0, budget.budget.max_llm_retries)
        last_exc: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            budget.check_time()
            remaining = budget.remaining_seconds()
            call_timeout = min(remaining, self.max_model_call_seconds)
            message_chars = sum(
                len(_content_to_text(getattr(message, "content", "")))
                for message in messages
            )
            call_started = time.perf_counter()
            logger.info(
                "model_call_started model=%s input_chars=%d timeout_seconds=%.2f attempt=%d",
                type(model).__name__,
                message_chars,
                call_timeout,
                attempt,
            )
            try:
                response = await asyncio.wait_for(model.ainvoke(messages), timeout=call_timeout)
                elapsed_ms = round((time.perf_counter() - call_started) * 1000, 3)
                response_chars = len(_content_to_text(getattr(response, "content", "")))
                usage = extract_llm_usage(response)
                response_metadata = getattr(response, "response_metadata", None) or {}
                finish_reason = response_metadata.get("finish_reason")
                logger.info(
                    "model_call_completed model=%s elapsed_ms=%.3f input_chars=%d output_chars=%d "
                    "finish_reason=%s prompt_tokens=%s completion_tokens=%s",
                    type(model).__name__,
                    elapsed_ms,
                    message_chars,
                    response_chars,
                    finish_reason,
                    usage.prompt_tokens if usage else None,
                    usage.completion_tokens if usage else None,
                )
                return response
            except (asyncio.TimeoutError, TimeoutError):
                elapsed_ms = round((time.perf_counter() - call_started) * 1000, 3)
                logger.warning(
                    "model_call_timed_out model=%s elapsed_ms=%.3f input_chars=%d timeout_seconds=%.2f",
                    type(model).__name__,
                    elapsed_ms,
                    message_chars,
                    call_timeout,
                )
                if remaining <= self.max_model_call_seconds:
                    raise BudgetExceededError(
                        "duration",
                        f"Task duration limit of {budget.budget.max_duration_seconds:g}s exceeded while calling the model.",
                        limit=budget.budget.max_duration_seconds,
                    )
                raise BudgetExceededError(
                    "model_call",
                    f"Model call timed out after {self.max_model_call_seconds:g}s (per-call limit).",
                    limit=self.max_model_call_seconds,
                )
            except BudgetExceededError:
                raise
            except Exception as exc:
                last_exc = exc
                if attempt >= max_attempts or not _is_transient_model_error(exc):
                    raise
                logger.warning("transient model error type=%s attempt=%d/%d", type(exc).__name__, attempt, max_attempts)
            if attempt < max_attempts:
                backoff = min(self.model_retry_backoff_seconds * attempt, max(0.0, budget.remaining_seconds()))
                if backoff > 0:
                    await asyncio.sleep(backoff)
        raise last_exc or RuntimeError("model invocation failed")

    async def run(
        self,
        *,
        agent_name: str,
        system_prompt: str,
        input_text: str,
        run_id: str,
        budget: BudgetManager,
        tools: Sequence[BaseTool] | None = None,
        allowed_tools: Sequence[str] | None = None,
        output_schema: type[BaseModel] | None = None,
        result_validator: Callable[[BaseModel], str | None] | None = None,
        max_output_tokens: int | None = None,
    ) -> AgentRunResult:
        started_at = utcnow()
        started = time.perf_counter()
        agent_context = AgentCallContext(
            run_id=run_id,
            agent_name=agent_name,
            task_channel=find_task_channel(system_prompt),
        )
        await self.middleware.before_agent(agent_context)

        messages: list[BaseMessage] = [
            SystemMessage(content=system_prompt),
            HumanMessage(content=input_text),
        ]
        if tools:
            model: Any = self.llm.bind_tools(list(tools))
        elif output_schema is not None and max_output_tokens is not None:
            model = self.llm.bind(max_tokens=max_output_tokens)
        else:
            model = self.llm

        status = AgentRunStatus.COMPLETED
        error_type: str | None = None
        error_message: str | None = None
        output: Any = None
        final_text: str | None = None
        tool_results = []
        steps = 0
        repair_count = 0

        try:
            while True:
                try:
                    budget.consume_step()
                except BudgetExceededError as exc:
                    status = _status_for_budget(exc)
                    error_type = type(exc).__name__
                    error_message = exc.message
                    break
                steps += 1

                try:
                    response = await self._invoke_model(model, messages, budget)
                except BudgetExceededError as exc:
                    status = _status_for_budget(exc)
                    error_type = type(exc).__name__
                    error_message = exc.message
                    break
                except Exception as exc:
                    status = AgentRunStatus.MODEL_ERROR
                    error_type = type(exc).__name__
                    error_message = f"Model invocation failed ({type(exc).__name__})."
                    logger.warning("model invocation failed: %s", type(exc).__name__)
                    break

                if not isinstance(response, AIMessage):
                    response = AIMessage(content=_content_to_text(getattr(response, "content", "")))

                usage = extract_llm_usage(response)
                if usage is not None:
                    try:
                        budget.add_tokens(usage)
                    except BudgetExceededError as exc:
                        status = _status_for_budget(exc)
                        error_type = type(exc).__name__
                        error_message = exc.message
                        break

                tool_calls = list(getattr(response, "tool_calls", None) or [])
                if tool_calls:
                    if self.tool_executor is None or not tools:
                        status = AgentRunStatus.MODEL_ERROR
                        error_type = "ToolExecutionError"
                        error_message = "Model requested tools but none are available for this task."
                        break
                    messages.append(response)
                    halted = False
                    for call in tool_calls:
                        try:
                            budget.check_time()
                        except BudgetExceededError as exc:
                            status = _status_for_budget(exc)
                            error_type = type(exc).__name__
                            error_message = exc.message
                            halted = True
                            break
                        name = str(call.get("name") or "")
                        args = call.get("args") if isinstance(call.get("args"), dict) else {}
                        call_id = str(call.get("id") or f"call_{uuid4().hex[:12]}")
                        result = await self.tool_executor.execute(
                            agent_name=agent_name,
                            tool_name=name,
                            arguments=args,
                            run_id=run_id,
                            allowed_tools=allowed_tools,
                            budget=budget,
                            call_id=call_id,
                        )
                        tool_results.append(result)
                        if result.status is ToolStatus.BUDGET_EXCEEDED:
                            status = (
                                AgentRunStatus.TIME_EXCEEDED
                                if result.error_type == "budget_duration"
                                else AgentRunStatus.TOOL_BUDGET_EXCEEDED
                            )
                            error_type = result.error_type
                            error_message = result.error_message
                            halted = True
                            break
                        messages.append(
                            ToolMessage(
                                content=result.to_message_content(),
                                tool_call_id=call_id,
                                name=name or "unknown",
                            )
                        )
                    if halted:
                        break
                    continue

                text = _content_to_text(response.content)
                final_text = text
                if output_schema is None:
                    status = AgentRunStatus.COMPLETED
                    break

                try:
                    payload = extract_json_object(text)
                    candidate = output_schema.model_validate(payload)
                    if result_validator is not None:
                        validation_error = result_validator(candidate)
                        if validation_error:
                            raise ValueError(validation_error)
                except (StructuredOutputError, ValidationError, ValueError) as exc:
                    repair_count += 1
                    error_type = type(exc).__name__
                    error_message = redact_text(_describe_validation_error(exc), max_length=500)
                    if repair_count > self.max_model_repairs:
                        status = AgentRunStatus.INVALID_OUTPUT
                        output = None
                        break
                    messages.append(response)
                    messages.append(
                        HumanMessage(
                            content=(
                                "Your previous response could not be accepted: "
                                f"{error_message}\n"
                                "Reply with ONLY a corrected JSON object that satisfies the schema and constraints."
                            )
                        )
                    )
                    continue
                output = candidate
                status = AgentRunStatus.COMPLETED
                error_type = None
                error_message = None
                break
        except Exception as exc:  # last-resort safety net; records still returned
            status = AgentRunStatus.MODEL_ERROR
            error_type = type(exc).__name__
            error_message = f"Agent execution failed ({type(exc).__name__})."
            logger.exception("unexpected agent execution error")

        ended_at = utcnow()
        duration_ms = round((time.perf_counter() - started) * 1000, 3)
        if status is AgentRunStatus.COMPLETED and output is not None:
            output_summary = f"{type(output).__name__} validated"
        elif final_text:
            output_summary = redact_text(final_text, max_length=300)
        else:
            output_summary = None
        record = AgentExecutionRecord(
            run_id=run_id,
            agent_name=agent_name,
            status=status,
            started_at=started_at,
            ended_at=ended_at,
            duration_ms=duration_ms,
            steps=steps,
            tool_calls=len(tool_results),
            token_usage=budget.token_usage,
            error_type=error_type,
            error_message=error_message,
            output_summary=output_summary,
        )
        await self.middleware.after_agent(agent_context, record)
        return AgentRunResult(
            run_id=run_id,
            agent_name=agent_name,
            status=status,
            output=output if status is AgentRunStatus.COMPLETED else None,
            final_text=final_text,
            tool_results=tool_results,
            record=record,
            error_message=error_message,
        )
