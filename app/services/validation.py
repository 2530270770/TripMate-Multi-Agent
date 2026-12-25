"""Deterministic itinerary validation.

Pure functions over validated models. Missing provider data produces warnings or
unknowns, never assumed impossibility. Errors are reserved for definite defects
(out-of-range dates, invalid times, overlaps, insufficient travel gaps, budget
overruns, inconsistent totals/currencies).
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal

from app.models.itinerary import CostCategory, DailyItinerary, ItineraryItem, TravelPlan
from app.models.review import IssueCategory, IssueSeverity, ReviewIssue, ReviewResult
from app.models.travel import TravelRequest
from app.services.budget import recompute_plan_costs
from app.services.pricing import PACE_MAX_MAJOR_ACTIVITIES, PACE_MAX_TOTAL_ITEMS

_HOURS_RE = re.compile(r"(\d{1,2}):(\d{2})\s*[-–—~至]\s*(\d{1,2}):(\d{2})")


def _minutes(value) -> int:
    return value.hour * 60 + value.minute


def parse_opening_hours(text: str | None) -> tuple[int, int] | None:
    """Parse simple 'HH:MM-HH:MM' evidence strings. Returns None when not parseable."""
    if not text:
        return None
    match = _HOURS_RE.search(text)
    if not match:
        return None
    open_h, open_m, close_h, close_m = (int(part) for part in match.groups())
    if not (0 <= open_h <= 23 and 0 <= close_h <= 24 and 0 <= open_m <= 59 and 0 <= close_m <= 59):
        return None
    opening = open_h * 60 + open_m
    closing = close_h * 60 + close_m
    if closing <= opening:
        return None
    return opening, closing


def _fmt(mins: int) -> str:
    return f"{mins // 60:02d}:{mins % 60:02d}"


def _issue(
    severity: IssueSeverity,
    category: IssueCategory,
    description: str,
    *,
    affected_date: date | None = None,
    affected_item: str | None = None,
    suggested_fix: str | None = None,
) -> ReviewIssue:
    return ReviewIssue(
        severity=severity,
        category=category,
        description=description,
        affected_date=affected_date,
        affected_item=affected_item,
        suggested_fix=suggested_fix,
    )


def _validate_day(day: DailyItinerary, request: TravelRequest, major_limit: int, total_limit: int) -> list[ReviewIssue]:
    issues: list[ReviewIssue] = []
    if day.date < request.start_date or day.date > request.end_date:
        issues.append(
            _issue(
                IssueSeverity.ERROR,
                IssueCategory.SCHEDULE,
                f"Day {day.date.isoformat()} is outside the trip range "
                f"{request.start_date.isoformat()}..{request.end_date.isoformat()}.",
                affected_date=day.date,
                suggested_fix="Move the day inside the trip date range or remove it.",
            )
        )
    if not day.items:
        issues.append(
            _issue(
                IssueSeverity.WARNING,
                IssueCategory.SCHEDULE,
                f"Day {day.date.isoformat()} has no planned activities.",
                affected_date=day.date,
                suggested_fix="Add activities or note explicitly that this is a free day.",
            )
        )
        return issues
    major_count = sum(1 for item in day.items if item.place.category != "restaurant")
    if major_count > major_limit:
        issues.append(
            _issue(
                IssueSeverity.WARNING,
                IssueCategory.PREFERENCE,
                f"Day {day.date.isoformat()} has {major_count} major activities, above the "
                f"{request.travel_pace.value} pace guideline of {major_limit}.",
                affected_date=day.date,
                suggested_fix="Move an activity to another day or remove one to match the requested pace.",
            )
        )
    if len(day.items) > total_limit:
        issues.append(
            _issue(
                IssueSeverity.WARNING,
                IssueCategory.PREFERENCE,
                f"Day {day.date.isoformat()} has {len(day.items)} scheduled items, above the "
                f"{request.travel_pace.value} pace guideline of {total_limit}.",
                affected_date=day.date,
                suggested_fix="Reduce the number of scheduled items for this day.",
            )
        )
    scheduled_minutes = sum(
        max(0, _minutes(item.end_time) - _minutes(item.start_time)) for item in day.items
    )
    if scheduled_minutes > 12 * 60:
        issues.append(
            _issue(
                IssueSeverity.WARNING,
                IssueCategory.PREFERENCE,
                f"Day {day.date.isoformat()} schedules more than 12 hours of activities.",
                affected_date=day.date,
                suggested_fix="Shorten the day to leave realistic breaks.",
            )
        )
    return issues


def validate_plan(plan: TravelPlan, request: TravelRequest | None = None) -> ReviewResult:
    """Run all deterministic validation rules and return a structured ReviewResult."""
    req = request or plan.request
    issues: list[ReviewIssue] = []

    day_dates = [day.date for day in plan.daily_itineraries]
    if len(set(day_dates)) != len(day_dates):
        issues.append(
            _issue(
                IssueSeverity.ERROR,
                IssueCategory.SCHEDULE,
                "The plan contains duplicate daily itineraries for the same date.",
                suggested_fix="Keep exactly one daily itinerary per date.",
            )
        )
    if not plan.daily_itineraries:
        issues.append(
            _issue(
                IssueSeverity.ERROR,
                IssueCategory.DATA_QUALITY,
                "The plan has no daily itineraries.",
                suggested_fix="Generate at least one day of activities.",
            )
        )
    total_items = sum(len(day.items) for day in plan.daily_itineraries)
    if plan.daily_itineraries and total_items == 0:
        issues.append(
            _issue(
                IssueSeverity.ERROR,
                IssueCategory.DATA_QUALITY,
                "The plan schedules no activities at all.",
                suggested_fix="Add researched places to the itinerary or report that no candidates were found.",
            )
        )
    missing_dates: list[date] = []
    current = req.start_date
    from datetime import timedelta

    while current <= req.end_date:
        if current not in day_dates:
            missing_dates.append(current)
        current += timedelta(days=1)
    for missing in missing_dates:
        issues.append(
            _issue(
                IssueSeverity.WARNING,
                IssueCategory.SCHEDULE,
                f"No itinerary is provided for {missing.isoformat()}.",
                affected_date=missing,
                suggested_fix="Add a daily itinerary for this date or mark it as a free day.",
            )
        )

    from app.services.cities import city_matches
    scheduled_cities = {day.city for day in plan.daily_itineraries}
    missing_destinations = [
        destination
        for destination in req.destinations
        if not any(city_matches(destination, city) for city in scheduled_cities)
    ]
    for destination in missing_destinations:
        issues.append(
            _issue(
                IssueSeverity.ERROR,
                IssueCategory.DATA_QUALITY,
                f"Requested destination '{destination}' has no itinerary days.",
                suggested_fix="Allocate at least one itinerary day to every requested destination or revise the trip request.",
            )
        )

    major_limit = PACE_MAX_MAJOR_ACTIVITIES.get(req.travel_pace.value, 5)
    total_limit = PACE_MAX_TOTAL_ITEMS.get(req.travel_pace.value, 7)
    seen_attractions: dict[str, date] = {}

    from app.services.cities import city_matches
    for day in plan.daily_itineraries:
        if not any(city_matches(day.city, destination) for destination in req.destinations):
            issues.append(
                _issue(
                    IssueSeverity.ERROR,
                    IssueCategory.DATA_QUALITY,
                    f"Day {day.date.isoformat()} is assigned to '{day.city}', which is not one of the requested destinations.",
                    affected_date=day.date,
                    suggested_fix="Use one of the requested destinations or correct the day city.",
                )
            )
        issues.extend(_validate_day(day, req, major_limit, total_limit))
        seen_day_places: set[str] = set()
        prev_item: ItineraryItem | None = None
        prev_end: int | None = None
        ordered = sorted(day.items, key=lambda item: (_minutes(item.start_time), _minutes(item.end_time)))
        for item in ordered:
            label = f"{day.date.isoformat()} {item.place.name}"
            if not city_matches(day.city, item.place.city):
                issues.append(
                    _issue(
                        IssueSeverity.ERROR,
                        IssueCategory.DATA_QUALITY,
                        f"'{item.place.name}' belongs to '{item.place.city}' but is scheduled on a '{day.city}' day.",
                        affected_date=day.date,
                        affected_item=item.place.name,
                        suggested_fix="Move the place to a day in its actual city or replace it with a candidate from the day's city.",
                    )
                )
            if item.place.place_id in seen_day_places:
                issues.append(
                    _issue(
                        IssueSeverity.WARNING,
                        IssueCategory.PREFERENCE,
                        f"Place '{item.place.name}' is scheduled more than once on {day.date.isoformat()}.",
                        affected_date=day.date,
                        affected_item=item.place.name,
                        suggested_fix="Use a different researched place unless the repeated visit is intentional.",
                    )
                )
            else:
                seen_day_places.add(item.place.place_id)
            if item.place.place_id not in item.source_refs:
                issues.append(
                    _issue(
                        IssueSeverity.WARNING,
                        IssueCategory.DATA_QUALITY,
                        f"Source reference for '{item.place.name}' is missing from the itinerary item.",
                        affected_date=day.date,
                        affected_item=item.place.name,
                        suggested_fix="Attach the place provider identifier to source_refs.",
                    )
                )
            if item.date != day.date:
                issues.append(
                    _issue(
                        IssueSeverity.ERROR,
                        IssueCategory.SCHEDULE,
                        f"Item '{item.place.name}' has date {item.date.isoformat()} but is listed under "
                        f"{day.date.isoformat()}.",
                        affected_date=day.date,
                        affected_item=item.place.name,
                        suggested_fix="Align the item date with its daily itinerary.",
                    )
                )
            if item.date < req.start_date or item.date > req.end_date:
                issues.append(
                    _issue(
                        IssueSeverity.ERROR,
                        IssueCategory.SCHEDULE,
                        f"Item '{item.place.name}' on {item.date.isoformat()} is outside the trip date range.",
                        affected_date=item.date,
                        affected_item=item.place.name,
                        suggested_fix="Move the activity inside the trip dates.",
                    )
                )
            if not item.place.name.strip() or not item.place.city.strip() or not item.place.place_id.strip():
                issues.append(
                    _issue(
                        IssueSeverity.ERROR,
                        IssueCategory.DATA_QUALITY,
                        "An itinerary item is missing its place name, city, or provider identifier.",
                        affected_date=day.date,
                        affected_item=item.place.name or None,
                        suggested_fix="Attach a researched place with full identifiers.",
                    )
                )
            start = _minutes(item.start_time)
            end = _minutes(item.end_time)
            if end <= start:
                issues.append(
                    _issue(
                        IssueSeverity.ERROR,
                        IssueCategory.SCHEDULE,
                        f"Item '{item.place.name}' on {day.date.isoformat()} ends at "
                        f"{_fmt(end)} which is not after its start {_fmt(start)}.",
                        affected_date=day.date,
                        affected_item=item.place.name,
                        suggested_fix="Set an end time later than the start time (or split overnight activities).",
                    )
                )
            else:
                if start < 6 * 60:
                    issues.append(
                        _issue(
                            IssueSeverity.WARNING,
                            IssueCategory.SCHEDULE,
                            f"Item '{item.place.name}' starts before 06:00 on {day.date.isoformat()}.",
                            affected_date=day.date,
                            affected_item=item.place.name,
                            suggested_fix="Move the activity to a more reasonable hour.",
                        )
                    )
                if end > 23 * 60:
                    issues.append(
                        _issue(
                            IssueSeverity.WARNING,
                            IssueCategory.SCHEDULE,
                            f"Item '{item.place.name}' ends after 23:00 on {day.date.isoformat()}.",
                            affected_date=day.date,
                            affected_item=item.place.name,
                            suggested_fix="Move the activity earlier or remove it.",
                        )
                    )
                hours = parse_opening_hours(item.place.opening_hours)
                if hours is not None:
                    opening, closing = hours
                    if start < opening or end > closing:
                        issues.append(
                            _issue(
                                IssueSeverity.WARNING,
                                IssueCategory.SCHEDULE,
                                f"'{item.place.name}' is scheduled {_fmt(start)}-{_fmt(end)} on "
                                f"{day.date.isoformat()}, outside the reported hours "
                                f"{item.place.opening_hours} (source: {item.place.source_name}, "
                                f"{item.place.data_origin.value}).",
                                affected_date=day.date,
                                affected_item=item.place.name,
                                suggested_fix="Check the opening hours with the official source and adjust the time.",
                            )
                        )
                if item.place.estimated_cost is None and item.place.category != "restaurant":
                    issues.append(
                        _issue(
                            IssueSeverity.WARNING,
                            IssueCategory.DATA_QUALITY,
                            f"Price data is unavailable for '{item.place.name}'; its cost was treated as 0.",
                            affected_date=day.date,
                            affected_item=item.place.name,
                            suggested_fix="Verify the price with an official source or disclose the missing estimate.",
                        )
                    )

            if prev_item is not None and prev_end is not None:
                gap = start - prev_end
                if gap < 0:
                    issues.append(
                        _issue(
                            IssueSeverity.ERROR,
                            IssueCategory.SCHEDULE,
                            f"Activities overlap on {day.date.isoformat()}: '{prev_item.place.name}' ends at "
                            f"{_fmt(prev_end)} but '{item.place.name}' starts at {_fmt(start)}.",
                            affected_date=day.date,
                            affected_item=item.place.name,
                            suggested_fix="Move one activity so the two time ranges do not overlap.",
                        )
                    )
                else:
                    travel = item.travel_duration_from_previous_minutes
                    if travel is not None and gap < travel:
                        issues.append(
                            _issue(
                                IssueSeverity.ERROR,
                                IssueCategory.ROUTE,
                                f"Insufficient travel time on {day.date.isoformat()} between "
                                f"'{prev_item.place.name}' and '{item.place.name}': gap is {gap} minutes "
                                f"but the travel estimate is {travel} minutes.",
                                affected_date=day.date,
                                affected_item=item.place.name,
                                suggested_fix="Delay the next activity or shorten/skip the previous one.",
                            )
                        )
            travel = item.travel_duration_from_previous_minutes
            if travel is not None and travel > 180:
                issues.append(
                    _issue(
                        IssueSeverity.WARNING,
                        IssueCategory.ROUTE,
                        f"Travel from the previous stop to '{item.place.name}' is estimated at {travel} minutes.",
                        affected_date=day.date,
                        affected_item=item.place.name,
                        suggested_fix="Consider regrouping nearby activities to reduce travel time.",
                    )
                )
            if item.place.category == "attraction":
                if item.place.place_id in seen_attractions:
                    issues.append(
                        _issue(
                            IssueSeverity.WARNING,
                            IssueCategory.PREFERENCE,
                            f"Attraction '{item.place.name}' is scheduled more than once "
                            f"(also on {seen_attractions[item.place.place_id].isoformat()}).",
                            affected_date=day.date,
                            affected_item=item.place.name,
                            suggested_fix="Replace the repeated visit with another candidate or remove it.",
                        )
                    )
                else:
                    seen_attractions[item.place.place_id] = day.date
            prev_item = item
            prev_end = end

    # Cost / currency integrity.
    for day in plan.daily_itineraries:
        for item in day.items:
            if item.currency != req.currency:
                issues.append(
                    _issue(
                        IssueSeverity.ERROR,
                        IssueCategory.DATA_QUALITY,
                        f"Item '{item.place.name}' is priced in {item.currency} but the trip budget is in "
                        f"{req.currency}; silent currency mixing is not allowed.",
                        affected_date=day.date,
                        affected_item=item.place.name,
                        suggested_fix="Provide prices in the trip currency or add a sourced conversion step.",
                    )
                )
            if item.transport_cost > 0 and item.transport_currency != req.currency:
                issues.append(
                    _issue(
                        IssueSeverity.ERROR,
                        IssueCategory.DATA_QUALITY,
                        f"Transport for '{item.place.name}' is priced in {item.transport_currency} but the trip "
                        f"budget is in {req.currency}.",
                        affected_date=day.date,
                        affected_item=item.place.name,
                        suggested_fix="Provide transport estimates in the trip currency.",
                    )
                )
    if plan.currency != req.currency:
        issues.append(
            _issue(
                IssueSeverity.ERROR,
                IssueCategory.DATA_QUALITY,
                f"Plan currency {plan.currency} does not match the request currency {req.currency}.",
                suggested_fix="Regenerate the plan in the requested currency.",
            )
        )

    recomputed = recompute_plan_costs(plan)
    if recomputed.total_estimated_cost != plan.total_estimated_cost or recomputed.cost_breakdown != plan.cost_breakdown:
        issues.append(
            _issue(
                IssueSeverity.ERROR,
                IssueCategory.DATA_QUALITY,
                f"Stored cost totals are out of date: stored total {plan.total_estimated_cost} vs recomputed "
                f"total {recomputed.total_estimated_cost}. Totals must be recomputed from items.",
                suggested_fix="Recompute the cost breakdown and totals from itinerary items.",
            )
        )
    for day in plan.daily_itineraries:
        expected_daily = sum((item.total_cost for item in day.items), Decimal("0"))
        if day.daily_cost_estimate != expected_daily:
            issues.append(
                _issue(
                    IssueSeverity.ERROR,
                    IssueCategory.DATA_QUALITY,
                    f"Daily cost on {day.date.isoformat()} is stored as {day.daily_cost_estimate} but items sum to "
                    f"{expected_daily}.",
                    affected_date=day.date,
                    suggested_fix="Recompute the daily cost estimate from its items.",
                )
            )

    total_for_budget = recomputed.total_estimated_cost
    if total_for_budget > req.budget_cap:
        overage = total_for_budget - req.budget_cap
        issues.append(
            _issue(
                IssueSeverity.ERROR,
                IssueCategory.BUDGET,
                f"Estimated total {total_for_budget} {req.currency} exceeds the budget cap "
                f"{req.budget_cap} {req.currency} ({req.budget_basis.value}; over by {overage}).",
                suggested_fix=(
                    "Reduce estimated costs: choose cheaper places or restaurants, drop optional activities, "
                    "or raise the budget with the user."
                ),
            )
        )

    error_count = sum(1 for issue in issues if issue.severity is IssueSeverity.ERROR)
    warning_count = sum(1 for issue in issues if issue.severity is IssueSeverity.WARNING)
    summary = (
        f"Deterministic validation: {len(plan.daily_itineraries)} day(s), "
        f"{sum(len(day.items) for day in plan.daily_itineraries)} item(s), "
        f"{error_count} error(s), {warning_count} warning(s)."
    )
    return ReviewResult(
        passed=error_count == 0,
        issues=issues,
        summary=summary,
        reviewer="deterministic",
    )


__all__ = ["validate_plan", "parse_opening_hours"]
