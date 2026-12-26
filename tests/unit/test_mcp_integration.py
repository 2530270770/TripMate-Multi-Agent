from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.core.exceptions import ConfigurationError, ProviderError
from app.harness.tool_executor import ToolExecutor
from app.harness.tool_registry import ToolRegistry
from app.mcp.client import MCPSessionClient, MCPToolInfo
from app.mcp.runtime import AmapMCPRuntime
from app.mcp.tools import (
    args_model_from_schema,
    build_mcp_tool_specs,
    normalize_mcp_result,
)
from app.models.execution import ToolStatus
from app.tools.research_tools import RESEARCH_AGENTS

REPO_ROOT = Path(__file__).resolve().parents[2]
FAKE_SERVER = REPO_ROOT / "tests" / "fakes" / "amap_mcp_server.py"


def make_fake_client() -> MCPSessionClient:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT)
    return MCPSessionClient(
        transport="stdio",
        command=sys.executable,
        args=[str(FAKE_SERVER)],
        env=env,
        timeout_seconds=15.0,
    )


def test_args_model_from_mcp_schema_is_strict_and_uses_schema_defaults():
    model = args_model_from_schema(
        "maps_input_tips",
        {
            "type": "object",
            "properties": {
                "keywords": {"type": "string", "description": "search keywords"},
                "city": {"type": "string"},
                "datatype": {"type": "string", "default": "poi"},
                "limit": {"type": "integer"},
            },
            "required": ["keywords"],
        },
    )
    parsed = model.model_validate({"keywords": "故宫", "city": "北京", "limit": 3})
    assert parsed.model_dump(exclude_none=True, by_alias=True) == {
        "keywords": "故宫",
        "city": "北京",
        "datatype": "poi",
        "limit": 3,
    }
    with pytest.raises(ValidationError):
        model.model_validate({"city": "北京"})
    with pytest.raises(ValidationError):
        model.model_validate({"keywords": "故宫", "unexpected": True})


def test_args_model_handles_aliases_enums_and_arrays():
    model = args_model_from_schema(
        "maps_demo",
        {
            "type": "object",
            "properties": {
                "type": {"type": "string", "enum": ["poi", "bus"]},
                "coords": {"type": "array", "items": {"type": "number"}},
                "odd-name": {"type": "string"},
            },
            "required": ["type"],
        },
    )
    parsed = model.model_validate({"type": "poi", "coords": [1, 2.5], "odd-name": "x"})
    assert parsed.model_dump(exclude_none=True, by_alias=True)["odd-name"] == "x"
    with pytest.raises(ValidationError):
        model.model_validate({"type": "unknown"})


def test_normalize_weather_and_input_tips_into_models():
    weather = normalize_mcp_result(
        "maps_weather",
        {
            "city": "北京",
            "source": "高德地图 (test MCP)",
            "retrieved_at": "2026-04-30T00:00:00+00:00",
            "casts": [
                {
                    "date": "2026-05-01",
                    "day_weather": "晴",
                    "night_weather": "多云",
                    "day_temp_c": 22,
                    "night_temp_c": 12,
                },
                {"date": "not-a-date", "day_weather": "晴"},
            ],
        },
        {"city": "北京"},
    )
    assert len(weather) == 1
    assert weather[0]["location"] == "北京"
    assert weather[0]["date"] == "2026-05-01"
    assert weather[0]["max_temperature_c"] == 22.0
    assert weather[0]["min_temperature_c"] == 12.0
    assert weather[0]["data_origin"] == "provider"
    assert "多云" in weather[0]["condition"]

    tips = normalize_mcp_result(
        "maps_input_tips",
        {
            "source": "高德地图 (test MCP)",
            "retrieved_at": "2026-04-30T00:00:00+00:00",
            "tips": [
                {
                    "id": "tip-1",
                    "name": "故宫",
                    "address": "景山前街4号",
                    "location": {"longitude": 116.397, "latitude": 39.916},
                }
            ],
        },
        {"city": "北京", "keywords": "故宫", "datatype": "poi"},
    )
    assert len(tips) == 1
    assert tips[0]["place_id"] == "amap:tip-1"
    assert tips[0]["city"] == "北京"
    assert tips[0]["estimated_cost"] is None
    assert tips[0]["opening_hours"] is None
    assert tips[0]["rating"] is None
    assert tips[0]["source_name"] == "高德地图 (test MCP)"
    assert tips[0]["data_origin"] == "provider"

    geo = {"results": [{"formatted_address": "x"}]}
    assert normalize_mcp_result("maps_geo", geo, {}) == geo


async def test_mcp_client_stdio_discovery_call_results_and_allowlist():
    client = make_fake_client()
    await client.connect()
    try:
        tools = await client.list_tools()
        names = {tool.name for tool in tools}
        assert {"maps_weather", "maps_geo", "maps_regeocode", "maps_input_tips"} <= names

        weather_raw = await client.call_tool("maps_weather", {"city": "Osaka"})
        assert weather_raw["city"] == "Osaka"
        assert weather_raw["casts"][0]["date"] == "2026-05-01"

        tips_raw = await client.call_tool(
            "maps_input_tips", {"keywords": "景点", "city": "Osaka"}
        )
        assert len(tips_raw["tips"]) == 2

        with pytest.raises(ProviderError):
            await client.call_tool("not_a_tool", {})

        registry = ToolRegistry()
        for spec in build_mcp_tool_specs(
            client, tools, allowed_agents=RESEARCH_AGENTS
        ):
            registry.register(spec)
        executor = ToolExecutor(
            registry, default_timeout_seconds=10.0, default_max_retries=0
        )

        denied = await executor.execute(
            agent_name="planner",
            tool_name="maps_weather",
            arguments={"city": "Osaka"},
            run_id="allowlist-test",
        )
        assert denied.status is ToolStatus.DENIED

        invalid = await executor.execute(
            agent_name="research",
            tool_name="maps_weather",
            arguments={},
            run_id="invalid-args-test",
        )
        assert invalid.status is ToolStatus.INVALID_ARGUMENTS

        allowed = await executor.execute(
            agent_name="research",
            tool_name="maps_weather",
            arguments={"city": "Osaka"},
            run_id="allowed-test",
        )
        assert allowed.status is ToolStatus.SUCCESS, allowed.error_message
        assert allowed.data[0]["source_name"] == "高德地图 (test MCP)"
        assert allowed.data[0]["date"] == "2026-05-01"
        assert allowed.data[0]["data_origin"] == "provider"

        geo = await executor.execute(
            agent_name="research",
            tool_name="maps_geo",
            arguments={"address": "大阪城", "city": "Osaka"},
            run_id="geo-test",
        )
        assert geo.status is ToolStatus.SUCCESS
        assert geo.data["results"][0]["city"] == "Osaka"
    finally:
        await client.aclose()


class FakeMCPClient:
    def __init__(self, *, fail_connect: bool = False) -> None:
        self.fail_connect = fail_connect
        self.closed = False
        self.calls: list[tuple[str, dict]] = []

    async def connect(self) -> None:
        if self.fail_connect:
            raise RuntimeError("server unavailable")

    async def list_tools(self) -> list[MCPToolInfo]:
        return [
            MCPToolInfo(
                name="maps_weather",
                description="weather",
                input_schema={
                    "type": "object",
                    "properties": {"city": {"type": "string"}},
                    "required": ["city"],
                },
            ),
            MCPToolInfo(
                name="maps_direction_driving",
                description="unsupported direction tool",
                input_schema={"type": "object", "properties": {}},
            ),
        ]

    async def call_tool(self, name: str, arguments: dict) -> dict:
        self.calls.append((name, arguments))
        return {
            "source": "高德地图 (fake MCP)",
            "retrieved_at": "2026-04-30T00:00:00+00:00",
            "city": arguments.get("city"),
            "casts": [
                {
                    "date": "2026-05-01",
                    "day_weather": "晴",
                    "night_weather": "晴",
                    "day_temp_c": 20,
                    "night_temp_c": 10,
                }
            ],
        }

    async def aclose(self) -> None:
        self.closed = True


async def test_runtime_registers_configured_tools_and_reports_missing(monkeypatch):
    fake = FakeMCPClient()
    monkeypatch.setattr(
        MCPSessionClient, "from_settings", lambda settings: fake
    )
    settings = Settings(
        app_env="test",
        amap_mcp_enabled=True,
        amap_mcp_tools="maps_weather,maps_input_tips",
        _env_file=None,
    )
    registry = ToolRegistry()
    runtime = AmapMCPRuntime(settings)
    status = await runtime.start(registry)
    assert status.enabled and status.connected
    assert status.available_tools == ["maps_weather"]
    assert status.missing_tools == ["maps_input_tips"]
    assert status.warning and "maps_input_tips" in status.warning
    assert "maps_weather" in registry
    assert "maps_direction_driving" not in registry
    await runtime.aclose()
    assert fake.closed is True


async def test_runtime_start_failure_is_reported_without_raising(monkeypatch):
    fake = FakeMCPClient(fail_connect=True)
    monkeypatch.setattr(MCPSessionClient, "from_settings", lambda settings: fake)
    settings = Settings(app_env="test", amap_mcp_enabled=True, _env_file=None)
    registry = ToolRegistry()
    runtime = AmapMCPRuntime(settings)
    status = await runtime.start(registry)
    assert status.enabled and not status.connected
    assert status.warning
    assert len(registry) == 0
    await runtime.aclose()


async def test_disabled_runtime_does_nothing():
    settings = Settings(app_env="test", amap_mcp_enabled=False, _env_file=None)
    registry = ToolRegistry()
    runtime = AmapMCPRuntime(settings)
    status = await runtime.start(registry)
    assert status.enabled is False and status.connected is False
    assert len(registry) == 0


def test_from_settings_builds_transports_without_overwriting_explicit_key():
    http_settings = Settings(
        app_env="test",
        amap_mcp_transport="streamable_http",
        amap_mcp_url="https://mcp.example/mcp?monkey=1",
        amap_api_key="secret",
        _env_file=None,
    )
    http_client = MCPSessionClient.from_settings(http_settings)
    assert http_client.transport == "streamable_http"
    assert http_client._url == "https://mcp.example/mcp?monkey=1&key=secret"

    with_key = Settings(
        app_env="test",
        amap_mcp_transport="streamable_http",
        amap_mcp_url="https://mcp.example/mcp?key=already-set",
        amap_api_key="secret",
        _env_file=None,
    )
    assert MCPSessionClient.from_settings(with_key)._url == "https://mcp.example/mcp?key=already-set"

    missing_key = Settings(
        app_env="test", amap_mcp_transport="stdio", amap_api_key=None, _env_file=None
    )
    with pytest.raises(ConfigurationError):
        MCPSessionClient.from_settings(missing_key)
