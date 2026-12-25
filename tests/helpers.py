"""Shared test factories and scripted chat model."""

from __future__ import annotations

import asyncio
import time
from datetime import date, datetime, time as dt_time, timezone
from decimal import Decimal
from typing import Any, Callable

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import ConfigDict, Field

from app.models.itinerary import (
    CostCategory,
    DailyItinerary,
    ItineraryItem,
    TravelPlan,
)
from app.models.travel import (
    BudgetBasis,
    DataOrigin,
    Place,
    TravelPace,
    TravelRequest,
)
from app.services.budget import recompute_plan_costs


def make_place(
    place_id: str = "p1",
    *,
    name: str | None = None,
    city: str = "Osaka",
    category: str = "attraction",
    cost: Decimal | str | None = Decimal("100"),
    duration: int = 90,
    hours: str | None = "09:00-17:00",
    tags: list[str] | None = None,
    data_origin: DataOrigin = DataOrigin.MOCK,
    currency: str = "CNY",
    rating: float | None = 4.5,
) -> Place:
    return Place(
        place_id=place_id,
        name=name or f"Place {place_id}",
        city=city,
        category=category,
        tags=tags or ["历史"],
        estimated_visit_duration_minutes=duration,
        estimated_cost=Decimal(str(cost)) if cost is not None else None,
        currency=currency,
        opening_hours=hours,
        rating=rating,
        source_name="Test fixture",
        source_url=None,
        retrieved_at=datetime.now(timezone.utc),
        data_origin=data_origin,
    )


def make_item(
    day: date,
    place: Place,
    *,
    start: str = "09:00",
    end: str = "10:00",
    cost: Decimal | None = None,
    transport_cost: Decimal | str = "0",
    transport_currency: str | None = None,
    travel_minutes: int | None = None,
    category: CostCategory | None = None,
) -> ItineraryItem:
    if category is None:
        category = CostCategory.FOOD if place.category == "restaurant" else CostCategory.ATTRACTIONS
    start_time = dt_time.fromisoformat(start)
    end_time = dt_time.fromisoformat(end)
    return ItineraryItem(
        date=day,
        place=place,
        start_time=start_time,
        end_time=end_time,
        activity_description=f"Visit {place.name}",
        estimated_cost=cost if cost is not None else Decimal("0"),
        currency=place.currency or "CNY",
        cost_category=category,
        transport_cost=Decimal(str(transport_cost)),
        transport_currency=transport_currency,
        travel_duration_from_previous_minutes=travel_minutes,
        transport_mode=None,
        source_refs=[place.place_id],
    )


def make_plan(
    request: TravelRequest,
    day_specs: list[tuple[date, str, list[ItineraryItem]]],
    *,
    plan_version: int = 1,
) -> TravelPlan:
    days = [
        DailyItinerary(date=day_date, city=city, items=items, notes=None)
        for day_date, city, items in day_specs
    ]
    plan = TravelPlan(
        request=request,
        daily_itineraries=days,
        plan_version=plan_version,
        warnings=[],
    )
    return recompute_plan_costs(plan)


def sample_request_data() -> dict[str, Any]:
    return {
        "destinations": ["Osaka"],
        "start_date": date(2026, 5, 1),
        "end_date": date(2026, 5, 2),
        "travelers": 2,
        "total_budget": Decimal("2000"),
        "currency": "CNY",
        "budget_basis": BudgetBasis.TOTAL,
        "interests": ["历史", "美食"],
        "travel_pace": TravelPace.MODERATE,
    }


def demo_request() -> TravelRequest:
    return TravelRequest(
        destinations=["Osaka", "Kyoto"],
        start_date=date(2026, 5, 1),
        end_date=date(2026, 5, 5),
        travelers=2,
        total_budget=Decimal("8000"),
        currency="CNY",
        budget_basis=BudgetBasis.PER_PERSON,
        interests=["动漫", "美食", "自然", "历史"],
        travel_pace=TravelPace.RELAXED,
        requirements=["尽量不折返", "包含本地美食"],
    )


class ScriptedChatModel(BaseChatModel):
    """Fake chat model returning scripted AIMessages; records inputs and optional usage/delay."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    script: list[AIMessage] = Field(default_factory=list)
    default_response: str = "done"
    delay: float = 0.0
    calls: list[list[BaseMessage]] = Field(default_factory=list)
    bound_tools: list[list[str]] = Field(default_factory=list)
    responder: Callable[[list[BaseMessage]], AIMessage] | None = None

    @property
    def _llm_type(self) -> str:
        return "scripted-test"

    def bind_tools(self, tools, *, tool_choice=None, **kwargs):  # type: ignore[override]
        names: list[str] = []
        for tool in tools or []:
            name = tool.get("name") if isinstance(tool, dict) else getattr(tool, "name", None)
            if name:
                names.append(str(name))
        self.bound_tools.append(names)
        return self.bind(tools=tools, tool_choice=tool_choice, **kwargs)

    def _next(self, messages: list[BaseMessage]) -> AIMessage:
        self.calls.append(list(messages))
        if self.responder is not None:
            return self.responder(list(messages))
        if self.script:
            return self.script.pop(0)
        return AIMessage(content=self.default_response)

    def _generate(self, messages, stop=None, run_manager=None, **kwargs: Any) -> ChatResult:
        if self.delay:
            time.sleep(self.delay)
        return ChatResult(generations=[ChatGeneration(message=self._next(list(messages)))])

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs: Any) -> ChatResult:
        if self.delay:
            await asyncio.sleep(self.delay)
        return ChatResult(generations=[ChatGeneration(message=self._next(list(messages)))])


__all__ = [
    "ScriptedChatModel",
    "demo_request",
    "make_item",
    "make_place",
    "make_plan",
    "sample_request_data",
]
