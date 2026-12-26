"""Offline stdio MCP server mirroring the bundled Amap MCP tool surface.

Run by tests through the real MCP client. No network calls and no API key.
"""

from __future__ import annotations

import hashlib

from mcp.server import MCPServer

SOURCE = "高德地图 (test MCP)"
server = MCPServer("tripmate-amap-test")

_CASTS = [
    ("2026-05-01", "晴", "多云", 22.0, 12.0),
    ("2026-05-02", "多云", "阴", 21.0, 13.0),
    ("2026-05-03", "小雨", "小雨", 18.0, 11.0),
    ("2026-05-04", "阴", "晴", 20.0, 10.0),
    ("2026-05-05", "晴", "晴", 23.0, 12.0),
]


@server.tool(name="maps_weather", description="Test weather forecast")
async def maps_weather(city: str) -> dict:
    return {
        "source": SOURCE,
        "provider": "amap",
        "retrieved_at": "2026-04-30T00:00:00+00:00",
        "city": city,
        "province": None,
        "adcode": None,
        "report_time": "2026-04-30 10:00:00",
        "casts": [
            {
                "date": day,
                "day_weather": day_weather,
                "night_weather": night_weather,
                "day_temp_c": day_temp,
                "night_temp_c": night_temp,
                "day_wind": "东风",
                "day_power": "1-3",
            }
            for day, day_weather, night_weather, day_temp, night_temp in _CASTS
        ],
    }


@server.tool(name="maps_geo", description="Test geocoding")
async def maps_geo(address: str, city: str | None = None) -> dict:
    return {
        "source": SOURCE,
        "provider": "amap",
        "retrieved_at": "2026-04-30T00:00:00+00:00",
        "results": [
            {
                "formatted_address": f"{city or ''}{address}",
                "province": None,
                "city": city,
                "district": None,
                "adcode": None,
                "level": "测试",
                "location": {"longitude": 135.5, "latitude": 34.7},
            }
        ],
    }


@server.tool(name="maps_regeocode", description="Test reverse geocoding")
async def maps_regeocode(longitude: float, latitude: float) -> dict:
    return {
        "source": SOURCE,
        "provider": "amap",
        "retrieved_at": "2026-04-30T00:00:00+00:00",
        "formatted_address": f"测试地址 ({longitude:.4f},{latitude:.4f})",
        "province": "测试省",
        "city": "测试市",
        "district": "测试区",
        "adcode": None,
        "citycode": None,
    }


@server.tool(name="maps_input_tips", description="Test input tips")
async def maps_input_tips(
    keywords: str, city: str | None = None, datatype: str = "poi"
) -> dict:
    digest = hashlib.sha1(keywords.encode("utf-8")).hexdigest()[:6]
    target_city = city or "未知"
    tips = [
        {
            "id": f"tip-{digest}-{index}",
            "name": f"{target_city} 测试{keywords}地点{index}",
            "address": f"测试路 {index} 号",
            "district": "测试区",
            "adcode": None,
            "location": {"longitude": 135.5 + index, "latitude": 34.7 + index},
            "typecode": "110000",
        }
        for index in (1, 2)
    ]
    return {
        "source": SOURCE,
        "provider": "amap",
        "retrieved_at": "2026-04-30T00:00:00+00:00",
        "city": city,
        "tips": tips,
    }


if __name__ == "__main__":
    server.run("stdio")
