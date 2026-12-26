"""Typed application exceptions.

Error messages in this module are safe to surface to API clients: they never
contain credentials, raw provider payloads, or stack traces.
"""

from __future__ import annotations


class TripMateError(Exception):
    """Base class for all TripMate errors."""

    code = "tripmate_error"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class ConfigurationError(TripMateError):
    code = "configuration_error"


class TripNotFoundError(TripMateError):
    code = "trip_not_found"


class WorkflowStateError(TripMateError):
    code = "invalid_workflow_state"


class InvalidUserInputError(TripMateError):
    code = "invalid_user_input"


class WorkflowExecutionError(TripMateError):
    code = "workflow_execution_failed"


class ToolNotFoundError(TripMateError):
    code = "tool_not_found"


class ToolNotAllowedError(TripMateError):
    code = "tool_not_allowed"


class ToolUnavailableError(TripMateError):
    code = "tool_unavailable"


class DuplicateToolError(TripMateError):
    code = "duplicate_tool"


class ToolExecutionError(TripMateError):
    """A tool failed with a non-retryable error."""

    code = "tool_error"


class TransientProviderError(TripMateError):
    """A provider failure that is worth retrying (timeout, temporary outage)."""

    code = "provider_transient_error"


class ProviderTimeoutError(TransientProviderError):
    code = "provider_timeout"


class ProviderUnavailableError(TransientProviderError):
    code = "provider_unavailable"


class ProviderError(TripMateError):
    """A non-retryable provider error."""

    code = "provider_error"


class MemoryStoreError(TripMateError):
    """Long-term preference memory (vector store / embeddings) failed safely."""

    code = "memory_store_error"


class BudgetExceededError(TripMateError):
    code = "budget_exceeded"

    def __init__(self, limit_name: str, message: str, limit: float | int | None = None) -> None:
        super().__init__(message)
        self.limit_name = limit_name
        self.limit = limit


class PlanAssemblyError(TripMateError):
    code = "plan_assembly_error"


class StructuredOutputError(TripMateError):
    code = "structured_output_error"
