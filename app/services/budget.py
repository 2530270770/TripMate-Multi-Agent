"""Deterministic budget arithmetic: recompute totals from itinerary items."""

from __future__ import annotations

from decimal import Decimal

from app.models.itinerary import CostBreakdown, CostCategory, TravelPlan
from app.models.travel import BudgetBasis


def compute_cost_breakdown(plan: TravelPlan) -> CostBreakdown:
    """Recompute the breakdown from items. Code, not the LLM, owns totals."""
    values: dict[str, Decimal] = {
        "attractions": Decimal("0"),
        "food": Decimal("0"),
        "transport": Decimal("0"),
        "accommodation": Decimal("0"),
        "other": Decimal("0"),
    }
    for day in plan.daily_itineraries:
        for item in day.items:
            category = item.cost_category
            key = category.value if isinstance(category, CostCategory) else str(category)
            if key not in values:
                key = "other"
            values[key] += item.estimated_cost
            values["transport"] += item.transport_cost
    return CostBreakdown(
        attractions=values["attractions"],
        food=values["food"],
        transport=values["transport"],
        accommodation=values["accommodation"],
        other=values["other"],
        total=sum(values.values(), Decimal("0")),
    )


def recompute_plan_costs(plan: TravelPlan) -> TravelPlan:
    """Return a copy of the plan with daily totals, breakdown and remaining budget refreshed."""
    updated = plan.model_copy(deep=True)
    for day in updated.daily_itineraries:
        day.daily_cost_estimate = sum((item.total_cost for item in day.items), Decimal("0"))
    breakdown = compute_cost_breakdown(updated)
    updated.cost_breakdown = breakdown
    updated.total_estimated_cost = breakdown.total
    request = updated.request
    updated.budget_cap = request.budget_cap
    updated.remaining_budget = updated.budget_cap - updated.total_estimated_cost
    updated.currency = request.currency
    updated.budget_basis = request.budget_basis
    return updated


def budget_cap_for(request_total_budget: Decimal, basis: BudgetBasis, travelers: int) -> Decimal:
    if basis is BudgetBasis.PER_PERSON:
        return request_total_budget * travelers
    return request_total_budget
