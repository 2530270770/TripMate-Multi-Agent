from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from app.core.exceptions import PlanAssemblyError
from app.models.itinerary import DailyItineraryDraft, ItineraryItemDraft, PlanDraft, PlannerDaySelection, PlannerSelection
from app.models.review import IssueCategory, IssueSeverity, ReviewIssue
from app.models.travel import (
    BudgetBasis,
    DataOrigin,
    ResearchBundle,
    TravelPace,
    TravelRequest,
)
from app.services.planning import (
    assemble_plan,
    compose_plan_draft,
    materialize_planner_selection,
    finalize_plan,
    summarize_plan,
)
from app.services.providers import MockTravelProvider
from app.services.pricing import transport_fare


async def _research_for(destinations: list[str]) -> ResearchBundle:
    provider = MockTravelProvider()
    attractions, restaurants, weather, info = [], [], [], []
    for destination in destinations:
        attractions.extend(await provider.search_attractions(destination, ["历史", "美食"], 10))
        restaurants.extend(await provider.search_restaurants(destination, ["美食"], 10))
        weather.extend(await provider.get_weather(destination, date(2026, 5, 1), date(2026, 5, 2)))
        info.extend(await provider.search_destination_info(destination))
    return ResearchBundle(
        attractions=attractions,
        restaurants=restaurants,
        weather=weather,
        destination_info=info,
    )


def _request(request_overrides: dict | None = None) -> TravelRequest:
    data = {
        "destinations": ["Osaka"],
        "start_date": date(2026, 5, 1),
        "end_date": date(2026, 5, 2),
        "travelers": 2,
        "total_budget": Decimal("100000"),
        "currency": "CNY",
        "budget_basis": BudgetBasis.TOTAL,
        "interests": ["历史", "美食"],
        "travel_pace": TravelPace.RELAXED,
    }
    if request_overrides:
        data.update(request_overrides)
    return TravelRequest.model_validate(data)


async def test_compose_and_assemble_multi_city():
    request = _request({"destinations": ["Osaka", "Kyoto"], "start_date": date(2026, 5, 1), "end_date": date(2026, 5, 4)})
    research = await _research_for(request.destinations)
    draft = compose_plan_draft(request, research)
    plan = assemble_plan(draft, request, research, plan_version=1)
    assert [day.city for day in plan.daily_itineraries] == ["Osaka", "Osaka", "Kyoto", "Kyoto"]
    assert len(plan.daily_itineraries) == 4
    assert all(day.items for day in plan.daily_itineraries)
    assert all(item.place.data_origin is DataOrigin.MOCK for _, item in plan.all_items())
    assert plan.request == request
    assert any("Mock" in warning for warning in plan.warnings)
    assert any("住宿" in warning for warning in plan.warnings)
    assert any("城际路线数据" in warning for warning in plan.warnings)
    assert plan.provenance and any(ref.kind == "place" for ref in plan.provenance)
    assert any(ref.kind == "weather" for ref in plan.provenance)


async def test_assembly_costs_are_computed_per_traveler():
    request = _request()
    research = await _research_for(["Osaka"])
    draft = compose_plan_draft(request, research)
    plan = assemble_plan(draft, request, research)
    for day, item in plan.all_items():
        expected = (item.place.estimated_cost or Decimal("0")) * request.travelers
        assert item.estimated_cost == expected
        fare = transport_fare(item.transport_mode) if item.travel_duration_from_previous_minutes else Decimal("0")
        assert item.transport_cost == fare * request.travelers
    assert plan.total_estimated_cost == sum((item.total_cost for _, item in plan.all_items()), Decimal("0"))
    assert sum((day.daily_cost_estimate for day in plan.daily_itineraries), Decimal("0")) == plan.total_estimated_cost
    assert plan.remaining_budget == request.budget_cap - plan.total_estimated_cost


async def test_budget_feedback_reduces_estimated_cost():
    request = _request({"budget_basis": BudgetBasis.PER_PERSON, "total_budget": Decimal("500")})
    research = await _research_for(["Osaka"])
    first_draft = compose_plan_draft(request, research)
    first_plan = assemble_plan(first_draft, request, research)
    feedback = [
        ReviewIssue(
            severity=IssueSeverity.ERROR,
            category=IssueCategory.BUDGET,
            description="over budget",
        )
    ]
    second_draft = compose_plan_draft(request, research, feedback=feedback)
    second_plan = assemble_plan(second_draft, request, research)
    assert second_plan.total_estimated_cost < first_plan.total_estimated_cost
    assert len(second_plan.daily_itineraries[0].items) < len(first_plan.daily_itineraries[0].items)


async def test_attractions_are_not_repeated_across_days():
    request = _request({"start_date": date(2026, 5, 1), "end_date": date(2026, 5, 3)})
    research = await _research_for(["Osaka"])
    draft = compose_plan_draft(request, research)
    plan = assemble_plan(draft, request, research)
    attraction_ids = [
        item.place.place_id for _, item in plan.all_items() if item.place.category == "attraction"
    ]
    assert len(attraction_ids) == len(set(attraction_ids))


async def test_unknown_destination_produces_explicit_warnings():
    request = _request({"destinations": ["Atlantis"]})
    research = ResearchBundle()
    draft = compose_plan_draft(request, research)
    plan = assemble_plan(draft, request, research)
    assert len(plan.daily_itineraries) == 2
    assert all(not day.items for day in plan.daily_itineraries)
    assert any("没有找到" in warning or "没有可用" in warning for warning in plan.warnings)


def test_unknown_place_id_raises_assembly_error(sample_request):
    draft = PlanDraft(
        daily_itineraries=[
            DailyItineraryDraft(
                date=date(2026, 5, 1),
                city="Osaka",
                items=[
                    ItineraryItemDraft(
                        date=date(2026, 5, 1),
                        place_id="not_in_research",
                        start_time="09:00",
                        end_time="10:00",
                        activity_description="x",
                    )
                ],
            )
        ]
    )
    with pytest.raises(PlanAssemblyError):
        assemble_plan(draft, sample_request, ResearchBundle())


async def test_finalize_and_summarize():
    request = _request()
    research = await _research_for(["Osaka"])
    plan = assemble_plan(compose_plan_draft(request, research), request, research)
    from app.models.review import ReviewResult

    passed = ReviewResult(passed=True, issues=[], summary="ok", reviewer="t")
    final = finalize_plan(plan, passed)
    assert final.review_status.value == "passed"
    text = summarize_plan(final)
    assert "预算上限" in text and "审核状态" in text
    failed = ReviewResult(
        passed=False,
        issues=[ReviewIssue(severity=IssueSeverity.ERROR, category=IssueCategory.BUDGET, description="over")],
        summary="bad",
        reviewer="t",
    )
    unresolved = finalize_plan(plan, failed, unresolved_after_attempts=2)
    assert unresolved.review_status.value == "unresolved_issues"
    assert any("重规划" in warning for warning in unresolved.warnings)


async def test_compact_planner_selection_is_materialized_by_code():
    request = _request()
    research = await _research_for(["Osaka"])
    attractions = [p for p in research.attractions if p.city == "Osaka"][:2]
    restaurants = [p for p in research.restaurants if p.city == "Osaka"]
    assert len(attractions) == 2 and len(restaurants) >= 2

    selection = PlannerSelection(
        daily_itineraries=[
            PlannerDaySelection(
                date=date(2026, 5, 1),
                city="Osaka",
                attraction_ids=[p.place_id for p in attractions],
                lunch_place_id=restaurants[0].place_id,
                dinner_place_id=restaurants[1].place_id,
            )
        ]
    )
    draft = materialize_planner_selection(selection, request, research)
    plan = assemble_plan(draft, request, research)

    items = plan.daily_itineraries[0].items
    assert len(items) == 4
    assert all(item.start_time < item.end_time for item in items)
    assert all(item.activity_description for item in items)
    assert [item.place.category for item in items].count("restaurant") == 2
    assert all(item.date == date(2026, 5, 1) for item in items)
