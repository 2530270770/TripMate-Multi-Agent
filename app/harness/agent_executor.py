"""AgentExecutor: public entry point for running one governed agent task."""

from __future__ import annotations

from typing import Callable, Sequence

from langchain_core.language_models.chat_models import BaseChatModel
from pydantic import BaseModel

from app.harness.budget_manager import BudgetManager, ExecutionBudget
from app.harness.execution_loop import ExecutionLoop
from app.harness.middleware import MiddlewareChain
from app.harness.tool_executor import ToolExecutor
from app.harness.tool_registry import ToolRegistry
from app.llm.protocol import channel_tag
from app.models.execution import AgentRunResult


class AgentExecutor:
    """Runs an agent with a bounded execution loop and registry-governed tools."""

    def __init__(
        self,
        llm: BaseChatModel,
        tool_registry: ToolRegistry,
        tool_executor: ToolExecutor,
        *,
        middleware: MiddlewareChain | None = None,
        default_max_steps: int = 6,
        default_max_tool_calls: int = 12,
        default_max_duration_seconds: float = 90.0,
        default_max_tokens: int | None = None,
        default_max_replanning_attempts: int = 2,
        default_max_llm_retries: int = 1,
        max_model_repairs: int = 1,
        model_retry_backoff_seconds: float = 0.05,
        max_model_call_seconds: float = 90.0,
    ) -> None:
        self.llm = llm
        self.tool_registry = tool_registry
        self.tool_executor = tool_executor
        self.middleware = middleware or MiddlewareChain()
        self.default_max_steps = default_max_steps
        self.default_max_tool_calls = default_max_tool_calls
        self.default_max_duration_seconds = default_max_duration_seconds
        self.default_max_tokens = default_max_tokens
        self.default_max_replanning_attempts = default_max_replanning_attempts
        self.default_max_llm_retries = default_max_llm_retries
        self.loop = ExecutionLoop(
            llm,
            tool_executor,
            middleware=self.middleware,
            max_model_repairs=max_model_repairs,
            model_retry_backoff_seconds=model_retry_backoff_seconds,
            max_model_call_seconds=max_model_call_seconds,
        )

    def _budget(self, budget: BudgetManager | None, max_steps: int | None = None) -> BudgetManager:
        if budget is not None:
            budget.start()
            return budget
        effective_steps = max_steps or self.default_max_steps
        manager = BudgetManager(
            ExecutionBudget(
                max_steps=max(1, effective_steps),
                max_tool_calls=self.default_max_tool_calls,
                max_duration_seconds=self.default_max_duration_seconds,
                max_tokens=self.default_max_tokens,
                max_replanning_attempts=self.default_max_replanning_attempts,
                max_llm_retries=self.default_max_llm_retries,
            )
        )
        manager.start()
        return manager

    def _decorate(self, system_prompt: str, task_channel: str) -> str:
        return f"{system_prompt.rstrip()}\n\n{channel_tag(task_channel)}"

    async def run_tools(
        self,
        *,
        agent_name: str,
        task_channel: str,
        system_prompt: str,
        input_text: str,
        allowed_tools: Sequence[str],
        run_id: str,
        budget: BudgetManager | None = None,
        max_steps: int | None = None,
    ) -> AgentRunResult:
        """Run a tool-calling loop; every requested tool must be authorized in the registry."""
        tools = self.tool_registry.to_langchain_tools(agent_name, allowed_tools)
        return await self.loop.run(
            agent_name=agent_name,
            system_prompt=self._decorate(system_prompt, task_channel),
            input_text=input_text,
            run_id=run_id,
            budget=self._budget(budget, max_steps=max_steps),
            tools=tools,
            allowed_tools=list(allowed_tools),
            output_schema=None,
        )

    async def run_structured(
        self,
        *,
        agent_name: str,
        task_channel: str,
        system_prompt: str,
        input_text: str,
        schema: type[BaseModel],
        run_id: str,
        budget: BudgetManager | None = None,
        max_steps: int | None = None,
        result_validator: Callable[[BaseModel], str | None] | None = None,
        max_output_tokens: int | None = None,
    ) -> AgentRunResult:
        """Run one structured-output agent call with bounded JSON repair attempts."""
        return await self.loop.run(
            agent_name=agent_name,
            system_prompt=self._decorate(system_prompt, task_channel),
            input_text=input_text,
            run_id=run_id,
            budget=self._budget(budget, max_steps=max_steps),
            tools=None,
            allowed_tools=None,
            output_schema=schema,
            result_validator=result_validator,
            max_output_tokens=max_output_tokens,
        )


__all__ = ["AgentExecutor"]
