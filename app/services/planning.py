"""Planner support: deterministic draft composition (used by the mock LLM) and
plan assembly (code-owned costs/provenance).

The LLM proposes a PlanDraft that references research places by id; this module
turns that draft into a validated TravelPlan and recomputes all money fields.
The deterministic composer is the offline fallback used by the mock provider.
"""

from __future__ import annotations

from datetime import date, time, timedelta
from decimal import Decimal
from uuid import uuid4

from app.core.exceptions import PlanAssemblyError
from app.models.itinerary import (
    CostCategory,
    DailyItinerary,
    DailyItineraryDraft,
    ItineraryItem,
    ItineraryItemDraft,
    PlanDraft,
    PlannerSelection,
    PlanReviewStatus,
    TravelPlan,
)
from app.models.review import IssueCategory, IssueSeverity, ReviewIssue, utcnow
from app.models.travel import (
    DataOrigin,
    Place,
    ResearchBundle,
    TravelRequest,
)
from app.services.budget import recompute_plan_costs
from app.services.cities import city_matches
from app.services.pricing import (
    DAY_END_MINUTES,
    DAY_START_MINUTES,
    DEFAULT_MEAL_DURATION_MINUTES,
    DEFAULT_TRANSPORT_MODE,
    DEFAULT_VISIT_DURATION_MINUTES,
    LUNCH_TARGET_MINUTES,
    MEAL_TRAVEL_MINUTES,
    MOCK_FARE_CURRENCY,
    ATTRACTION_TRAVEL_MINUTES,
    PACE_ATTRACTIONS_PER_DAY,
    transport_fare,
)
from app.services.validation import parse_opening_hours

_TRANSPORT_LABELS = {
    "walking": "步行",
    "transit": "公共交通",
    "driving": "驾车",
    "other": "其他交通",
}


def _unique(items: list[str]) -> list[str]:
    return list(dict.fromkeys(item for item in items if item))


def _interest_score(place: Place, interests: list[str]) -> int:
    if not interests:
        return 0
    score = 0
    lowered_tags = [tag.lower() for tag in place.tags]
    for interest in interests:
        needle = interest.lower().strip()
        if not needle:
            continue
        for tag in lowered_tags:
            if needle in tag or tag in needle:
                score += 1
    return score


def _default_transport_mode(request: TravelRequest) -> str:
    for pref in request.transport_preferences:
        lowered = pref.lower()
        if "步行" in pref or "walk" in lowered:
            return "walking"
        if "自驾" in pref or "驾车" in pref or "drive" in lowered or "租车" in pref:
            return "driving"
        if "公交" in pref or "地铁" in pref or "transit" in lowered or "public" in lowered:
            return "transit"
    return DEFAULT_TRANSPORT_MODE


def pick_transport_mode(request: TravelRequest) -> str:
    return _default_transport_mode(request)


def _allocate_days(request: TravelRequest) -> tuple[list[tuple[str, list[date]]], list[str]]:
    warnings: list[str] = []
    destinations = list(request.destinations)
    total_days = request.duration_days
    if len(destinations) > total_days:
        warnings.append(
            f"行程只有 {total_days} 天，无法覆盖全部 {len(destinations)} 个目的地；"
            f"已忽略：{'、'.join(destinations[total_days:])}。"
        )
        destinations = destinations[:total_days]
    base, remainder = divmod(total_days, len(destinations))
    plan: list[tuple[str, list[date]]] = []
    offset = 0
    for index, destination in enumerate(destinations):
        count = base + (1 if index < remainder else 0)
        dates = [request.start_date + timedelta(days=offset + step) for step in range(count)]
        offset += count
        plan.append((destination, dates))
    return plan, warnings


def _sort_attractions(places: list[Place], interests: list[str], budget_pressure: bool) -> list[Place]:
    if budget_pressure:
        return sorted(
            places,
            key=lambda place: (
                place.estimated_cost is None,
                place.estimated_cost if place.estimated_cost is not None else Decimal("999999"),
                -_interest_score(place, interests),
                place.name,
            ),
        )
    return sorted(
        places,
        key=lambda place: (
            -_interest_score(place, interests),
            -(place.rating or 0.0),
            place.name,
        ),
    )


def _sort_restaurants(places: list[Place], interests: list[str], budget_pressure: bool) -> list[Place]:
    if budget_pressure:
        return sorted(
            places,
            key=lambda place: (
                place.estimated_cost is None,
                place.estimated_cost if place.estimated_cost is not None else Decimal("999999"),
                place.name,
            ),
        )
    return sorted(
        places,
        key=lambda place: (-_interest_score(place, interests), -(place.rating or 0.0), place.name),
    )


def _meal_fits(place: Place, start_minutes: int, end_minutes: int) -> bool:
    """Exclude places whose reported hours cannot cover the meal window (unknown hours are kept)."""
    hours = parse_opening_hours(place.opening_hours)
    if hours is None:
        return True
    opening, closing = hours
    return opening <= start_minutes and end_minutes <= closing


def _minutes_to_time(minutes: int) -> time:
    minutes = max(0, min(minutes, 23 * 60 + 59))
    return time(minutes // 60, minutes % 60)


def _to_minutes(value: time) -> int:
    return value.hour * 60 + value.minute


def _make_item(
    day_date: date,
    place: Place,
    start: int,
    end: int,
    description: str,
    *,
    is_first: bool,
    travel_minutes: int,
    mode: str | None,
) -> ItineraryItemDraft:
    travel = None if is_first else travel_minutes
    mode_value = mode if travel is not None else None
    transport_text = None
    if travel is not None and mode_value is not None:
        transport_text = f"{_TRANSPORT_LABELS.get(mode_value, mode_value)}（模型估算）"
    return ItineraryItemDraft(
        date=day_date,
        place_id=place.place_id,
        start_time=_minutes_to_time(start),
        end_time=_minutes_to_time(end),
        activity_description=description,
        transport_from_previous=transport_text,
        travel_duration_from_previous_minutes=travel,
        transport_mode=mode_value if mode_value in {"walking", "transit", "driving", "other"} else "other",
    )


def _schedule_day(
    day_date: date,
    attractions: list[Place],
    lunch: Place | None,
    dinner: Place | None,
    mode: str,
) -> list[ItineraryItemDraft]:
    items: list[ItineraryItemDraft] = []
    current = DAY_START_MINUTES
    lunch_done = False
    first = True

    for place in attractions:
        duration = place.estimated_visit_duration_minutes or DEFAULT_VISIT_DURATION_MINUTES
        travel = 0 if first else ATTRACTION_TRAVEL_MINUTES
        start = current + travel
        end = start + duration
        if not lunch_done and lunch is not None and start < LUNCH_TARGET_MINUTES < end:
            lunch_start = max(LUNCH_TARGET_MINUTES, current + MEAL_TRAVEL_MINUTES)
            lunch_end = lunch_start + DEFAULT_MEAL_DURATION_MINUTES
            items.append(
                _make_item(
                    day_date,
                    lunch,
                    lunch_start,
                    lunch_end,
                    f"午餐：{lunch.name}",
                    is_first=first,
                    travel_minutes=MEAL_TRAVEL_MINUTES,
                    mode="walking",
                )
            )
            current = lunch_end
            lunch_done = True
            first = False
            travel = ATTRACTION_TRAVEL_MINUTES
            start = current + travel
            end = start + duration
        if end > DAY_END_MINUTES:
            break
        items.append(
            _make_item(
                day_date,
                place,
                start,
                end,
                f"参观{place.name}",
                is_first=first,
                travel_minutes=travel,
                mode=mode,
            )
        )
        current = end
        first = False

    if not lunch_done and lunch is not None:
        start = max(LUNCH_TARGET_MINUTES, current + (MEAL_TRAVEL_MINUTES if not first else 0))
        if start + DEFAULT_MEAL_DURATION_MINUTES <= 14 * 60 + 30:
            items.append(
                _make_item(
                    day_date,
                    lunch,
                    start,
                    start + DEFAULT_MEAL_DURATION_MINUTES,
                    f"午餐：{lunch.name}",
                    is_first=first,
                    travel_minutes=MEAL_TRAVEL_MINUTES,
                    mode="walking",
                )
            )
            current = start + DEFAULT_MEAL_DURATION_MINUTES
            first = False

    if dinner is not None:
        start = max(18 * 60, current + (MEAL_TRAVEL_MINUTES if not first else 0))
        if start + DEFAULT_MEAL_DURATION_MINUTES <= 21 * 60:
            items.append(
                _make_item(
                    day_date,
                    dinner,
                    start,
                    start + DEFAULT_MEAL_DURATION_MINUTES,
                    f"晚餐：{dinner.name}",
                    is_first=first,
                    travel_minutes=MEAL_TRAVEL_MINUTES,
                    mode="walking",
                )
            )
    return items


def compose_plan_draft(
    request: TravelRequest,
    research: ResearchBundle,
    feedback: list[ReviewIssue] | None = None,
    previous_plan: TravelPlan | None = None,
) -> PlanDraft:
    """Deterministically compose a PlanDraft from research (mock planning fallback).

    Reacts to budget error feedback by choosing cheaper candidates, reducing
    daily load and skipping dinner. Other feedback is left to the LLM planner.
    """
    issues = [
        issue if isinstance(issue, ReviewIssue) else ReviewIssue.model_validate(issue)
        for issue in (feedback or [])
    ]
    budget_pressure = any(
        issue.category is IssueCategory.BUDGET and issue.severity is IssueSeverity.ERROR for issue in issues
    )
    pace_pressure = any(
        issue.category is IssueCategory.PREFERENCE and issue.severity is IssueSeverity.ERROR for issue in issues
    )
    interests = list(request.interests)
    base_per_day = PACE_ATTRACTIONS_PER_DAY.get(request.travel_pace, 3)
    per_day = base_per_day - (2 if budget_pressure else 0) - (1 if pace_pressure else 0)
    per_day = max(1, per_day)
    include_dinner = not budget_pressure
    mode = _default_transport_mode(request)

    city_days, warnings = _allocate_days(request)
    multi_city = len(request.destinations) > 1
    global_day_index = 0
    draft_days: list[DailyItineraryDraft] = []

    for destination, dates in city_days:
        attractions_pool = [p for p in research.attractions if city_matches(destination, p.city)]
        if not attractions_pool and not multi_city:
            attractions_pool = list(research.attractions)
        restaurants = [p for p in research.restaurants if city_matches(destination, p.city)]
        if not restaurants and not multi_city:
            restaurants = list(research.restaurants)

        attractions_sorted = _sort_attractions(attractions_pool, interests, budget_pressure)
        restaurants_sorted = _sort_restaurants(restaurants, interests, budget_pressure)
        lunch_pool = [place for place in restaurants_sorted if _meal_fits(place, 12 * 60, 13 * 60 + 30)]
        dinner_pool = [place for place in restaurants_sorted if _meal_fits(place, 18 * 60, 19 * 60 + 30)]
        needed = per_day * len(dates)
        if len(attractions_sorted) < needed:
            warnings.append(
                f"{destination} 只有 {len(attractions_sorted)} 个候选景点，少于按行程节奏预估的 {needed} 个；"
                "部分日期活动会减少。"
            )
        if not attractions_sorted:
            warnings.append(f"没有找到 {destination} 的候选景点数据，无法安排游览活动。")
        if not restaurants_sorted:
            warnings.append(f"没有找到 {destination} 的候选餐厅数据，行程未安排用餐地点。")

        cursor = 0
        for local_index, day_date in enumerate(dates):
            day_attractions = attractions_sorted[cursor : cursor + per_day]
            cursor += per_day
            lunch = None
            dinner = None
            if lunch_pool:
                if budget_pressure:
                    lunch = lunch_pool[global_day_index % len(lunch_pool)]
                else:
                    lunch = lunch_pool[local_index % len(lunch_pool)]
            if include_dinner and dinner_pool:
                dinner = dinner_pool[local_index % len(dinner_pool)]
                if lunch is not None and dinner.place_id == lunch.place_id and len(dinner_pool) > 1:
                    dinner = dinner_pool[(local_index + 1) % len(dinner_pool)]
            items = _schedule_day(day_date, day_attractions, lunch, dinner, mode)
            notes = None
            if not items:
                notes = f"没有可用的 {destination} 调研数据，未安排活动。"
            draft_days.append(
                DailyItineraryDraft(date=day_date, city=destination, notes=notes, items=items)
            )
            global_day_index += 1

    # 'previous_plan' is accepted for parity with the LLM planner; the deterministic
    # composer rebuilds from research and feedback, so it needs no mutation here.
    _ = previous_plan
    return PlanDraft(
        daily_itineraries=draft_days,
        warnings=_unique(warnings),
        summary=(
            f"{request.duration_days} 天行程：{'、'.join(request.destinations)}"
            f"（{request.travelers} 人，预算口径 {request.budget_basis.value}）。"
        ),
    )



def materialize_planner_selection(
    selection: PlannerSelection,
    request: TravelRequest,
    research: ResearchBundle,
) -> PlanDraft:
    """Expand compact model choices into a complete schedule deterministically."""
    lookup = research.place_lookup()
    mode = _default_transport_mode(request)
    days: list[DailyItineraryDraft] = []
    for selected_day in selection.daily_itineraries:
        attractions = [lookup[place_id] for place_id in selected_day.attraction_ids]
        lunch = lookup.get(selected_day.lunch_place_id) if selected_day.lunch_place_id else None
        dinner = lookup.get(selected_day.dinner_place_id) if selected_day.dinner_place_id else None
        items = _schedule_day(
            selected_day.date,
            attractions,
            lunch,
            dinner,
            mode,
        )
        days.append(
            DailyItineraryDraft(
                date=selected_day.date,
                city=selected_day.city,
                items=items,
                notes=None if items else f"没有可用的 {selected_day.city} 调研数据，未安排活动。",
            )
        )
    return PlanDraft(
        daily_itineraries=days,
        warnings=[],
        summary=(
            f"{request.duration_days} 天行程：{'、'.join(request.destinations)}"
            f"（{request.travelers} 人，预算口径 {request.budget_basis.value}）。"
        ),
    )


def _cost_category(place: Place) -> CostCategory:
    if place.category == "restaurant":
        return CostCategory.FOOD
    if place.category == "attraction":
        return CostCategory.ATTRACTIONS
    if place.category == "accommodation":
        return CostCategory.ACCOMMODATION
    return CostCategory.OTHER


def _research_quality_summary(request: TravelRequest, research: ResearchBundle) -> str:
    """Describe evidence completeness without turning missing fields into facts."""
    unique_places = {place.place_id: place for place in research.places}
    places = list(unique_places.values())
    covered_destinations = sum(
        any(city_matches(destination, place.city) for place in places)
        for destination in request.destinations
    )
    total_places = len(places)
    missing_prices = sum(place.estimated_cost is None for place in places)
    missing_hours = sum(place.opening_hours is None for place in places)
    missing_coordinates = sum(
        place.latitude is None or place.longitude is None for place in places
    )
    available_routes = sum(route.available for route in research.routes)
    return (
        f"调研质量摘要：地点候选 {total_places} 个，目的地覆盖 "
        f"{covered_destinations}/{len(request.destinations)}；"
        f"价格缺失 {missing_prices}/{total_places}，开放时间缺失 "
        f"{missing_hours}/{total_places}，坐标缺失 {missing_coordinates}/{total_places}；"
        f"路线可用 {available_routes}/{len(research.routes)} 条（仅统计已查询路线）。"
    )


def assemble_plan(
    draft: PlanDraft,
    request: TravelRequest,
    research: ResearchBundle,
    *,
    plan_version: int = 1,
    plan_id: str | None = None,
    enable_transport_estimates: bool = True,
) -> TravelPlan:
    """Turn a validated draft into a TravelPlan with code-computed costs and provenance."""
    lookup = research.place_lookup()
    warnings: list[str] = [
        *research.warnings,
        *draft.warnings,
        _research_quality_summary(request, research),
    ]
    used_places: list[Place] = []
    used_ids: set[str] = set()
    transport_estimated = False
    transport_not_priced = False
    transport_not_estimated = False
    unknown_price_places: list[str] = []
    default_mode = _default_transport_mode(request)

    daily_itineraries: list[DailyItinerary] = []
    for day in sorted(draft.daily_itineraries, key=lambda value: value.date):
        items: list[ItineraryItem] = []
        for draft_item in sorted(day.items, key=lambda value: _to_minutes(value.start_time)):
            place = lookup.get(draft_item.place_id)
            if place is None:
                raise PlanAssemblyError(
                    f"Planner referenced unknown place_id '{draft_item.place_id}'; "
                    "only researched places may be scheduled."
                )
            item_warnings: list[str] = []
            if place.estimated_cost is None:
                group_cost = Decimal("0")
                item_warnings.append(f"价格数据缺失：{place.name} 的费用按 0 估算，需人工确认。")
                unknown_price_places.append(place.name)
            else:
                group_cost = place.estimated_cost * request.travelers
            currency = place.currency or request.currency

            travel_minutes = draft_item.travel_duration_from_previous_minutes
            transport_cost = Decimal("0")
            transport_currency: str | None = None
            if travel_minutes is not None and travel_minutes > 0 and not enable_transport_estimates:
                transport_not_estimated = True
            elif travel_minutes is not None and travel_minutes > 0:
                mode = draft_item.transport_mode or default_mode
                fare = transport_fare(mode)
                if request.currency == MOCK_FARE_CURRENCY:
                    transport_cost = fare * request.travelers
                    transport_currency = MOCK_FARE_CURRENCY
                    if fare > 0:
                        transport_estimated = True
                else:
                    transport_not_priced = True
            elif draft_item.transport_mode and draft_item.travel_duration_from_previous_minutes == 0:
                transport_currency = request.currency if request.currency == MOCK_FARE_CURRENCY else None

            if place.place_id not in used_ids:
                used_ids.add(place.place_id)
                used_places.append(place)
            items.append(
                ItineraryItem(
                    date=draft_item.date,
                    place=place,
                    start_time=draft_item.start_time,
                    end_time=draft_item.end_time,
                    activity_description=draft_item.activity_description,
                    estimated_cost=group_cost,
                    currency=currency,
                    cost_category=_cost_category(place),
                    transport_from_previous=draft_item.transport_from_previous,
                    travel_duration_from_previous_minutes=travel_minutes,
                    transport_mode=draft_item.transport_mode,
                    transport_cost=transport_cost,
                    transport_currency=transport_currency,
                    source_refs=[place.place_id],
                    warnings=item_warnings,
                )
            )
        daily = DailyItinerary(
            date=day.date,
            city=day.city,
            items=items,
            notes=day.notes,
            warnings=[] if items else ["当日没有安排任何活动。"],
        )
        daily_itineraries.append(daily)

    # A multi-city itinerary must disclose whether an actual intercity route was researched.
    ordered_cities: list[str] = []
    for day in sorted(daily_itineraries, key=lambda value: value.date):
        if not ordered_cities or not city_matches(ordered_cities[-1], day.city):
            ordered_cities.append(day.city)
    for origin_city, destination_city in zip(ordered_cities, ordered_cities[1:]):
        route = next(
            (
                item
                for item in research.routes
                if item.available
                and (
                    (
                        city_matches(origin_city, item.origin_name)
                        and city_matches(destination_city, item.destination_name)
                    )
                    or (
                        city_matches(destination_city, item.origin_name)
                        and city_matches(origin_city, item.destination_name)
                    )
                )
            ),
            None,
        )
        if route is None:
            warnings.append(
                f"未找到 {origin_city} → {destination_city} 的可用城际路线数据；"
                "城际交通时间与费用未核实，也未计入预算。"
            )
        else:
            if route.duration_minutes is None:
                warnings.append(f"{origin_city} → {destination_city} 的城际路线缺少行程时间数据。")
            if route.estimated_cost is None or route.currency != request.currency:
                warnings.append(
                    f"{origin_city} → {destination_city} 的城际交通费用缺失或币种不匹配，未计入预算。"
                )
            warnings.append(
                f"已检索 {origin_city} → {destination_city} 城际路线（{route.source_name}），"
                "但当前行程未生成城际交通时段，需在出行前确认班次与耗时。"
            )

    has_mock_data = any(
        source.data_origin is DataOrigin.MOCK for source in research.provenance(used_places)
    )
    has_provider_data = any(
        source.data_origin is DataOrigin.PROVIDER for source in research.provenance(used_places)
    )
    if has_mock_data:
        warnings.append("部分或全部调研与价格数据来自 TripMate Mock 数据，仅用于演示，不代表实时或已核验信息。")
    if has_provider_data:
        warnings.append("部分数据来自开放数据源（OpenStreetMap / Open-Meteo / Wikipedia 等），开放时间、票价与地点信息可能变化，请以官方渠道为准。")
    warnings.append("费用估算仅覆盖行程中的活动、餐饮与本地交通；住宿与城际交通未计入，除非用户另行提供。")
    if transport_estimated:
        warnings.append("本地交通费用为 TripMate 模型估算（按每段每人固定票价，非服务商实时数据）。")
    if transport_not_priced:
        warnings.append("行程币种不是 CNY，未估算本地交通费用（Mock 票价表仅提供 CNY，未做汇率换算）。")
    if transport_not_estimated:
        warnings.append("本地交通费用未估算：当前数据源模式未提供可验证的交通票价，仅保留行程时间与交通方式。")
    for name in _unique(unknown_price_places):
        warnings.append(f"{name} 缺少价格数据，费用按 0 估算。")

    now = utcnow()
    plan = TravelPlan(
        plan_id=plan_id or uuid4().hex,
        request=request,
        daily_itineraries=daily_itineraries,
        review_status=PlanReviewStatus.PENDING,
        warnings=_unique(warnings),
        provenance=research.provenance(used_places),
        summary=draft.summary,
        plan_version=max(1, plan_version),
        created_at=now,
        updated_at=now,
    )
    return recompute_plan_costs(plan)


def finalize_plan(plan: TravelPlan, review, *, unresolved_after_attempts: int | None = None) -> TravelPlan:
    """Attach final review issues/status. Errors stay visible; never forced to pass."""
    updated = plan.model_copy(deep=True)
    updated.issues = list(review.issues)
    if review.errors:
        updated.review_status = PlanReviewStatus.UNRESOLVED_ISSUES
        if unresolved_after_attempts is not None and unresolved_after_attempts > 0:
            note = f"经过 {unresolved_after_attempts} 次重规划后仍有 {len(review.errors)} 个未解决问题。"
            if note not in updated.warnings:
                updated.warnings.append(note)
    elif review.warnings:
        updated.review_status = PlanReviewStatus.PASSED_WITH_WARNINGS
    else:
        updated.review_status = PlanReviewStatus.PASSED
    updated.updated_at = utcnow()
    return updated


def summarize_plan(plan: TravelPlan) -> str:
    """Deterministic final summary text (no LLM needed, safe for API/CLI/UI)."""
    days = len(plan.daily_itineraries)
    items = sum(len(day.items) for day in plan.daily_itineraries)
    status_text = {
        PlanReviewStatus.PASSED: "已通过审核",
        PlanReviewStatus.PASSED_WITH_WARNINGS: "已通过审核（有提示）",
        PlanReviewStatus.UNRESOLVED_ISSUES: "仍有未解决问题",
        PlanReviewStatus.PENDING: "待审核",
    }.get(plan.review_status, plan.review_status.value)
    error_count = sum(1 for issue in plan.issues if issue.severity is IssueSeverity.ERROR)
    warning_count = sum(1 for issue in plan.issues if issue.severity is IssueSeverity.WARNING)
    return (
        f"{plan.request.duration_days} 天行程（{days} 个日程、{items} 项活动），"
        f"目的地：{'、'.join(plan.request.destinations)}。"
        f"预计总费用 {plan.total_estimated_cost} {plan.currency}，"
        f"预算上限 {plan.budget_cap} {plan.currency}，"
        f"剩余 {plan.remaining_budget} {plan.currency}（预算口径 {plan.budget_basis.value}）。"
        f"审核状态：{status_text}；错误 {error_count} 个、警告 {warning_count} 个。"
    )


__all__ = [
    "assemble_plan",
    "compose_plan_draft",
    "finalize_plan",
    "pick_transport_mode",
    "summarize_plan",
]
