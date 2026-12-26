"""Typed API request/response schemas."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.memory.models import validate_user_id
from app.models.travel import TravelRequest


class TripCreatePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str | None = Field(default=None, min_length=1, max_length=4000, description="Natural-language travel request")
    request: TravelRequest | None = Field(default=None, description="Structured, validated travel request")
    require_confirmation: bool | None = Field(
        default=None, description="Override REQUIRE_CONFIRMATION for this trip"
    )
    user_id: str | None = Field(
        default=None,
        max_length=64,
        description="Stable user identifier used to scope long-term preference memory",
    )

    @field_validator("user_id")
    @classmethod
    def _validate_user_id(cls, value: str | None) -> str | None:
        return validate_user_id(value)

    @field_validator("query")
    @classmethod
    def _strip_query(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None

    @model_validator(mode="after")
    def _exactly_one_source(self) -> "TripCreatePayload":
        if (self.query is None) == (self.request is None):
            raise ValueError("provide exactly one of 'query' or 'request'")
        if self.query is not None and not self.query.strip():
            raise ValueError("'query' must not be blank")
        return self


class TripPatchPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    updates: dict[str, Any] | None = Field(
        default=None, description="Partial field updates merged onto the stored request"
    )
    request: TravelRequest | None = Field(default=None, description="Full replacement request")
    feedback: str | None = Field(default=None, max_length=1000, description="Extra instruction/feedback for replanning")
    require_confirmation: bool | None = None

    @field_validator("feedback")
    @classmethod
    def _strip_feedback(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None

    @model_validator(mode="after")
    def _validate_edit(self) -> "TripPatchPayload":
        if self.request is not None and self.updates is not None:
            raise ValueError("provide either 'request' or 'updates', not both")
        if self.request is None and self.updates is None and not self.feedback:
            raise ValueError("provide at least one of 'request', 'updates', or 'feedback'")
        if self.updates is not None and not self.updates and not self.feedback:
            raise ValueError("'updates' must not be empty unless feedback is provided")
        return self


class TripResumePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answer: Any = Field(description="Answer to a clarification (text or field object) or confirmation decision")

    @field_validator("answer")
    @classmethod
    def _validate_answer(cls, value: Any) -> Any:
        if value is None:
            raise ValueError("'answer' must not be null")
        if isinstance(value, str):
            if not value.strip():
                raise ValueError("'answer' must not be blank")
            return value.strip()
        if isinstance(value, (bool, dict)):
            return value
        raise ValueError("'answer' must be a string, boolean, or object")
