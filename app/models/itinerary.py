"""Itinerary drafts, final plan, and cost contracts."""

from __future__ import annotations

from datetime import date, datetime, time, timezone
from decimal import Decimal
from enum import Enum
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from app.models.review import ReviewIssue
from app.models.travel import BudgetBasis, Place, SourceReference, TravelRequest


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class CostCategory(str, Enum):
    ATTRACTIONS = "attractions"
    FOOD = "food"
    TRANSPORT = "transport"
    ACCOMMODATION = "accommodation"
    OTHER = "other"


class PlanReviewStatus(str, Enum):
    PENDING = "pending"
    PASSED = "passed"
    PASSED_WITH_WARNINGS = "passed_with_warnings"
    UNRESOLVED_ISSUES = "unresolved_issues"


class ItineraryItemDraft(BaseModel):
    """What the Planner model proposes: references research data by id.

    Costs and provenance are filled in deterministically by code.
    """

    model_config = ConfigDict(extra="forbid")

    date: date
    place_id: str = Field(min_length=1)
    start_time: time
    end_time: time
    activity_description: str = Field(min_length=1)
    transport_from_previous: str | None = None
    travel_duration_from_previous_minutes: int | None = Field(default=None, ge=0, le=600)
    transport_mode: Literal["walking", "transit", "driving", "other"] | None = None


class DailyItineraryDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: date
    city: str = Field(min_length=1)
    notes: str | None = None
    items: list[ItineraryItemDraft] = Field(default_factory=list)


class PlanDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    daily_itineraries: list[DailyItineraryDraft] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    summary: str | None = None


class ItineraryItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: date
    place: Place
    start_time: time
    end_time: time
    activity_description: str = Field(min_length=1)
    estimated_cost: Decimal = Field(default=Decimal("0"), ge=0, description="Whole-group cost of the activity")
    currency: str
    cost_category: CostCategory
    transport_from_previous: str | None = None
    travel_duration_from_previous_minutes: int | None = Field(default=None, ge=0, le=600)
    transport_mode: str | None = None
    transport_cost: Decimal = Field(default=Decimal("0"), ge=0, description="Whole-group local transport cost")
    transport_currency: str | None = None
    source_refs: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)

    @property
    def total_cost(self) -> Decimal:
        return self.estimated_cost + self.transport_cost


class DailyItinerary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: date
    city: str = Field(min_length=1)
    items: list[ItineraryItem] = Field(default_factory=list)
    daily_cost_estimate: Decimal = Field(default=Decimal("0"), ge=0)
    notes: str | None = None
    warnings: list[str] = Field(default_factory=list)


class CostBreakdown(BaseModel):
    model_config = ConfigDict(extra="forbid")

    attractions: Decimal = Field(default=Decimal("0"), ge=0)
    food: Decimal = Field(default=Decimal("0"), ge=0)
    transport: Decimal = Field(default=Decimal("0"), ge=0)
    accommodation: Decimal = Field(default=Decimal("0"), ge=0)
    other: Decimal = Field(default=Decimal("0"), ge=0)
    total: Decimal = Field(default=Decimal("0"), ge=0)

    def as_dict(self) -> dict[str, Decimal]:
        return {
            "attractions": self.attractions,
            "food": self.food,
            "transport": self.transport,
            "accommodation": self.accommodation,
            "other": self.other,
        }


class TravelPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan_id: str = Field(default_factory=lambda: uuid4().hex)
    request: TravelRequest
    daily_itineraries: list[DailyItinerary] = Field(default_factory=list)
    cost_breakdown: CostBreakdown = Field(default_factory=CostBreakdown)
    total_estimated_cost: Decimal = Field(default=Decimal("0"), ge=0)
    budget_cap: Decimal = Field(default=Decimal("0"), ge=0)
    remaining_budget: Decimal = Field(default=Decimal("0"))
    currency: str = "CNY"
    budget_basis: BudgetBasis = BudgetBasis.TOTAL
    review_status: PlanReviewStatus = PlanReviewStatus.PENDING
    issues: list[ReviewIssue] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    provenance: list[SourceReference] = Field(default_factory=list)
    summary: str | None = None
    plan_version: int = Field(default=1, ge=1)
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    @property
    def per_person_estimate(self) -> Decimal:
        travelers = self.request.travelers
        return (self.total_estimated_cost / travelers) if travelers else self.total_estimated_cost

    def all_items(self):
        for day in self.daily_itineraries:
            for item in day.items:
                yield day, item


class PlannerDaySelection(BaseModel):
    """Compact LLM decision: place IDs only; schedule details are code-owned."""

    model_config = ConfigDict(extra="forbid")

    date: date
    city: str = Field(min_length=1)
    attraction_ids: list[str] = Field(default_factory=list, max_length=3)
    lunch_place_id: str | None = None
    dinner_place_id: str | None = None


class PlannerSelection(BaseModel):
    """Minimal semantic choices returned by the Planner model."""

    model_config = ConfigDict(extra="forbid")

    daily_itineraries: list[PlannerDaySelection] = Field(min_length=1, max_length=30)
