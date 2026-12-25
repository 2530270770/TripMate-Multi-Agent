"""Trip lifecycle contracts."""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, ConfigDict, Field


class TripStatus(str, Enum):
    RUNNING = "running"
    AWAITING_CLARIFICATION = "awaiting_clarification"
    AWAITING_CONFIRMATION = "awaiting_confirmation"
    COMPLETED = "completed"
    FAILED = "failed"

    @property
    def is_resting(self) -> bool:
        return self in {
            TripStatus.AWAITING_CLARIFICATION,
            TripStatus.AWAITING_CONFIRMATION,
            TripStatus.COMPLETED,
            TripStatus.FAILED,
        }


class PendingInput(BaseModel):
    """A suspended workflow waiting for a human answer."""

    model_config = ConfigDict(extra="forbid")

    type: str = Field(description="clarification or confirmation")
    question: str
    missing_fields: list[str] = Field(default_factory=list)
    plan_version: int | None = None
    summary: str | None = None
    review_status: str | None = None
