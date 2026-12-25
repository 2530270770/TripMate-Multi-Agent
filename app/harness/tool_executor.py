"""Governed tool execution: authorization, validation, budget, timeout, retries, normalization."""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from typing import Any, Callable, Sequence

from pydantic import BaseModel, ValidationError

from app.core.exceptions import (
    BudgetExceededError,
    ToolNotAllowedError,
    ToolNotFoundError,
    ToolUnavailableError,
    TransientProviderError,
    TripMateError,
)
from app.harness.budget_manager import BudgetManager
from app.harness.middleware import MiddlewareChain, ToolCallContext
from app.harness.tool_registry import ToolRegistry, ToolSpec
from app.models.execution import ToolExecutionResult, ToolStatus, utcnow

logger = logging.getLogger("tripmate.harness.tools")


def to_jsonable(value: Any) -> Any:
    """Convert Pydantic models / nested structures into JSON-serializable data."""
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, dict):
        return {str(key): to_jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [to_jsonable(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _validation_message(exc: ValidationError) -> str:
    parts: list[str] = []
    for error in exc.errors()[:5]:
        location = ".".join(str(part) for part in error.get("loc", ())) or "arguments"
        parts.append(f"{location}: {error.get('msg', 'invalid value')}")
    return "Invalid tool arguments: " + "; ".join(parts)


class ToolExecutor:
    """The only path from agents to tool handlers."""

    def __init__(
        self,
        registry: ToolRegistry,
        *,
        middleware: MiddlewareChain | None = None,
        default_timeout_seconds: float = 10.0,
        default_max_retries: int = 1,
        retry_backoff_seconds: float = 0.05,
        on_record: Callable[[ToolExecutionResult], None] | None = None,
    ) -> None:
        self.registry = registry
        self.middleware = middleware or MiddlewareChain()
        self.default_timeout_seconds = default_timeout_seconds
        self.default_max_retries = max(0, default_max_retries)
        self.retry_backoff_seconds = max(0.0, retry_backoff_seconds)
        self._on_record = on_record

    async def execute(
        self,
        *,
        agent_name: str,
        tool_name: str,
        arguments: Any,
        run_id: str,
        allowed_tools: Sequence[str] | None = None,
        budget: BudgetManager | None = None,
        call_id: str | None = None,
    ) -> ToolExecutionResult:
        started_at = utcnow()
        started = time.perf_counter()
        argument_dict: dict[str, Any] = arguments if isinstance(arguments, dict) else {}
        context = ToolCallContext(
            run_id=run_id,
            agent_name=agent_name,
            tool_name=tool_name,
            arguments=argument_dict,
            call_id=call_id,
        )

        def build(
            status: ToolStatus,
            *,
            data: Any = None,
            error_type: str | None = None,
            error_message: str | None = None,
            attempts: int = 0,
        ) -> ToolExecutionResult:
            result = ToolExecutionResult(
                call_id=call_id or ToolExecutionResult(run_id=run_id, agent_name=agent_name, tool_name=tool_name, status=status).call_id,
                run_id=run_id,
                agent_name=agent_name,
                tool_name=tool_name,
                status=status,
                data=data,
                error_type=error_type,
                error_message=error_message,
                attempts=attempts,
                duration_ms=round((time.perf_counter() - started) * 1000, 3),
                started_at=started_at,
                ended_at=utcnow(),
            )
            return result

        async def finish(result: ToolExecutionResult) -> ToolExecutionResult:
            await self.middleware.after_tool(context, result)
            if result.status is not ToolStatus.SUCCESS:
                await self.middleware.on_tool_error(context, result)
            if self._on_record is not None:
                try:
                    self._on_record(result)
                except Exception:  # pragma: no cover - observer must not break execution
                    logger.exception("tool record callback failed")
            return result

        # 1. Resolve + authorization
        try:
            spec: ToolSpec = self.registry.resolve(agent_name, tool_name, allowed_tools)
        except ToolNotFoundError as exc:
            return await finish(build(ToolStatus.NOT_FOUND, error_type="ToolNotFoundError", error_message=exc.message))
        except ToolNotAllowedError as exc:
            return await finish(build(ToolStatus.DENIED, error_type="ToolNotAllowedError", error_message=exc.message))
        except ToolUnavailableError as exc:
            return await finish(build(ToolStatus.UNAVAILABLE, error_type="ToolUnavailableError", error_message=exc.message))

        try:
            await self.middleware.before_tool(context)
        except ToolNotAllowedError as exc:
            return await finish(build(ToolStatus.DENIED, error_type="ToolNotAllowedError", error_message=exc.message))
        except Exception as exc:
            return await finish(
                build(ToolStatus.ERROR, error_type=type(exc).__name__, error_message="Tool middleware rejected the call.")
            )

        # 2. Validate arguments
        if not isinstance(arguments, dict):
            return await finish(
                build(
                    ToolStatus.INVALID_ARGUMENTS,
                    error_type="ValidationError",
                    error_message="Invalid tool arguments: expected a JSON object.",
                )
            )
        try:
            validated = spec.args_schema.model_validate(argument_dict)
        except ValidationError as exc:
            return await finish(
                build(
                    ToolStatus.INVALID_ARGUMENTS,
                    error_type="ValidationError",
                    error_message=_validation_message(exc),
                )
            )

        # 3. Budget
        timeout_seconds = spec.timeout_seconds if spec.timeout_seconds is not None else self.default_timeout_seconds
        if budget is not None:
            try:
                budget.consume_tool_call()
                if budget.remaining_seconds() <= 0:
                    raise BudgetExceededError("duration", "Task duration budget is exhausted before the tool call.")
                timeout_seconds = min(timeout_seconds, budget.remaining_seconds())
            except BudgetExceededError as exc:
                error_type = "budget_tool_calls" if exc.limit_name == "tool_calls" else "budget_duration"
                return await finish(
                    build(ToolStatus.BUDGET_EXCEEDED, error_type=error_type, error_message=exc.message)
                )

        # 4. Execute with timeout + retries on transient failures only
        max_retries = spec.max_retries if spec.max_retries is not None else self.default_max_retries
        max_attempts = 1 + max(0, max_retries)
        attempts = 0
        status = ToolStatus.ERROR
        data: Any = None
        error_type: str | None = None
        error_message: str | None = None

        while attempts < max_attempts:
            attempts += 1
            try:
                maybe = spec.handler(validated)
                if inspect.isawaitable(maybe):
                    data = await asyncio.wait_for(maybe, timeout=timeout_seconds)
                else:
                    data = maybe
                status = ToolStatus.SUCCESS
                data = to_jsonable(data)
                error_type = None
                error_message = None
                break
            except (asyncio.TimeoutError, TimeoutError):
                status = ToolStatus.TIMEOUT
                error_type = "TimeoutError"
                error_message = (
                    f"Tool '{tool_name}' timed out after {timeout_seconds:.2f}s "
                    f"(attempt {attempts}/{max_attempts})."
                )
            except TransientProviderError as exc:
                status = ToolStatus.ERROR
                error_type = type(exc).__name__
                error_message = exc.message[:300]
            except TripMateError as exc:
                status = ToolStatus.ERROR
                error_type = type(exc).__name__
                error_message = exc.message[:300]
                break
            except Exception as exc:  # safe summary only; never leak raw provider details
                status = ToolStatus.ERROR
                error_type = type(exc).__name__
                error_message = f"Tool execution failed ({type(exc).__name__})."
                break

            if attempts < max_attempts:
                backoff = self.retry_backoff_seconds * attempts
                if budget is not None:
                    backoff = min(backoff, max(0.0, budget.remaining_seconds() - 0.001))
                if backoff > 0:
                    await asyncio.sleep(backoff)
                else:
                    await asyncio.sleep(0)
                if budget is not None and budget.remaining_seconds() <= 0:
                    error_message = "Task duration budget expired while retrying the tool call."
                    break

        result = build(
            status,
            data=data if status is ToolStatus.SUCCESS else None,
            error_type=error_type,
            error_message=error_message,
            attempts=attempts,
        )
        return await finish(result)
