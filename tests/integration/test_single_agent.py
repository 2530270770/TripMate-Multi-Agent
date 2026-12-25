from __future__ import annotations

from decimal import Decimal

from app.bootstrap import build_agent_suite, build_core
from app.models.travel import DataOrigin
from app.services.faults import FaultInjectingProvider
from app.services.validation import validate_plan
from tests.helpers import demo_request


async def test_single_agent_structured_request_end_to_end(suite):
    request = demo_request()
    result = await suite.travel_agent.plan_request(request=request)
    assert result.ok, result.error
    assert result.plan is not None
    plan = result.plan
    assert plan.request == request
    assert len(plan.daily_itineraries) == 5
    assert [day.date.isoformat() for day in plan.daily_itineraries] == [
        "2026-05-01",
        "2026-05-02",
        "2026-05-03",
        "2026-05-04",
        "2026-05-05",
    ]
    assert sum(len(day.items) for day in plan.daily_itineraries) >= 10
    assert plan.total_estimated_cost <= plan.budget_cap
    assert plan.remaining_budget == plan.budget_cap - plan.total_estimated_cost
    assert plan.currency == "CNY"
    # output validates against Pydantic models and deterministic rules
    assert validate_plan(plan).passed
    # every place comes from research with provenance metadata
    for _, item in plan.all_items():
        assert item.place.data_origin is DataOrigin.MOCK
        assert item.source_refs == [item.place.place_id]
        assert item.place.source_name
        assert item.place.retrieved_at is not None
    assert plan.provenance
    assert any(ref.kind == "place" for ref in plan.provenance)
    assert any("Mock" in warning for warning in plan.warnings)
    # tool calls really executed through the harness
    tool_names = {tool.tool_name for tool in result.tool_records}
    assert {"search_attractions", "search_restaurants", "get_weather", "search_destination_info"} <= tool_names
    assert all(tool.ok for tool in result.tool_records)
    assert all(tool.attempts >= 1 for tool in result.tool_records)
    agent_names = [record.agent_name for record in result.agent_records]
    assert agent_names == ["research", "research", "research", "planner"]
    assert all(record.ok for record in result.agent_records)


async def test_single_agent_natural_language_request(suite):
    text = (
        "计划 2026-05-01 到 2026-05-03 去大阪和京都旅行，2人，人均预算8000元，"
        "喜欢动漫、美食、自然和历史，行程轻松一点，要求：不要安排太满"
    )
    result = await suite.travel_agent.plan_request(text=text)
    assert result.ok, result.error
    assert result.plan is not None
    assert result.plan.request.duration_days == 3
    assert result.plan.request.travelers == 2
    assert result.plan.request.budget_basis.value == "per_person"
    assert result.plan.request.destinations == ["Osaka", "Kyoto"]
    assert validate_plan(result.plan).passed
    assert result.tool_records, "tool calls must execute"


async def test_single_agent_asks_for_missing_information(suite):
    text = "计划去大阪旅行5天，2人，人均预算8000元，喜欢美食"
    result = await suite.travel_agent.plan_request(text=text)
    assert result.ok
    assert result.needs_clarification
    assert result.plan is None
    assert result.clarification is not None
    assert set(result.clarification.missing_fields) == {"start_date", "end_date"}
    assert result.clarification.question
    assert result.tool_records == []  # no research before requirements are complete


async def test_partial_provider_failure_degrades_with_warnings(settings):
    from app.core.exceptions import ProviderTimeoutError

    base = build_core(settings, log=False)
    faulty = FaultInjectingProvider(
        base.provider,
        failures={
            "search_restaurants": [
                ProviderTimeoutError("mock provider timeout"),
                ProviderTimeoutError("mock provider timeout"),
            ]
        },
    )
    core = build_core(settings, provider=faulty, log=False)
    suite = build_agent_suite(core)
    result = await suite.travel_agent.plan_request(request=demo_request())
    assert result.ok, result.error
    assert result.plan is not None
    # search_restaurants exhausted retries -> no restaurant data, but the plan still exists
    failed_tools = [
        tool for tool in result.tool_records if tool.tool_name == "search_restaurants" and not tool.ok
    ]
    assert len(failed_tools) == 1
    assert failed_tools[0].attempts == 2
    assert any("调用失败" in warning for warning in result.plan.warnings)
    assert result.plan.total_estimated_cost >= Decimal("0")
    # attractions are still present
    assert any(item.place.category == "attraction" for _, item in result.plan.all_items())
    assert not any(
        item.place.category == "restaurant" and item.place.city == "Osaka"
        for _, item in result.plan.all_items()
    )
    assert any(item.place.category == "restaurant" for _, item in result.plan.all_items())
    assert validate_plan(result.plan).passed
