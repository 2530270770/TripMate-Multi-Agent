from __future__ import annotations

from datetime import date
from decimal import Decimal

from app.models.review import IssueCategory, IssueSeverity, ReviewResult
from app.models.travel import TravelRequest
from app.services.budget import compute_cost_breakdown, recompute_plan_costs
from app.services.validation import parse_opening_hours, validate_plan
from tests.helpers import make_item, make_place, make_plan, sample_request_data


def base_plan(request: TravelRequest):
    place = make_place("p1", cost=Decimal("100"))
    day1 = date(2026, 5, 1)
    day2 = date(2026, 5, 2)
    return make_plan(
        request,
        [
            (day1, "Osaka", [make_item(day1, place, cost=Decimal("200"))]),
            (day2, "Osaka", [make_item(day2, place, cost=Decimal("200"))]),
        ],
    )


def test_valid_plan_passes_without_errors(sample_request):
    plan = base_plan(sample_request)
    result = validate_plan(plan)
    assert result.passed
    assert result.errors == []
    assert result.reviewer == "deterministic"
    assert plan.total_estimated_cost == Decimal("400")
    assert plan.remaining_budget == Decimal("1600")
    assert plan.cost_breakdown.attractions == Decimal("400")


def test_overlapping_activities_are_errors(sample_request):
    place = make_place("p1", cost=Decimal("0"))
    day1 = date(2026, 5, 1)
    day2 = date(2026, 5, 2)
    plan = make_plan(
        sample_request,
        [
            (day1, "Osaka", [
                make_item(day1, place, start="09:00", end="10:00"),
                make_item(day1, place, start="09:30", end="10:30"),
            ]),
            (day2, "Osaka", [make_item(day2, place)]),
        ],
    )
    result = validate_plan(plan)
    assert not result.passed
    assert any(issue.category is IssueCategory.SCHEDULE and "overlap" in issue.description for issue in result.errors)


def test_end_time_before_start_time_is_error(sample_request):
    place = make_place("p1", cost=Decimal("0"))
    day1, day2 = date(2026, 5, 1), date(2026, 5, 2)
    plan = make_plan(
        sample_request,
        [
            (day1, "Osaka", [make_item(day1, place, start="10:00", end="09:00")]),
            (day2, "Osaka", [make_item(day2, place)]),
        ],
    )
    result = validate_plan(plan)
    assert not result.passed
    assert any("not after its start" in issue.description for issue in result.errors)


def test_out_of_range_day_is_error(sample_request):
    place = make_place("p1", cost=Decimal("0"))
    plan = make_plan(
        sample_request,
        [(date(2026, 5, 5), "Osaka", [make_item(date(2026, 5, 5), place)])],
    )
    result = validate_plan(plan)
    assert not result.passed
    assert any("outside the trip range" in issue.description or "outside the trip date range" in issue.description for issue in result.errors)


def test_budget_overflow_is_error(sample_request):
    request = TravelRequest.model_validate({**sample_request_data(), "total_budget": Decimal("300")})
    plan = base_plan(request)
    result = validate_plan(plan)
    assert not result.passed
    assert any(issue.category is IssueCategory.BUDGET and issue.severity is IssueSeverity.ERROR for issue in result.issues)
    budget_issue = next(issue for issue in result.issues if issue.category is IssueCategory.BUDGET)
    assert "exceeds the budget cap" in budget_issue.description
    assert budget_issue.suggested_fix


def test_missing_day_is_warning_not_error(sample_request):
    place = make_place("p1", cost=Decimal("0"))
    day1 = date(2026, 5, 1)
    plan = make_plan(sample_request, [(day1, "Osaka", [make_item(day1, place)])])
    result = validate_plan(plan)
    assert result.passed
    assert any("No itinerary is provided for 2026-05-02" in issue.description for issue in result.issues)
    assert all(issue.severity is not IssueSeverity.ERROR for issue in result.issues)


def test_pace_load_warning(sample_request):
    request = TravelRequest.model_validate({**sample_request_data(), "travel_pace": "relaxed"})
    place = make_place("p1", cost=Decimal("0"))
    day1, day2 = date(2026, 5, 1), date(2026, 5, 2)
    slots = [("09:00", "09:30"), ("09:40", "10:10"), ("10:20", "10:50"), ("11:00", "11:30"), ("11:40", "12:10")]
    items = [make_item(day1, place, start=start, end=end) for start, end in slots]
    plan = make_plan(request, [(day1, "Osaka", items), (day2, "Osaka", [make_item(day2, place)])])
    result = validate_plan(plan)
    assert result.passed
    assert any(issue.category is IssueCategory.PREFERENCE and "pace guideline" in issue.description for issue in result.issues)


def test_travel_time_gap_is_route_error(sample_request):
    place = make_place("p1", cost=Decimal("0"))
    day1, day2 = date(2026, 5, 1), date(2026, 5, 2)
    plan = make_plan(
        sample_request,
        [
            (day1, "Osaka", [
                make_item(day1, place, start="09:00", end="10:00"),
                make_item(day1, place, start="10:15", end="11:15", travel_minutes=30),
            ]),
            (day2, "Osaka", [make_item(day2, place)]),
        ],
    )
    result = validate_plan(plan)
    assert not result.passed
    assert any(issue.category is IssueCategory.ROUTE and "Insufficient travel time" in issue.description for issue in result.errors)


def test_opening_hours_warning(sample_request):
    place = make_place("p1", cost=Decimal("0"), hours="09:00-09:30")
    day1, day2 = date(2026, 5, 1), date(2026, 5, 2)
    plan = make_plan(
        sample_request,
        [
            (day1, "Osaka", [make_item(day1, place, start="09:00", end="10:00")]),
            (day2, "Osaka", [make_item(day2, place)]),
        ],
    )
    result = validate_plan(plan)
    assert result.passed
    assert any("outside the reported hours" in issue.description for issue in result.issues)


def test_currency_mismatch_is_error(sample_request):
    place = make_place("p1", cost=Decimal("100"), currency="USD")
    day1, day2 = date(2026, 5, 1), date(2026, 5, 2)
    plan = make_plan(
        sample_request,
        [
            (day1, "Osaka", [make_item(day1, place, cost=Decimal("200"))]),
            (day2, "Osaka", [make_item(day2, place, cost=Decimal("200"))]),
        ],
    )
    result = validate_plan(plan)
    assert not result.passed
    assert any("silent currency mixing" in issue.description for issue in result.errors)


def test_stale_totals_are_detected(sample_request):
    plan = base_plan(sample_request)
    plan.total_estimated_cost += Decimal("1")
    result = validate_plan(plan)
    assert not result.passed
    assert any("Stored cost totals are out of date" in issue.description for issue in result.errors)


def test_unknown_price_is_warning(sample_request):
    place = make_place("p1", cost=None)
    day1, day2 = date(2026, 5, 1), date(2026, 5, 2)
    plan = make_plan(
        sample_request,
        [
            (day1, "Osaka", [make_item(day1, place)]),
            (day2, "Osaka", [make_item(day2, place)]),
        ],
    )
    result = validate_plan(plan)
    assert result.passed
    assert any("Price data is unavailable" in issue.description for issue in result.issues)


def test_empty_plan_is_error(sample_request):
    plan = make_plan(sample_request, [])
    result = validate_plan(plan)
    assert not result.passed
    assert any("no daily itineraries" in issue.description for issue in result.errors)


def test_plan_with_days_but_no_items_is_error(sample_request):
    plan = make_plan(
        sample_request,
        [(date(2026, 5, 1), "Osaka", []), (date(2026, 5, 2), "Osaka", [])],
    )
    result = validate_plan(plan)
    assert not result.passed
    assert any("schedules no activities" in issue.description for issue in result.errors)


def test_opening_hours_parser():
    assert parse_opening_hours("09:00-17:00") == (540, 1020)
    assert parse_opening_hours("09:00 - 17:30") == (540, 1050)
    assert parse_opening_hours("24h") is None
    assert parse_opening_hours(None) is None
    assert parse_opening_hours("17:00-09:00") is None


def test_cost_breakdown_and_recompute(sample_request):
    plan = base_plan(sample_request)
    copy = plan.model_copy(deep=True)
    copy.total_estimated_cost = Decimal("999999")
    refreshed = recompute_plan_costs(copy)
    assert refreshed.total_estimated_cost == Decimal("400")
    breakdown = compute_cost_breakdown(refreshed)
    assert breakdown.total == Decimal("400")
    assert breakdown.transport == Decimal("0")


def test_review_result_derives_passed_from_errors():
    from app.models.review import ReviewIssue

    issue = ReviewIssue(severity=IssueSeverity.ERROR, category=IssueCategory.OTHER, description="bad")
    result = ReviewResult(passed=True, issues=[issue], summary="x", reviewer="test")
    assert result.passed is False
    combined = ReviewResult(passed=True, issues=[issue], reviewer="x")
    assert combined.passed is False


def test_requested_destinations_must_all_have_itinerary_days(sample_request):
    request = TravelRequest.model_validate(
        {**sample_request_data(), "destinations": ["Osaka", "Kyoto"]}
    )
    osaka = make_place("osaka-1", city="Osaka", cost="0")
    day1, day2 = date(2026, 5, 1), date(2026, 5, 2)
    plan = make_plan(
        request,
        [
            (day1, "Osaka", [make_item(day1, osaka)]),
            (day2, "Osaka", [make_item(day2, osaka)]),
        ],
    )
    result = validate_plan(plan)
    assert not result.passed
    assert any(
        "Requested destination 'Kyoto' has no itinerary days" in issue.description
        for issue in result.errors
    )


def test_place_city_must_match_daily_itinerary_city(sample_request):
    kyoto_place = make_place("kyoto-1", city="Kyoto", cost="0")
    day1, day2 = date(2026, 5, 1), date(2026, 5, 2)
    plan = make_plan(
        sample_request,
        [
            (day1, "Osaka", [make_item(day1, kyoto_place)]),
            (day2, "Osaka", [make_item(day2, make_place("osaka-2", cost="0"))]),
        ],
    )
    result = validate_plan(plan)
    assert not result.passed
    assert any(
        "belongs to 'Kyoto' but is scheduled on a 'Osaka' day" in issue.description
        for issue in result.errors
    )


def test_repeated_place_and_missing_source_ref_are_reported(sample_request):
    place = make_place("repeat-1", cost="0")
    day1, day2 = date(2026, 5, 1), date(2026, 5, 2)
    first = make_item(day1, place, start="09:00", end="10:00")
    second = make_item(day1, place, start="11:00", end="12:00")
    first.source_refs = []
    second.source_refs = []
    plan = make_plan(
        sample_request,
        [
            (day1, "Osaka", [first, second]),
            (day2, "Osaka", [make_item(day2, make_place("repeat-2", cost="0"))]),
        ],
    )
    result = validate_plan(plan)
    assert any(
        "scheduled more than once on 2026-05-01" in issue.description
        for issue in result.issues
    )
    assert any(
        "Source reference for 'Place repeat-1' is missing" in issue.description
        for issue in result.issues
    )
