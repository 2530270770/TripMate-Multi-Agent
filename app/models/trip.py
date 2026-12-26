"""Trip lifecycle contracts."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.memory.models import TripMemory
from app.models.itinerary import TravelPlan
from app.models.review import ReviewResult
from app.models.travel import TravelRequest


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


class TripTrace(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_records: list[dict[str, Any]] = Field(default_factory=list)
    tool_records: list[dict[str, Any]] = Field(default_factory=list)


class TripRecord(BaseModel):
    """Persisted trip: request snapshot, latest plan/review, status, pending input, trace."""

    model_config = ConfigDict(extra="forbid")

    trip_id: str
    thread_id: str
    status: TripStatus
    user_id: str | None = None
    request: TravelRequest | None = None
    plan: TravelPlan | None = None
    review: ReviewResult | None = None
    warnings: list[str] = Field(default_factory=list)
    pending_input: PendingInput | None = None
    final_response: dict[str, Any] | None = None
    error: str | None = None
    trace: TripTrace = Field(default_factory=TripTrace)
    memory: TripMemory = Field(default_factory=TripMemory)
    plan_version: int = Field(default=0, ge=0)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class TripVersionRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trip_id: str
    version: int = Field(ge=1)
    request: TravelRequest | None = None
    plan: TravelPlan
    created_at: datetime
