from __future__ import annotations

import json

import httpx
import pytest

from app.core.exceptions import ProviderError, ProviderTimeoutError, ProviderUnavailableError
from app.mcp.amap import AmapClient
from app.mcp.amap_server import create_server

WEATHER_PAYLOAD = {
    "status": "1",
    "info": "OK",
    "infocode": "10000",
    "forecasts": [
        {
            "city": "北京市",
            "province": "北京市",
            "adcode": "110000",
            "reporttime": "2026-04-30 10:00:00",
            "casts": [
                {
                    "date": "2026-05-01",
                    "dayweather": "晴",
                    "nightweather": "多云",
                    "daytemp": "22",
                    "nighttemp": "12",
                    "daywind": "南",
                    "daypower": "1-3",
                }
            ],
        }
    ],
}

GEOCODE_PAYLOAD = {
    "status": "1",
    "info": "OK",
    "infocode": "10000",
    "geocodes": [
        {
            "formatted_address": "北京市东城区天安门",
            "province": "北京市",
            "city": "北京市",
            "district": "东城区",
            "adcode": "110101",
            "location": "116.397,39.908",
            "level": "兴趣点",
        }
    ],
}

REGEOCODE_PAYLOAD = {
    "status": "1",
    "info": "OK",
    "infocode": "10000",
    "regeocode": {
        "formatted_address": "北京市东城区天安门",
        "addressComponent": {
            "province": "北京市",
            "city": "北京市",
            "district": "东城区",
            "adcode": "110101",
            "citycode": "010",
        },
    },
}

INPUT_TIPS_PAYLOAD = {
    "status": "1",
    "info": "OK",
    "infocode": "10000",
    "tips": [
        {
            "id": "B000A83M61",
            "name": "故宫博物院",
            "address": "景山前街4号",
            "district": "东城区",
            "adcode": "110101",
            "location": "116.397,39.916",
            "typecode": "110101",
        },
        {"name": "", "address": "无名称条目"},
    ],
}


def _client(handler) -> AmapClient:
    return AmapClient("test-key", transport=httpx.MockTransport(handler), timeout_seconds=1.0)


async def test_amap_weather_is_normalized_and_key_is_sent():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=WEATHER_PAYLOAD)

    data = await _client(handler).weather("北京")
    assert seen[0].url.path == "/v3/weather/weatherInfo"
    assert seen[0].url.params["key"] == "test-key"
    assert seen[0].url.params["city"] == "北京"
    assert data["city"] == "北京市"
    assert data["casts"][0]["date"] == "2026-05-01"
    assert data["casts"][0]["day_weather"] == "晴"
    assert data["casts"][0]["day_temp_c"] == 22.0


async def test_amap_geocode_regeocode_and_input_tips():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/geocode/geo"):
            return httpx.Response(200, json=GEOCODE_PAYLOAD)
        if request.url.path.endswith("/geocode/regeo"):
            return httpx.Response(200, json=REGEOCODE_PAYLOAD)
        if request.url.path.endswith("/assistant/inputtips"):
            return httpx.Response(200, json=INPUT_TIPS_PAYLOAD)
        raise AssertionError(f"unexpected path {request.url.path}")

    client = _client(handler)
    geocodes = await client.geocode("天安门", "北京")
    assert geocodes[0]["location"] == {"longitude": 116.397, "latitude": 39.908}
    assert geocodes[0]["adcode"] == "110101"
    regeocode = await client.regeocode(116.397, 39.908)
    assert regeocode["formatted_address"] == "北京市东城区天安门"
    assert regeocode["district"] == "东城区"
    tips = await client.input_tips("故宫", "北京")
    assert len(tips) == 1
    assert tips[0]["name"] == "故宫博物院"
    assert tips[0]["location"]["longitude"] == 116.397


async def test_amap_error_mapping_is_safe_and_typed():
    def api_error(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"status": "0", "info": "INVALID_USER_KEY", "infocode": "10001"},
        )

    with pytest.raises(ProviderError) as exc_info:
        await _client(api_error).geocode("天安门")
    assert "INVALID_USER_KEY" in exc_info.value.message
    assert "test-key" not in exc_info.value.message

    def rate_limited(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={})

    with pytest.raises(ProviderUnavailableError):
        await _client(rate_limited).weather("北京")

    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout", request=request)

    with pytest.raises(ProviderTimeoutError):
        await _client(timeout).input_tips("故宫")


class FakeGateway:
    async def weather(self, city: str) -> dict:
        return {
            "city": city,
            "province": None,
            "adcode": None,
            "report_time": "2026-04-30 10:00:00",
            "casts": [
                {
                    "date": "2026-05-01",
                    "day_weather": "晴",
                    "night_weather": "多云",
                    "day_temp_c": 22.0,
                    "night_temp_c": 12.0,
                    "day_wind": None,
                    "day_power": None,
                }
            ],
        }

    async def geocode(self, address: str, city: str | None = None) -> list[dict]:
        return [{"formatted_address": address, "city": city, "location": {"longitude": 1.0, "latitude": 2.0}}]

    async def regeocode(self, longitude: float, latitude: float) -> dict:
        return {"formatted_address": "测试地址", "city": "北京", "district": "东城区"}

    async def input_tips(
        self, keywords: str, city: str | None = None, datatype: str = "poi"
    ) -> list[dict]:
        return [
            {
                "id": "tip-1",
                "name": f"{city} {keywords}",
                "address": "测试路",
                "district": "东城区",
                "adcode": None,
                "location": {"longitude": 1.0, "latitude": 2.0},
                "typecode": "110000",
            }
        ]


async def test_bundled_mcp_server_exposes_required_tools():
    server = create_server(FakeGateway())
    tools = await server.list_tools()
    by_name = {tool.name: tool for tool in tools}
    assert set(by_name) == {"maps_weather", "maps_geo", "maps_regeocode", "maps_input_tips"}
    assert "city" in by_name["maps_weather"].input_schema["properties"]
    assert "address" in by_name["maps_geo"].input_schema["properties"]
    assert "longitude" in by_name["maps_regeocode"].input_schema["properties"]
    assert "keywords" in by_name["maps_input_tips"].input_schema["properties"]

    weather_result = await server.call_tool("maps_weather", {"city": "北京"})
    assert weather_result.is_error is False
    payload = json.loads(weather_result.content[0].text)
    assert payload["provider"] == "amap"
    assert payload["source"]
    assert payload["casts"][0]["day_weather"] == "晴"

    tips_result = await server.call_tool(
        "maps_input_tips", {"keywords": "故宫", "city": "北京"}
    )
    tips_payload = json.loads(tips_result.content[0].text)
    assert tips_payload["tips"][0]["name"] == "北京 故宫"


async def test_amap_client_requires_key():
    with pytest.raises(ValueError):
        AmapClient("  ")
