from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.models.travel import BudgetBasis, TravelPace, TravelRequest
from app.services.requirements import apply_user_edit


def base_request() -> TravelRequest:
    return TravelRequest(
        origin="Shanghai",
        destinations=["Osaka", "Kyoto"],
        start_date=date(2026, 5, 1),
        end_date=date(2026, 5, 5),
        travelers=2,
        total_budget=Decimal("8000"),
        currency="CNY",
        budget_basis=BudgetBasis.PER_PERSON,
        interests=["动漫", "美食"],
        travel_pace=TravelPace.RELAXED,
        transport_preferences=["地铁"],
        accommodation_preferences=["酒店"],
        requirements=["尽量不折返"],
    )


def test_partial_update_preserves_untouched_constraints():
    base = base_request()
    edited = apply_user_edit(
        base,
        updates={"total_budget": Decimal("9000"), "travel_pace": TravelPace.MODERATE},
    )
    assert edited.total_budget == Decimal("9000")
    assert edited.travel_pace is TravelPace.MODERATE
    # every other hard constraint is preserved
    assert edited.origin == base.origin
    assert edited.destinations == base.destinations
    assert edited.start_date == base.start_date and edited.end_date == base.end_date
    assert edited.travelers == base.travelers
    assert edited.currency == base.currency
    assert edited.budget_basis == base.budget_basis
    assert edited.interests == base.interests
    assert edited.transport_preferences == base.transport_preferences
    assert edited.accommodation_preferences == base.accommodation_preferences
    assert edited.requirements == base.requirements


def test_invalid_update_is_rejected():
    base = base_request()
    with pytest.raises(ValidationError):
        apply_user_edit(base, updates={"end_date": date(2026, 4, 1)})
    with pytest.raises(ValidationError):
        apply_user_edit(base, updates={"travelers": 0})
    with pytest.raises(ValueError):
        apply_user_edit(base, updates={"unknown_field": 1})


def test_feedback_is_appended_without_losing_existing_requirements():
    base = base_request()
    edited = apply_user_edit(base, feedback="希望增加温泉")
    assert edited.requirements == ["尽量不折返", "希望增加温泉"]
    again = apply_user_edit(edited, feedback="希望增加温泉")
    assert again.requirements == edited.requirements
    assert edited.destinations == base.destinations


def test_no_op_and_ambiguous_edits():
    base = base_request()
    with pytest.raises(ValueError):
        apply_user_edit(base)
    replacement = base.model_copy(update={"travel_pace": TravelPace.INTENSIVE})
    with pytest.raises(ValueError):
        apply_user_edit(base, updates={"travelers": 3}, replacement=replacement)
    edited = apply_user_edit(base, replacement=replacement)
    assert edited.travel_pace is TravelPace.INTENSIVE
