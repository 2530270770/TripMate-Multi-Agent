"""Contracts for long-term user preferences and recalled memory."""

from __future__ import annotations

import re
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

USER_ID_PATTERN = r"^[\w.@:-]{1,64}$"
_USER_ID_RE = re.compile(USER_ID_PATTERN)


def validate_user_id(value: str | None) -> str | None:
    """Normalize and validate a user identifier used to scope memory."""
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if not _USER_ID_RE.fullmatch(cleaned):
        raise ValueError(
            "user_id must be 1-64 characters of letters, digits, '_', '.', '@', ':', or '-'."
        )
    return cleaned


class MemoryItem(BaseModel):
    """One recalled or stored preference fact (no embedding vector exposed)."""

    model_config = ConfigDict(extra="forbid")

    memory_id: str = Field(min_length=1)
    user_id: str = Field(min_length=1)
    memory_type: str = Field(min_length=1)
    content: str = Field(min_length=1, max_length=2000)
    source_trip_id: str | None = None
    created_at: datetime
    score: float | None = Field(default=None, description="Similarity score when recalled; None otherwise")


class MemoryRecallResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[MemoryItem] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class MemoryWriteResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stored_count: int = Field(default=0, ge=0)
    warnings: list[str] = Field(default_factory=list)


class TripMemory(BaseModel):
    """Memory summary surfaced on a trip (recalled prefs, stored count, warnings)."""

    model_config = ConfigDict(extra="forbid")

    recalled: list[MemoryItem] = Field(default_factory=list)
    stored_count: int = Field(default=0, ge=0)
    warnings: list[str] = Field(default_factory=list)


class MemoryListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    items: list[MemoryItem] = Field(default_factory=list)


__all__ = [
    "MemoryItem",
    "MemoryListResponse",
    "MemoryRecallResult",
    "MemoryWriteResult",
    "TripMemory",
    "USER_ID_PATTERN",
    "validate_user_id",
]
