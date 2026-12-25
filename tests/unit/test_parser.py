from __future__ import annotations

from decimal import Decimal

from app.llm.heuristic import parse_request_heuristic
from app.models.travel import BudgetBasis, TravelPace
from app.services.requirements import check_draft


def test_parse_complete_chinese_request():
    text = (
        "计划 2026-05-01 到 2026-05-05 去大阪和京都旅行，2人，人均预算8000元，"
        "喜欢动漫、美食、自然和历史，行程轻松一点，要求：不要安排太满"
    )
    draft = parse_request_heuristic(text)
    assert draft.destinations == ["Osaka", "Kyoto"]
    assert draft.start_date.isoformat() == "2026-05-01"
    assert draft.end_date.isoformat() == "2026-05-05"
    assert draft.travelers == 2
    assert draft.total_budget == Decimal("8000")
    assert draft.currency == "CNY"
    assert draft.budget_basis is BudgetBasis.PER_PERSON
    assert draft.travel_pace is TravelPace.RELAXED
    assert set(draft.interests or []) == {"动漫", "美食", "自然", "历史"}
    assert draft.requirements == ["不要安排太满"]
    check = check_draft(draft)
    assert check.request is not None
    assert check.request.duration_days == 5


def test_missing_dates_and_basis_are_not_guessed():
    text = "计划去大阪旅行5天，2人，预算8000元，喜欢美食"
    draft = parse_request_heuristic(text)
    assert draft.start_date is None
    assert draft.end_date is None
    assert draft.budget_basis is None
    check = check_draft(draft)
    assert check.request is None
    assert check.missing_fields == ["start_date", "end_date", "budget_basis"]
    assert "开始日期" in check.question
    assert "预算口径" in check.question


def test_days_from_start_date_and_total_basis():
    text = "2026-05-01出发去大阪玩5天，2人，总预算9000元，喜欢历史"
    draft = parse_request_heuristic(text)
    assert draft.start_date.isoformat() == "2026-05-01"
    assert draft.end_date.isoformat() == "2026-05-05"
    assert draft.budget_basis is BudgetBasis.TOTAL
    assert draft.total_budget == Decimal("9000")
    check = check_draft(draft)
    assert check.request is not None
    assert check.request.duration_days == 5


def test_kansai_alias_expands_to_two_cities():
    draft = parse_request_heuristic("去日本关西旅行5天")
    assert draft.destinations == ["Osaka", "Kyoto"]


def test_english_request_parsing():
    text = (
        "Plan a 4-day trip to Kyoto from 2026-06-01 to 2026-06-04 for 2 people "
        "with a total budget of 5000 CNY, interested in history and food, relaxed pace"
    )
    draft = parse_request_heuristic(text)
    assert draft.destinations == ["Kyoto"]
    assert draft.start_date.isoformat() == "2026-06-01"
    assert draft.end_date.isoformat() == "2026-06-04"
    assert draft.travelers == 2
    assert draft.total_budget == Decimal("5000")
    assert draft.currency == "CNY"
    assert draft.budget_basis is BudgetBasis.TOTAL
    assert draft.travel_pace is TravelPace.RELAXED
    assert set(draft.interests or []) == {"历史", "美食"}


def test_budget_basis_per_person_slash_form():
    draft = parse_request_heuristic("2人去京都，2026-06-01到2026-06-03，预算5000元/人，喜欢美食")
    assert draft.budget_basis is BudgetBasis.PER_PERSON
    assert draft.total_budget == Decimal("5000")


def test_requirement_does_not_swallow_interest():
    draft = parse_request_heuristic("喜欢动漫、美食，行程紧凑一点，要求：尽量少换乘")
    assert set(draft.interests or []) == {"动漫", "美食"}
    assert draft.travel_pace is TravelPace.INTENSIVE
    assert draft.requirements == ["尽量少换乘"]
