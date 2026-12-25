"""Travel request, place, and research contracts (Pydantic v2)."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class BudgetBasis(str, Enum):
    PER_PERSON = "per_person"
    TOTAL = "total"


class TravelPace(str, Enum):
    RELAXED = "relaxed"
    MODERATE = "moderate"
    INTENSIVE = "intensive"


class DataOrigin(str, Enum):
    """Where a fact came from. Never present non-provider data as live facts."""

    PROVIDER = "provider"
    MOCK = "mock"
    MODEL_ESTIMATE = "model_estimate"
    UNKNOWN = "unknown"


class TravelRequest(BaseModel):
    """Validated, structured travel requirements."""

    model_config = ConfigDict(extra="forbid")

    origin: str | None = None
    destinations: list[str] = Field(min_length=1)
    start_date: date
    end_date: date
    travelers: int = Field(gt=0, le=30)
    total_budget: Decimal = Field(gt=0)
    currency: str = "CNY"
    budget_basis: BudgetBasis
    interests: list[str] = Field(default_factory=list)
    travel_pace: TravelPace = TravelPace.MODERATE
    transport_preferences: list[str] = Field(default_factory=list)
    accommodation_preferences: list[str] = Field(default_factory=list)
    requirements: list[str] = Field(default_factory=list)

    @field_validator("destinations")
    @classmethod
    def _clean_destinations(cls, value: list[str]) -> list[str]:
        cleaned = [item.strip() for item in value if item and item.strip()]
        if not cleaned:
            raise ValueError("destinations must contain at least one non-empty destination")
        return list(dict.fromkeys(cleaned))

    @field_validator("currency")
    @classmethod
    def _clean_currency(cls, value: str) -> str:
        normalized = value.strip().upper()
        if len(normalized) != 3 or not normalized.isascii() or not normalized.isalpha():
            raise ValueError("currency must be an ISO-like three-letter code such as CNY")
        return normalized

    @field_validator("interests", "transport_preferences", "accommodation_preferences", "requirements")
    @classmethod
    def _clean_string_lists(cls, value: list[str]) -> list[str]:
        return [item.strip() for item in value if item and item.strip()]

    @model_validator(mode="after")
    def _validate_ranges(self) -> "TravelRequest":
        if self.end_date < self.start_date:
            raise ValueError("end_date must not precede start_date")
        if self.duration_days > 30:
            raise ValueError("trip duration must be 30 days or fewer")
        return self

    @property
    def duration_days(self) -> int:
        return (self.end_date - self.start_date).days + 1

    @property
    def budget_cap(self) -> Decimal:
        """Budget ceiling for the whole group in `currency`."""
        if self.budget_basis is BudgetBasis.PER_PERSON:
            return self.total_budget * self.travelers
        return self.total_budget


class TravelRequestDraft(BaseModel):
    """LLM-extracted requirements before deterministic completeness checking.

    Every field is optional: code decides what is missing instead of letting the
    model guess critical values.
    """

    model_config = ConfigDict(extra="ignore")

    origin: str | None = None
    destinations: list[str] | None = None
    start_date: date | None = None
    end_date: date | None = None
    travelers: int | None = None
    total_budget: Decimal | None = None
    currency: str | None = None
    budget_basis: BudgetBasis | None = None
    interests: list[str] | None = None
    travel_pace: TravelPace | None = None
    transport_preferences: list[str] | None = None
    accommodation_preferences: list[str] | None = None
    requirements: list[str] | None = None


class Place(BaseModel):
    """A candidate place. `estimated_cost` is per person for one visit."""

    model_config = ConfigDict(extra="forbid")

    place_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    city: str = Field(min_length=1)
    category: str = Field(min_length=1, description="attraction, restaurant, ...")
    address: str | None = None
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    description: str | None = None
    tags: list[str] = Field(default_factory=list)
    estimated_visit_duration_minutes: int | None = Field(default=None, gt=0, le=1440)
    estimated_cost: Decimal | None = Field(default=None, ge=0)
    currency: str | None = None
    opening_hours: str | None = Field(default=None, description="Evidence string, e.g. '09:00-17:00'; None means unknown")
    rating: float | None = Field(default=None, ge=0, le=5)
    source_name: str = Field(min_length=1)
    source_url: str | None = None
    retrieved_at: datetime
    data_origin: DataOrigin = DataOrigin.UNKNOWN


class WeatherInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    location: str
    date: date
    condition: str | None = None
    min_temperature_c: float | None = None
    max_temperature_c: float | None = None
    precipitation_probability: int | None = Field(default=None, ge=0, le=100)
    source_name: str = Field(min_length=1)
    source_url: str | None = None
    retrieved_at: datetime
    data_origin: DataOrigin = DataOrigin.UNKNOWN
    notes: str | None = None


class RouteEstimate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    origin_name: str
    destination_name: str
    mode: str
    distance_km: Decimal | None = Field(default=None, ge=0)
    duration_minutes: int | None = Field(default=None, ge=0)
    estimated_cost: Decimal | None = Field(default=None, ge=0, description="Per person")
    currency: str | None = None
    available: bool = True
    notes: str | None = None
    source_name: str = Field(min_length=1)
    source_url: str | None = None
    retrieved_at: datetime
    data_origin: DataOrigin = DataOrigin.UNKNOWN


class DestinationInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    destination: str
    summary: str
    query: str | None = None
    source_name: str = Field(min_length=1)
    source_url: str | None = None
    retrieved_at: datetime
    data_origin: DataOrigin = DataOrigin.UNKNOWN


class SourceReference(BaseModel):
    """Provenance pointer attached to a plan."""

    model_config = ConfigDict(extra="forbid")

    ref_id: str
    kind: Literal["place", "weather", "destination_info", "route"]
    label: str | None = None
    source_name: str
    source_url: str | None = None
    retrieved_at: datetime | None = None
    data_origin: DataOrigin = DataOrigin.UNKNOWN


class ResearchBundle(BaseModel):
    """Merged, typed research results with explicit partial-failure warnings."""

    model_config = ConfigDict(extra="forbid")

    attractions: list[Place] = Field(default_factory=list)
    restaurants: list[Place] = Field(default_factory=list)
    weather: list[WeatherInfo] = Field(default_factory=list)
    destination_info: list[DestinationInfo] = Field(default_factory=list)
    routes: list[RouteEstimate] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)

    @property
    def places(self) -> list[Place]:
        return [*self.attractions, *self.restaurants]

    def place_lookup(self) -> dict[str, Place]:
        return {place.place_id: place for place in self.places}

    def provenance(self, places: list[Place] | None = None) -> list[SourceReference]:
        """Build provenance for `places` (or all research data when omitted)."""
        refs: list[SourceReference] = []
        seen: set[tuple[str, str]] = set()

        def _add(ref: SourceReference) -> None:
            key = (ref.kind, ref.ref_id)
            if key not in seen:
                seen.add(key)
                refs.append(ref)

        target_places = places if places is not None else self.places
        for place in target_places:
            _add(
                SourceReference(
                    ref_id=place.place_id,
                    kind="place",
                    label=place.name,
                    source_name=place.source_name,
                    source_url=place.source_url,
                    retrieved_at=place.retrieved_at,
                    data_origin=place.data_origin,
                )
            )
        for weather in self.weather:
            _add(
                SourceReference(
                    ref_id=f"weather:{weather.location}:{weather.date.isoformat()}",
                    kind="weather",
                    label=f"{weather.location} {weather.date.isoformat()}",
                    source_name=weather.source_name,
                    source_url=weather.source_url,
                    retrieved_at=weather.retrieved_at,
                    data_origin=weather.data_origin,
                )
            )
        for info in self.destination_info:
            _add(
                SourceReference(
                    ref_id=f"destination_info:{info.destination}",
                    kind="destination_info",
                    label=info.destination,
                    source_name=info.source_name,
                    source_url=info.source_url,
                    retrieved_at=info.retrieved_at,
                    data_origin=info.data_origin,
                )
            )
        for route in self.routes:
            _add(
                SourceReference(
                    ref_id=f"route:{route.origin_name}:{route.destination_name}:{route.mode}",
                    kind="route",
                    label=f"{route.origin_name} -> {route.destination_name}",
                    source_name=route.source_name,
                    source_url=route.source_url,
                    retrieved_at=route.retrieved_at,
                    data_origin=route.data_origin,
                )
            )
        return refs
