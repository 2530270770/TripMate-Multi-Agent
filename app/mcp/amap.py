"""Amap (高德地图) REST adapter used by the bundled MCP server.

The adapter normalizes Amap Web Service responses into small JSON-serializable
records. It never invents fields that Amap did not return; missing values stay
``None``. API keys are only sent as request parameters and never logged.
"""

from __future__ import annotations

from typing import Any, Protocol

import httpx

from app.core.exceptions import ProviderError, ProviderTimeoutError, ProviderUnavailableError

AMAP_SOURCE = "高德地图 (Amap Web Service)"
AMAP_BASE_URL = "https://restapi.amap.com"


class AmapGateway(Protocol):
    """Narrow interface consumed by the MCP server tools (replaceable in tests)."""

    async def weather(self, city: str) -> dict[str, Any]: ...

    async def geocode(self, address: str, city: str | None = None) -> list[dict[str, Any]]: ...

    async def regeocode(self, longitude: float, latitude: float) -> dict[str, Any]: ...

    async def input_tips(
        self, keywords: str, city: str | None = None, datatype: str = "poi"
    ) -> list[dict[str, Any]]: ...


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text == "[]":
        return None
    return text


def _number(value: Any) -> float | None:
    text = _text(value)
    if text is None:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _location(value: Any) -> dict[str, float] | None:
    """Parse Amap's 'longitude,latitude' string into explicit coordinates."""
    text = _text(value)
    if not text:
        return None
    parts = text.split(",")
    if len(parts) != 2:
        return None
    try:
        longitude, latitude = float(parts[0]), float(parts[1])
    except ValueError:
        return None
    return {"longitude": longitude, "latitude": latitude}


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _api_error(info: str | None, infocode: str | None) -> str:
    detail = info or "unknown error"
    suffix = f" ({infocode})" if infocode else ""
    return f"Amap API returned an error: {detail}{suffix}."


class AmapClient:
    """Async Amap Web Service client with explicit error mapping."""

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = AMAP_BASE_URL,
        timeout_seconds: float = 20.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not api_key or not api_key.strip():
            raise ValueError("Amap api_key is required")
        self._api_key = api_key.strip()
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout_seconds
        self._transport = transport

    async def _get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        query = {key: value for key, value in params.items() if value is not None}
        query["key"] = self._api_key
        try:
            async with httpx.AsyncClient(
                base_url=self._base_url,
                timeout=self._timeout,
                transport=self._transport,
                headers={"User-Agent": "TripMate-Amap-MCP/1.0"},
            ) as client:
                response = await client.get(path, params=query)
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError("Amap request timed out.") from exc
        except httpx.HTTPError as exc:
            raise ProviderUnavailableError("Amap service is unreachable.") from exc
        if response.status_code == 429 or response.status_code >= 500:
            raise ProviderUnavailableError(f"Amap service returned HTTP {response.status_code}.")
        if response.status_code >= 400:
            raise ProviderError(f"Amap rejected the request (HTTP {response.status_code}).")
        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderError("Amap returned a non-JSON response.") from exc
        if not isinstance(payload, dict):
            raise ProviderError("Amap returned an unexpected response shape.")
        if str(payload.get("status", "")) != "1":
            # Amap error responses contain `info` and an `infocode`; never include the key.
            message = _api_error(_text(payload.get("info")), _text(payload.get("infocode")))
            raise ProviderError(message[:300])
        return payload

    async def weather(self, city: str) -> dict[str, Any]:
        """Return the Amap forecast for a city (city name or adcode)."""
        payload = await self._get(
            "/v3/weather/weatherInfo",
            {"city": city, "extensions": "all", "output": "JSON"},
        )
        forecasts = _as_list(payload.get("forecasts"))
        if not forecasts or not isinstance(forecasts[0], dict):
            return {"city": city, "province": None, "adcode": None, "report_time": None, "casts": []}
        forecast = forecasts[0]
        casts: list[dict[str, Any]] = []
        for cast in _as_list(forecast.get("casts")):
            if not isinstance(cast, dict):
                continue
            casts.append(
                {
                    "date": _text(cast.get("date")),
                    "day_weather": _text(cast.get("dayweather")),
                    "night_weather": _text(cast.get("nightweather")),
                    "day_temp_c": _number(cast.get("daytemp")),
                    "night_temp_c": _number(cast.get("nighttemp")),
                    "day_wind": _text(cast.get("daywind")),
                    "day_power": _text(cast.get("daypower")),
                }
            )
        return {
            "city": _text(forecast.get("city")) or city,
            "province": _text(forecast.get("province")),
            "adcode": _text(forecast.get("adcode")),
            "report_time": _text(forecast.get("reporttime")),
            "casts": casts,
        }

    async def geocode(self, address: str, city: str | None = None) -> list[dict[str, Any]]:
        payload = await self._get(
            "/v3/geocode/geo",
            {"address": address, "city": city, "output": "JSON"},
        )
        results: list[dict[str, Any]] = []
        for item in _as_list(payload.get("geocodes")):
            if not isinstance(item, dict):
                continue
            results.append(
                {
                    "formatted_address": _text(item.get("formatted_address")),
                    "province": _text(item.get("province")),
                    "city": _text(item.get("city")),
                    "district": _text(item.get("district")),
                    "adcode": _text(item.get("adcode")),
                    "level": _text(item.get("level")),
                    "location": _location(item.get("location")),
                }
            )
        return results

    async def regeocode(self, longitude: float, latitude: float) -> dict[str, Any]:
        payload = await self._get(
            "/v3/geocode/regeo",
            {"location": f"{longitude:.6f},{latitude:.6f}", "output": "JSON"},
        )
        regeocode = payload.get("regeocode")
        if not isinstance(regeocode, dict):
            return {
                "formatted_address": None,
                "province": None,
                "city": None,
                "district": None,
                "adcode": None,
                "citycode": None,
            }
        component = regeocode.get("addressComponent")
        if not isinstance(component, dict):
            component = {}
        return {
            "formatted_address": _text(regeocode.get("formatted_address")),
            "province": _text(component.get("province")),
            "city": _text(component.get("city")),
            "district": _text(component.get("district")),
            "adcode": _text(component.get("adcode")),
            "citycode": _text(component.get("citycode")),
        }

    async def input_tips(
        self, keywords: str, city: str | None = None, datatype: str = "poi"
    ) -> list[dict[str, Any]]:
        payload = await self._get(
            "/v3/assistant/inputtips",
            {"keywords": keywords, "city": city, "datatype": datatype, "output": "JSON"},
        )
        tips: list[dict[str, Any]] = []
        for item in _as_list(payload.get("tips")):
            if not isinstance(item, dict):
                continue
            name = _text(item.get("name"))
            if not name:
                continue
            tips.append(
                {
                    "id": _text(item.get("id")),
                    "name": name,
                    "address": _text(item.get("address")),
                    "district": _text(item.get("district")),
                    "adcode": _text(item.get("adcode")),
                    "location": _location(item.get("location")),
                    "typecode": _text(item.get("typecode")),
                }
            )
        return tips


__all__ = ["AMAP_SOURCE", "AmapClient", "AmapGateway"]
