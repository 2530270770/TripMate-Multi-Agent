"""Deterministic estimate helpers.

These prices are *model estimates*, not provider facts. They are labelled as
`model_estimate` wherever they are used and are only computed when the plan
currency matches the estimate currency (CNY). No silent currency conversion.
"""

from __future__ import annotations

from decimal import Decimal

# Whole-group local transport fare per person per leg, in CNY (mock estimate table).
LOCAL_TRANSPORT_FARE_CNY: dict[str, Decimal] = {
    "walking": Decimal("0"),
    "transit": Decimal("5"),
    "driving": Decimal("40"),
    "other": Decimal("0"),
}
MOCK_FARE_CURRENCY = "CNY"
DEFAULT_TRANSPORT_MODE = "transit"

# Pace limits are expressed as *major* (non-meal) activities per day.
PACE_MAX_MAJOR_ACTIVITIES: dict[str, int] = {
    "relaxed": 4,
    "moderate": 5,
    "intensive": 7,
}
PACE_MAX_TOTAL_ITEMS: dict[str, int] = {
    "relaxed": 6,
    "moderate": 7,
    "intensive": 9,
}
PACE_ATTRACTIONS_PER_DAY: dict[str, int] = {
    "relaxed": 2,
    "moderate": 3,
    "intensive": 4,
}

# Deterministic scheduling defaults for the mock planner.
ATTRACTION_TRAVEL_MINUTES = 15
MEAL_TRAVEL_MINUTES = 10
DEFAULT_VISIT_DURATION_MINUTES = 90
DEFAULT_MEAL_DURATION_MINUTES = 60
DAY_START_MINUTES = 9 * 60
DAY_END_MINUTES = 18 * 60
LUNCH_TARGET_MINUTES = 12 * 60
DINNER_TARGET_MINUTES = 18 * 60
MAX_FAIR_COST = Decimal("1")


def transport_fare(mode: str | None) -> Decimal:
    return LOCAL_TRANSPORT_FARE_CNY.get(mode or DEFAULT_TRANSPORT_MODE, Decimal("0"))
