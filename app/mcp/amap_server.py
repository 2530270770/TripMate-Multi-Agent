"""TripMate's bundled Amap MCP server (stdio transport by default).

Exposes four MCP tools backed by Amap Web Services:

- ``maps_weather``: weather forecast for a city
- ``maps_geo``: geocoding
- ``maps_regeocode``: reverse geocoding
- ``maps_input_tips``: place input tips / POI suggestions

The server writes protocol messages to stdout, so all diagnostics go to stderr.
Run it through the MCP client (``AMAP_MCP_ENABLED=true``) rather than directly.
"""

from __future__ import annotations

import logging
import os
import sys
from datetime import datetime, timezone
from typing import Any

from mcp.server import MCPServer

from app.core.logging import configure_logging
from app.mcp.amap import AMAP_SOURCE, AmapClient, AmapGateway

logger = logging.getLogger("tripmate.mcp.amap_server")


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def create_server(gateway: AmapGateway, *, source: str = AMAP_SOURCE) -> MCPServer:
    """Build the MCP server around a gateway (a fake gateway is used in tests)."""
    server = MCPServer(
        "tripmate-amap",
        instructions=(
            "Travel research tools backed by Amap (高德地图). Returned values are provider data; "
            "missing fields are null and must not be treated as facts."
        ),
    )

    @server.tool(
        name="maps_weather",
        description=(
            "Query Amap (高德地图) weather forecast for a Chinese city by city name or adcode. "
            "Returns daily day/night weather and temperatures for the dates Amap provides "
            "(usually a few days). Do not extrapolate to dates not returned."
        ),
    )
    async def maps_weather(city: str) -> dict[str, Any]:
        """Get the Amap forecast for ``city``."""
        data = await gateway.weather(city)
        return {"source": source, "provider": "amap", "retrieved_at": _utcnow(), **data}

    @server.tool(
        name="maps_geo",
        description=(
            "Geocode a structured address to longitude/latitude using Amap (高德地图). "
            "Use the optional city to disambiguate addresses in China. "
            "Returns normalized geocodes with location, adcode and administrative fields."
        ),
    )
    async def maps_geo(address: str, city: str | None = None) -> dict[str, Any]:
        """Geocode ``address`` (optionally within ``city``)."""
        results = await gateway.geocode(address, city)
        return {"source": source, "provider": "amap", "retrieved_at": _utcnow(), "results": results}

    @server.tool(
        name="maps_regeocode",
        description=(
            "Reverse geocode longitude/latitude to an administrative address using Amap (高德地图). "
            "Returns formatted_address, province, city, district, adcode and citycode."
        ),
    )
    async def maps_regeocode(longitude: float, latitude: float) -> dict[str, Any]:
        """Reverse geocode a coordinate pair."""
        data = await gateway.regeocode(longitude, latitude)
        return {"source": source, "provider": "amap", "retrieved_at": _utcnow(), **data}

    @server.tool(
        name="maps_input_tips",
        description=(
            "Get Amap (高德地图) place input tips / POI suggestions by keyword and city. "
            "Use the exact destination city so candidates remain in the right city. "
            "Returns candidate names, addresses, districts and coordinates; prices, ratings and "
            "opening hours are not provided."
        ),
    )
    async def maps_input_tips(
        keywords: str, city: str | None = None, datatype: str = "poi"
    ) -> dict[str, Any]:
        """Suggest places for ``keywords`` within ``city``."""
        tips = await gateway.input_tips(keywords, city, datatype)
        return {
            "source": source,
            "provider": "amap",
            "retrieved_at": _utcnow(),
            "city": city,
            "tips": tips,
        }

    return server


def main() -> None:
    configure_logging(os.environ.get("LOG_LEVEL", "WARNING"))
    # Never let HTTP request logs expose the Amap key embedded in query strings.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    api_key = (os.environ.get("AMAP_API_KEY") or "").strip()
    if not api_key:
        print(
            "AMAP_API_KEY is required to run the bundled Amap MCP server.",
            file=sys.stderr,
        )
        raise SystemExit(2)
    try:
        timeout = float(os.environ.get("AMAP_HTTP_TIMEOUT_SECONDS", "20"))
    except ValueError:
        timeout = 20.0
    gateway = AmapClient(api_key, timeout_seconds=timeout)
    create_server(gateway).run("stdio")


if __name__ == "__main__":
    main()
