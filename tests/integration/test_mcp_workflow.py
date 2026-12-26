from __future__ import annotations

from app.bootstrap import build_workflow_dependencies
from app.mcp.tools import build_mcp_tool_specs
from app.models.itinerary import TravelPlan
from app.orchestration.graph import build_travel_graph
from app.services.validation import validate_plan
from app.tools.research_tools import RESEARCH_AGENTS
from tests.integration.test_workflow import structured_state
from tests.unit.test_mcp_integration import make_fake_client


async def test_workflow_calls_mcp_tools_through_harness_and_merges_results(
    core, suite, sample_request
):
    client = make_fake_client()
    await client.connect()
    try:
        tools = await client.list_tools()
        for spec in build_mcp_tool_specs(client, tools, allowed_agents=RESEARCH_AGENTS):
            core.registry.register(spec)
        deps = build_workflow_dependencies(core, suite)
        graph = build_travel_graph(deps)
        state = await graph.ainvoke(
            structured_state(sample_request), {"recursion_limit": 80}
        )
    finally:
        await client.aclose()

    assert state["status"] == "completed", state.get("error")
    tool_names = [record["tool_name"] for record in state["tool_records"]]
    assert "maps_weather" in tool_names
    assert tool_names.count("maps_input_tips") == 2
    mcp_records = [record for record in state["tool_records"] if record["tool_name"].startswith("maps_")]
    assert mcp_records
    assert all(record["status"] == "success" for record in mcp_records), mcp_records
    assert all(record["agent_name"] == "research" for record in mcp_records)

    # Amap weather lands in the merged research bundle as WeatherInfo with provenance.
    mcp_weather = [
        item
        for item in state["research"]["weather"]
        if item["source_name"] == "高德地图 (test MCP)"
    ]
    assert mcp_weather
    assert any(item["date"] == "2026-05-05" for item in mcp_weather)
    assert all(item["data_origin"] == "provider" for item in mcp_weather)

    # Input tips become Place candidates with unknown facts kept unknown.
    amap_places = [
        place
        for place in [*state["research"]["attractions"], *state["research"]["restaurants"]]
        if place["place_id"].startswith("amap:")
    ]
    assert amap_places
    assert all(place["estimated_cost"] is None for place in amap_places)
    assert all(place["opening_hours"] is None for place in amap_places)
    assert all(place["rating"] is None for place in amap_places)
    assert all(place["estimated_visit_duration_minutes"] is None for place in amap_places)

    # The workflow still validates the resulting plan deterministically.
    plan = TravelPlan.model_validate(state["plan"])
    assert validate_plan(plan).passed


async def test_mcp_tools_are_not_visible_to_non_research_agents(core, suite):
    client = make_fake_client()
    await client.connect()
    try:
        tools = await client.list_tools()
        for spec in build_mcp_tool_specs(client, tools, allowed_agents=RESEARCH_AGENTS):
            core.registry.register(spec)
        assert "maps_weather" not in core.registry.names(agent_name="planner")
        assert "maps_weather" not in core.registry.names(agent_name="reviewer")
        assert "maps_weather" not in core.registry.names(agent_name="supervisor")
        assert "maps_weather" in core.registry.names(agent_name="research")
        # Task-level allowlists further restrict which research branch may call a tool.
        assert "maps_weather" not in core.registry.names(
            agent_name="research", allowed_tools=("search_attractions", "maps_input_tips")
        )
    finally:
        await client.aclose()
