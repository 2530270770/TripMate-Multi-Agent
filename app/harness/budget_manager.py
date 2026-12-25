"""Execution budget management (agent steps, tool calls, duration, tokens, replanning)."""

from __future__ import annotations

import time
from typing import Any, Callable

from pydantic import BaseModel, Field

from app.core.exceptions import BudgetExceededError
from app.models.execution import TokenUsage


class ExecutionBudget(BaseModel):
    """Limits for one agent execution task."""

    max_steps: int = Field(default=8, ge=1)
    max_tool_calls: int = Field(default=12, ge=0)
    max_duration_seconds: float = Field(default=90.0, gt=0)
    max_tokens: int | None = Field(default=None, ge=1)
    max_replanning_attempts: int = Field(default=2, ge=0)
    max_llm_retries: int = Field(default=1, ge=0)


class BudgetUsage(BaseModel):
    steps: int = 0
    tool_calls: int = 0
    tokens: int = 0
    elapsed_seconds: float = 0.0


class BudgetManager:
    """Tracks resource usage and raises clear BudgetExceededError limits."""

    def __init__(self, budget: ExecutionBudget, *, clock: Callable[[], float] = time.perf_counter) -> None:
        self.budget = budget
        self._clock = clock
        self._started_at: float | None = None
        self.steps = 0
        self.tool_calls = 0
        self.tokens = 0
        self._token_usage: TokenUsage | None = None

    def start(self) -> None:
        if self._started_at is None:
            self._started_at = self._clock()

    @property
    def started(self) -> bool:
        return self._started_at is not None

    @property
    def elapsed_seconds(self) -> float:
        if self._started_at is None:
            return 0.0
        return max(0.0, self._clock() - self._started_at)

    def remaining_seconds(self) -> float:
        return max(0.0, self.budget.max_duration_seconds - self.elapsed_seconds)

    @property
    def remaining_steps(self) -> int:
        return max(0, self.budget.max_steps - self.steps)

    @property
    def remaining_tool_calls(self) -> int:
        return max(0, self.budget.max_tool_calls - self.tool_calls)

    def check_time(self) -> None:
        if self.elapsed_seconds >= self.budget.max_duration_seconds:
            raise BudgetExceededError(
                "duration",
                f"Task duration limit of {self.budget.max_duration_seconds:g}s exceeded.",
                limit=self.budget.max_duration_seconds,
            )

    def consume_step(self) -> int:
        self.check_time()
        if self.steps >= self.budget.max_steps:
            raise BudgetExceededError(
                "steps",
                f"Maximum agent steps ({self.budget.max_steps}) reached before the task completed.",
                limit=self.budget.max_steps,
            )
        self.steps += 1
        return self.steps

    def consume_tool_call(self) -> int:
        self.check_time()
        if self.tool_calls >= self.budget.max_tool_calls:
            raise BudgetExceededError(
                "tool_calls",
                f"Maximum tool calls ({self.budget.max_tool_calls}) reached before the task completed.",
                limit=self.budget.max_tool_calls,
            )
        self.tool_calls += 1
        return self.tool_calls

    def add_tokens(self, usage: TokenUsage | dict[str, Any] | None) -> TokenUsage | None:
        """Accumulate provider-reported usage only. Missing usage is never invented."""
        if usage is None:
            return None
        try:
            token_usage = usage if isinstance(usage, TokenUsage) else TokenUsage.model_validate(usage)
        except Exception:
            return None
        self.tokens += token_usage.total_tokens
        if self._token_usage is None:
            self._token_usage = token_usage
        else:
            self._token_usage = TokenUsage(
                prompt_tokens=self._token_usage.prompt_tokens + token_usage.prompt_tokens,
                completion_tokens=self._token_usage.completion_tokens + token_usage.completion_tokens,
                total_tokens=self._token_usage.total_tokens + token_usage.total_tokens,
            )
        if self.budget.max_tokens is not None and self.tokens > self.budget.max_tokens:
            raise BudgetExceededError(
                "tokens",
                f"Token budget of {self.budget.max_tokens} exceeded ({self.tokens} used).",
                limit=self.budget.max_tokens,
            )
        return token_usage

    @property
    def token_usage(self) -> TokenUsage | None:
        return self._token_usage

    def can_replan(self, attempts_used: int) -> bool:
        return attempts_used < self.budget.max_replanning_attempts

    def usage(self) -> BudgetUsage:
        return BudgetUsage(
            steps=self.steps,
            tool_calls=self.tool_calls,
            tokens=self.tokens,
            elapsed_seconds=round(self.elapsed_seconds, 4),
        )


def replanning_allowed(attempts_used: int, max_attempts: int) -> bool:
    """Pure helper used by workflow routing so the replan cap is deterministic."""
    return attempts_used < max(0, max_attempts)
