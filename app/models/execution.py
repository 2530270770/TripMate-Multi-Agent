"""Execution records, tool results, and workflow events."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ToolStatus(str, Enum):
    SUCCESS = "success"
    ERROR = "error"
    TIMEOUT = "timeout"
    DENIED = "denied"
    INVALID_ARGUMENTS = "invalid_arguments"
    NOT_FOUND = "not_found"
    UNAVAILABLE = "unavailable"
    BUDGET_EXCEEDED = "budget_exceeded"


class ToolExecutionResult(BaseModel):
    """Normalized outcome of one tool invocation (also used as the execution record)."""

    model_config = ConfigDict(extra="forbid")

    call_id: str = Field(default_factory=lambda: uuid4().hex)
    run_id: str
    agent_name: str
    tool_name: str
    status: ToolStatus
    ok: bool = False
    data: Any = None
    error_type: str | None = None
    error_message: str | None = None
    attempts: int = 1
    duration_ms: float = Field(default=0.0, ge=0)
    started_at: datetime = Field(default_factory=utcnow)
    ended_at: datetime = Field(default_factory=utcnow)

    @model_validator(mode="after")
    def _derive_ok(self) -> "ToolExecutionResult":
        self.ok = self.status is ToolStatus.SUCCESS
        return self

    def to_message_content(self) -> str:
        """Compact JSON payload fed back to the model."""
        import json

        payload: dict[str, Any] = {"ok": self.ok, "status": self.status.value, "tool": self.tool_name}
        if self.ok:
            payload["data"] = self.data
        else:
            payload["error"] = self.error_message or self.error_type or "tool failed"
        return json.dumps(payload, ensure_ascii=False, default=str)


class AgentRunStatus(str, Enum):
    COMPLETED = "completed"
    MAX_STEPS_EXCEEDED = "max_steps_exceeded"
    TOOL_BUDGET_EXCEEDED = "tool_budget_exceeded"
    TIME_EXCEEDED = "time_exceeded"
    TOKEN_BUDGET_EXCEEDED = "token_budget_exceeded"
    INVALID_OUTPUT = "invalid_output"
    MODEL_ERROR = "model_error"


class TokenUsage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt_tokens: int = Field(ge=0)
    completion_tokens: int = Field(ge=0)
    total_tokens: int = Field(ge=0)


class AgentExecutionRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    agent_name: str
    status: AgentRunStatus
    ok: bool = False
    started_at: datetime = Field(default_factory=utcnow)
    ended_at: datetime = Field(default_factory=utcnow)
    duration_ms: float = Field(default=0.0, ge=0)
    steps: int = Field(default=0, ge=0)
    tool_calls: int = Field(default=0, ge=0)
    token_usage: TokenUsage | None = None
    error_type: str | None = None
    error_message: str | None = None
    output_summary: str | None = None

    @model_validator(mode="after")
    def _derive_ok(self) -> "AgentExecutionRecord":
        self.ok = self.status is AgentRunStatus.COMPLETED
        return self


class AgentRunResult(BaseModel):
    """Public result of one governed agent execution."""

    model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)

    run_id: str
    agent_name: str
    status: AgentRunStatus
    ok: bool = False
    output: Any = None
    final_text: str | None = None
    tool_results: list[ToolExecutionResult] = Field(default_factory=list)
    record: AgentExecutionRecord
    error_message: str | None = None

    @model_validator(mode="after")
    def _derive_ok(self) -> "AgentRunResult":
        self.ok = self.status is AgentRunStatus.COMPLETED
        return self


class WorkflowEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: int | None = None
    trip_id: str
    type: str
    message: str
    agent: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)
    timestamp: datetime = Field(default_factory=utcnow)
