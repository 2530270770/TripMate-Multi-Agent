from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.models.travel import BudgetBasis, TravelPace, TravelRequest, TravelRequestDraft
from tests.helpers import sample_request_data


def test_request_valid_and_derived_properties():
    request = TravelRequest.model_validate(sample_request_data())
    assert request.duration_days == 2
    assert request.budget_cap == Decimal("2000")
    assert request.currency == "CNY"


def test_per_person_budget_cap_multiplies_travelers():
    data = {**sample_request_data(), "budget_basis": BudgetBasis.PER_PERSON, "total_budget": Decimal("8000"), "travelers": 3}
    request = TravelRequest.model_validate(data)
    assert request.budget_cap == Decimal("24000")


def test_end_before_start_is_rejected():
    data = {**sample_request_data(), "start_date": date(2026, 5, 5), "end_date": date(2026, 5, 1)}
    with pytest.raises(ValidationError):
        TravelRequest.model_validate(data)


@pytest.mark.parametrize(
    "updates",
    [
        {"travelers": 0},
        {"total_budget": Decimal("0")},
        {"destinations": []},
        {"destinations": ["  "]},
        {"currency": "人民币"},
        {"start_date": date(2026, 1, 1), "end_date": date(2026, 3, 1)},
    ],
)
def test_invalid_requests_are_rejected(updates):
    with pytest.raises(ValidationError):
        TravelRequest.model_validate({**sample_request_data(), **updates})


def test_currency_is_normalized_and_destinations_deduplicated():
    data = {**sample_request_data(), "currency": " usd ", "destinations": [" Osaka ", "Osaka", "Kyoto"]}
    request = TravelRequest.model_validate(data)
    assert request.currency == "USD"
    assert request.destinations == ["Osaka", "Kyoto"]


def test_unknown_fields_are_rejected_on_request_but_ignored_on_draft():
    with pytest.raises(ValidationError):
        TravelRequest.model_validate({**sample_request_data(), "unexpected": 1})
    draft = TravelRequestDraft.model_validate({"unexpected": 1, "travelers": 2})
    assert draft.travelers == 2


def test_defaults_pace_and_lists():
    data = {key: value for key, value in sample_request_data().items() if key not in {"interests", "travel_pace"}}
    request = TravelRequest.model_validate(data)
    assert request.travel_pace is TravelPace.MODERATE
    assert request.interests == []
    assert request.requirements == []
