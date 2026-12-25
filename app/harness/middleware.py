"""Reusable execution middleware hooks (logging, tracing, redaction)."""

from __future__ import annotations

import inspect
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Sequence

from app.core.logging import redact_mapping, redact_text
from app.models.execution import AgentExecutionRecord, ToolExecutionResult


@dataclass
class AgentCallContext:
    run_id: str
    agent_name: str
    task_channel: str | None = None


@dataclass
class ToolCallContext:
    run_id: str
    agent_name: str
    tool_name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    call_id: str | None = None


class MiddlewareChain:
    """Invokes optional hooks on each middleware; after-hook failures never hide results."""

    def __init__(self, middlewares: Sequence[Any] | None = None) -> None:
        self._middlewares = list(middlewares or [])
        self._logger = logging.getLogger("tripmate.harness.middleware")

    @property
    def middlewares(self) -> list[Any]:
        return self._middlewares

    async def _call(self, middleware: Any, hook: str, *args: Any) -> None:
        func = getattr(middleware, hook, None)
        if func is None:
            return
        result = func(*args)
        if inspect.isawaitable(result):
            await result

    async def before_agent(self, context: AgentCallContext) -> None:
        for middleware in self._middlewares:
            await self._call(middleware, "before_agent", context)

    async def after_agent(self, context: AgentCallContext, record: AgentExecutionRecord) -> None:
        for middleware in self._middlewares:
            try:
                await self._call(middleware, "after_agent", context, record)
            except Exception:
                self._logger.exception("after_agent middleware failed; result unchanged")

    async def before_tool(self, context: ToolCallContext) -> None:
        for middleware in self._middlewares:
            await self._call(middleware, "before_tool", context)

    async def after_tool(self, context: ToolCallContext, result: ToolExecutionResult) -> None:
        for middleware in self._middlewares:
            try:
                await self._call(middleware, "after_tool", context, result)
            except Exception:
                self._logger.exception("after_tool middleware failed; result unchanged")

    async def on_tool_error(self, context: ToolCallContext, result: ToolExecutionResult) -> None:
        for middleware in self._middlewares:
            try:
                await self._call(middleware, "on_tool_error", context, result)
            except Exception:
                self._logger.exception("on_tool_error middleware failed")


class LoggingMiddleware:
    """Structured logging for agent/tool execution without sensitive payloads by default."""

    def __init__(self, logger_name: str = "tripmate.harness", *, include_arguments: bool = False) -> None:
        self._logger = logging.getLogger(logger_name)
        self._include_arguments = include_arguments
        self._tool_starts: dict[str, float] = {}

    def before_agent(self, context: AgentCallContext) -> None:
        self._logger.info(
            "agent_start run_id=%s agent=%s channel=%s", context.run_id, context.agent_name, context.task_channel
        )

    def after_agent(self, context: AgentCallContext, record: AgentExecutionRecord) -> None:
        self._logger.info(
            "agent_end run_id=%s agent=%s status=%s duration_ms=%.1f steps=%d tool_calls=%d",
            context.run_id,
            context.agent_name,
            record.status.value,
            record.duration_ms,
            record.steps,
            record.tool_calls,
        )

    def before_tool(self, context: ToolCallContext) -> None:
        self._tool_starts[context.call_id or context.tool_name] = time.perf_counter()
        arguments = redact_mapping(context.arguments) if self._include_arguments else {}
        self._logger.info(
            "tool_start run_id=%s agent=%s tool=%s arguments=%s",
            context.run_id,
            context.agent_name,
            context.tool_name,
            arguments,
        )

    def after_tool(self, context: ToolCallContext, result: ToolExecutionResult) -> None:
        self._logger.info(
            "tool_end run_id=%s agent=%s tool=%s status=%s duration_ms=%.1f attempts=%d",
            context.run_id,
            context.agent_name,
            context.tool_name,
            result.status.value,
            result.duration_ms,
            result.attempts,
        )

    def on_tool_error(self, context: ToolCallContext, result: ToolExecutionResult) -> None:
        self._logger.warning(
            "tool_error run_id=%s agent=%s tool=%s status=%s error=%s",
            context.run_id,
            context.agent_name,
            context.tool_name,
            result.status.value,
            redact_text(result.error_message or result.error_type or "unknown"),
        )


class TraceMiddleware:
    """Collects execution records in memory for inspection and tests."""

    def __init__(self) -> None:
        self.agent_records: list[AgentExecutionRecord] = []
        self.tool_results: list[ToolExecutionResult] = []

    def after_agent(self, context: AgentCallContext, record: AgentExecutionRecord) -> None:
        self.agent_records.append(record)

    def after_tool(self, context: ToolCallContext, result: ToolExecutionResult) -> None:
        self.tool_results.append(result)
