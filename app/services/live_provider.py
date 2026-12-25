"""Live travel-data provider backed by real, key-free public open-data services.

Sources:
- OpenStreetMap Nominatim for destination geocoding/bounding boxes
- OpenStreetMap Overpass API for attractions, restaurants, and place details
- Open-Meteo for weather forecast / recent / historical archive data
- OSRM-compatible routing at routing.openstreetmap.de for walking and driving
- Wikipedia (zh, falling back to en) for destination summaries

All returned records carry real source names/URLs and `data_origin=provider`.
Unknown facts (prices, ratings, durations, fares) remain None; nothing is
fabricated. Public services have usage policies and rate limits, so requests
are cached, the Nominatim interval is throttled, and failures are mapped to
transient/permanent provider errors for the ToolExecutor retry policy.
"""

from __future__ import annotations

import asyncio
import re
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from app.core.config import Settings
from app.core.exceptions import (
    ProviderError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    TripMateError,
)
from app.models.travel import (
    DataOrigin,
    DestinationInfo,
    Place,
    RouteEstimate,
    WeatherInfo,
)

SOURCE_OVERPASS = "OpenStreetMap (Overpass API)"
SOURCE_FORECAST = "Open-Meteo forecast API"
SOURCE_ARCHIVE = "Open-Meteo historical archive API"
SOURCE_ROUTING = "OpenStreetMap Routing (routing.openstreetmap.de)"
SOURCE_WIKI_ZH = "Wikipedia (Chinese)"
SOURCE_WIKI_EN = "Wikipedia (English)"

_TOURISM_LABELS = {
    "attraction": "景点",
    "museum": "博物馆",
    "viewpoint": "观景",
    "theme_park": "主题公园",
    "zoo": "动物园",
    "aquarium": "水族馆",
    "gallery": "美术馆",
    "artwork": "艺术",
    "garden": "花园",
}
_HISTORIC_LABELS = {
    "castle": "历史",
    "monument": "历史",
    "memorial": "历史",
    "ruins": "历史",
    "fort": "历史",
    "palace": "历史",
    "temple": "寺庙",
    "shrine": "神社",
    "church": "教堂",
    "building": "历史建筑",
}
_LEISURE_LABELS = {
    "park": "自然",
    "garden": "自然",
    "nature_reserve": "自然",
}
_AMENITY_LABELS = {
    "restaurant": "美食",
    "cafe": "咖啡",
    "fast_food": "快餐",
}
_CUISINE_LABELS = {
    "ramen": "拉面",
    "sushi": "寿司",
    "japanese": "日本料理",
    "chinese": "中餐",
    "italian": "意大利菜",
    "indian": "印度菜",
    "thai": "泰国菜",
    "korean": "韩国菜",
    "burger": "汉堡",
    "pizza": "披萨",
    "seafood": "海鲜",
    "coffee_shop": "咖啡",
    "dessert": "甜品",
    "noodle": "面食",
    "barbecue": "烤肉",
    "yakiniku": "烤肉",
}
_CURRENCY_CODES = ("JPY", "USD", "CNY", "EUR", "GBP", "KRW", "HKD", "TWD", "THB", "SGD", "AUD", "CAD")
_CHARGE_RE = re.compile(r"(?P<amount>\d+(?:\.\d+)?)\s*(?P<currency>" + "|".join(_CURRENCY_CODES) + r")", re.IGNORECASE)
_OSM_ID_RE = re.compile(r"^osm:(node|way|relation):(\d+)$")

_WMO_CONDITIONS = {
    0: "晴",
    1: "晴间多云",
    2: "多云",
    3: "阴",
    45: "雾",
    48: "雾凇",
    51: "小毛毛雨",
    53: "毛毛雨",
    55: "大毛毛雨",
    56: "冻毛毛雨",
    57: "强冻毛毛雨",
    61: "小雨",
    63: "中雨",
    65: "大雨",
    66: "冻雨",
    67: "强冻雨",
    71: "小雪",
    73: "中雪",
    75: "大雪",
    77: "米雪",
    80: "小阵雨",
    81: "阵雨",
    82: "强阵雨",
    85: "阵雪",
    86: "强阵雪",
    95: "雷阵雨",
    96: "雷阵雨伴冰雹",
    99: "强雷暴伴冰雹",
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


_MISSING = object()


class _TTLCache:
    """Small process-local TTL cache with observable hit/miss/expiry counters."""

    def __init__(self, ttl_seconds: float) -> None:
        self.ttl_seconds = ttl_seconds
        self._items: dict[Any, tuple[float, Any]] = {}
        self.hits = 0
        self.misses = 0
        self.expired = 0

    def get(self, key: Any, default: Any = None) -> Any:
        item = self._items.get(key)
        if item is None:
            self.misses += 1
            return default
        expires_at, value = item
        if time.monotonic() >= expires_at:
            del self._items[key]
            self.expired += 1
            self.misses += 1
            return default
        self.hits += 1
        return value

    def set(self, key: Any, value: Any, *, ttl_seconds: float | None = None) -> None:
        ttl = self.ttl_seconds if ttl_seconds is None else ttl_seconds
        self._items[key] = (time.monotonic() + ttl, value)

    def setdefault(self, key: Any, value: Any) -> Any:
        existing = self.get(key, _MISSING)
        if existing is _MISSING:
            self.set(key, value)
            return value
        return existing

    def values(self) -> list[Any]:
        return [
            value
            for key in list(self._items)
            if (value := self.get(key, _MISSING)) is not _MISSING
        ]

    def __len__(self) -> int:
        now = time.monotonic()
        live_keys = []
        for key, (expires_at, _value) in list(self._items.items()):
            if now >= expires_at:
                del self._items[key]
                self.expired += 1
            else:
                live_keys.append(key)
        return len(live_keys)


def _unique(values: list[str]) -> list[str]:
    return list(dict.fromkeys(value for value in values if value))


def _labels_for_tags(tags: dict[str, Any], kind: str) -> list[str]:
    labels: list[str] = []
    tourism = str(tags.get("tourism") or "").strip()
    if tourism:
        labels.append(_TOURISM_LABELS.get(tourism, tourism.replace("_", " ")))
    historic = str(tags.get("historic") or "").strip()
    if historic:
        labels.append(_HISTORIC_LABELS.get(historic, "历史"))
    leisure = str(tags.get("leisure") or "").strip()
    if leisure:
        labels.append(_LEISURE_LABELS.get(leisure, leisure.replace("_", " ")))
    amenity = str(tags.get("amenity") or "").strip()
    if amenity:
        labels.append(_AMENITY_LABELS.get(amenity, amenity.replace("_", " ")))
    cuisine = str(tags.get("cuisine") or "").strip()
    if cuisine:
        for token in re.split(r"[;,]", cuisine):
            token = token.strip().lower()
            if token:
                labels.append(_CUISINE_LABELS.get(token, token.replace("_", " ")))
    if kind == "restaurant":
        labels.append("美食")
    if not labels:
        labels.append("餐饮" if kind == "restaurant" else "景点")
    return _unique(labels)


def _notability(tags: dict[str, Any]) -> int:
    score = 0
    if tags.get("wikidata"):
        score += 2
    if tags.get("wikipedia"):
        score += 1
    if tags.get("website") or tags.get("contact:website"):
        score += 1
    if tags.get("opening_hours"):
        score += 1
    return score


def _parse_cost(tags: dict[str, Any]) -> tuple[Decimal | None, str | None]:
    charge = str(tags.get("charge") or "")
    match = _CHARGE_RE.search(charge)
    if match:
        try:
            return Decimal(match.group("amount")), match.group("currency").upper()
        except InvalidOperation:
            pass
    fee = str(tags.get("fee") or "").strip().lower()
    if fee == "no":
        return Decimal("0"), None
    return None, None


def _address_from_tags(tags: dict[str, Any]) -> str | None:
    full = tags.get("addr:full")
    if full:
        return str(full)
    parts: list[str] = []
    street = tags.get("addr:street")
    number = tags.get("addr:housenumber")
    if street:
        parts.append(f"{street} {number}".strip())
    elif number:
        parts.append(str(number))
    for key in ("addr:city", "addr:suburb", "addr:postcode"):
        value = tags.get(key)
        if value:
            parts.append(str(value))
            break
    return ", ".join(parts) or None


def _first_name(tags: dict[str, Any]) -> str | None:
    for key in ("name:zh", "name:zh-Hans", "name:zh-CN", "name:zh-Hant", "name", "name:en"):
        value = tags.get(key)
        if isinstance(value, str) and value.strip():
            # OSM occasionally stores alternate names separated by semicolons.
            return value.split(";")[0].strip() or value.strip()
    return None


def _list_value(values: Any, index: int) -> Any:
    if isinstance(values, list) and index < len(values):
        return values[index]
    return None


class LiveOpenDataProvider:
    """Real provider using public open-data APIs. No API keys required."""

    name = "live"

    def __init__(self, settings: Settings, *, http_client: httpx.AsyncClient | None = None) -> None:
        self.settings = settings
        self._http_client = http_client
        self._geocode_cache = _TTLCache(settings.live_geocode_cache_ttl_seconds)
        self._place_cache = _TTLCache(settings.live_place_cache_ttl_seconds)
        self._overpass_cache = _TTLCache(settings.live_overpass_cache_ttl_seconds)
        self._overpass_raw_cache = _TTLCache(settings.live_overpass_cache_ttl_seconds)
        self._nominatim_lock = asyncio.Lock()
        self._last_nominatim = 0.0

    @property
    def cache_stats(self) -> dict[str, dict[str, int]]:
        """Return process-local cache counters; no cached travel data is exposed."""
        return {
            name: {
                "hits": cache.hits,
                "misses": cache.misses,
                "expired": cache.expired,
                "entries": len(cache),
            }
            for name, cache in (
                ("geocode", self._geocode_cache),
                ("place", self._place_cache),
                ("overpass", self._overpass_cache),
                ("overpass_raw", self._overpass_raw_cache),
            )
        }

    # ------------------------------------------------------------------ HTTP
    async def _request_json(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        data: dict[str, Any] | None = None,
    ) -> Any:
        request_headers = {
            "User-Agent": self.settings.live_user_agent,
            "Accept": "application/json",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            **(headers or {}),
        }
        host = urlsplit(url).hostname or "unknown host"
        try:
            if self._http_client is not None:
                if method == "POST":
                    response = await self._http_client.post(
                        url, data=data, headers=request_headers
                    )
                else:
                    response = await self._http_client.get(url, params=params, headers=request_headers)
            else:
                async with httpx.AsyncClient(
                    timeout=self.settings.live_http_timeout_seconds, follow_redirects=True
                ) as client:
                    if method == "POST":
                        response = await client.post(url, data=data, headers=request_headers)
                    else:
                        response = await client.get(url, params=params, headers=request_headers)
        except httpx.TimeoutException as exc:
            detail = str(exc).strip() or "no additional details"
            raise ProviderTimeoutError(
                f"Open-data request to {host} timed out ({type(exc).__name__}): {detail}"
            ) from exc
        except httpx.HTTPError as exc:
            detail = str(exc).strip() or "no additional details"
            raise ProviderUnavailableError(
                f"Open-data request to {host} failed ({type(exc).__name__}): {detail}"
            ) from exc
        if response.status_code == 429 or response.status_code >= 500:
            raise ProviderUnavailableError(
                f"Open-data service {host} returned HTTP {response.status_code}."
            )
        if response.status_code >= 400:
            raise ProviderError(
                f"Open-data service {host} rejected the request (HTTP {response.status_code})."
            )
        try:
            return response.json()
        except ValueError as exc:
            raise ProviderError(f"Open-data service {host} returned invalid JSON.") from exc

    async def _get_json(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        retry: bool = True,
    ) -> Any:
        attempts = 2 if retry else 1
        for attempt in range(attempts):
            try:
                return await self._request_json("GET", url, params=params, headers=headers)
            except (ProviderTimeoutError, ProviderUnavailableError):
                if attempt == attempts - 1:
                    raise
                await asyncio.sleep(0.8)
        raise ProviderUnavailableError("Open-data request failed.")

    async def _post_form_json(self, url: str, data: dict[str, Any]) -> Any:
        return await self._request_json("POST", url, data=data)

    async def _nominatim_get(self, path: str, params: dict[str, Any]) -> Any:
        attempts = 2
        for attempt in range(attempts):
            async with self._nominatim_lock:
                wait = self.settings.nominatim_min_interval_seconds - (
                    time.monotonic() - self._last_nominatim
                )
                if wait > 0:
                    await asyncio.sleep(wait)
                try:
                    return await self._get_json(
                        f"{self.settings.nominatim_url.rstrip('/')}{path}",
                        params=params,
                        retry=False,
                    )
                except (ProviderTimeoutError, ProviderUnavailableError):
                    if attempt == attempts - 1:
                        raise
                finally:
                    self._last_nominatim = time.monotonic()
            await asyncio.sleep(1.0)
        raise ProviderUnavailableError("Open-data request failed.")

    # ------------------------------------------------------------------ geocoding
    async def _geocode(self, destination: str) -> dict[str, Any] | None:
        key = destination.strip().lower()
        cached = self._geocode_cache.get(key, _MISSING)
        if cached is not _MISSING:
            return cached
        try:
            data = await self._nominatim_get(
                "/search",
                {
                    "q": destination,
                    "format": "jsonv2",
                    "limit": 1,
                    "addressdetails": 0,
                },
            )
        except TripMateError:
            raise
        result: dict[str, Any] | None = None
        if isinstance(data, list) and data:
            item = data[0]
            try:
                lat = float(item["lat"])
                lon = float(item["lon"])
            except (KeyError, TypeError, ValueError):
                lat = lon = None
            if lat is not None and lon is not None:
                bbox = item.get("boundingbox") or []
                try:
                    if len(bbox) == 4:
                        south, north, west, east = (float(value) for value in bbox)
                    else:
                        south, north, west, east = lat - 0.06, lat + 0.06, lon - 0.06, lon + 0.06
                    if south >= north or west >= east:
                        south, north, west, east = lat - 0.06, lat + 0.06, lon - 0.06, lon + 0.06
                except (TypeError, ValueError):
                    south, north, west, east = lat - 0.06, lat + 0.06, lon - 0.06, lon + 0.06
                result = {
                    "lat": lat,
                    "lon": lon,
                    "bbox": (south, west, north, east),  # Overpass order: south,west,north,east
                    "display_name": item.get("display_name") or destination,
                    "name": item.get("name") or destination,
                }
        ttl = (
            self.settings.live_geocode_cache_ttl_seconds
            if result is not None
            else self.settings.live_negative_cache_ttl_seconds
        )
        self._geocode_cache.set(key, result, ttl_seconds=ttl)
        return result

    # ------------------------------------------------------------------ OSM places
    def _place_from_osm(self, element: dict[str, Any], destination: str, kind: str) -> Place | None:
        tags = element.get("tags") or {}
        element_type = element.get("type")
        element_id = element.get("id")
        if not element_type or element_id is None:
            return None
        name = _first_name(tags)
        if not name:
            return None
        lat = element.get("lat")
        lon = element.get("lon")
        if lat is None or lon is None:
            center = element.get("center") or {}
            lat = center.get("lat")
            lon = center.get("lon")
        try:
            lat_value = float(lat)
            lon_value = float(lon)
        except (TypeError, ValueError):
            return None
        if not (-90 <= lat_value <= 90 and -180 <= lon_value <= 180):
            return None
        cost, currency = _parse_cost(tags)
        description = tags.get("description:zh") or tags.get("description")
        if isinstance(description, str):
            description = description[:800]
        place_id = f"osm:{element_type}:{element_id}"
        place = Place(
            place_id=place_id,
            name=name,
            city=destination,
            category="restaurant" if kind == "restaurant" else "attraction",
            address=_address_from_tags(tags),
            latitude=lat_value,
            longitude=lon_value,
            description=description or None,
            tags=_labels_for_tags(tags, kind),
            estimated_visit_duration_minutes=None,
            estimated_cost=cost,
            currency=currency,
            opening_hours=(tags.get("opening_hours") or None),
            rating=None,
            source_name=SOURCE_OVERPASS,
            source_url=f"https://www.openstreetmap.org/{element_type}/{element_id}",
            retrieved_at=_now(),
            data_origin=DataOrigin.PROVIDER,
        )
        # Keep the first retrieved copy so cached lookups stay consistent across
        # merged Overpass queries (notable + fallback lists).
        # Keep the first copy while its cache entry is valid so merged
        # notable/fallback queries return the same normalized Place instance.
        self._place_cache.setdefault(place_id, place)
        return place

    def _overpass_query(
        self, bbox: tuple[float, float, float, float], kind: str, notable_only: bool = False
    ) -> str:
        south, west, north, east = bbox
        bbox_text = f"{south:.6f},{west:.6f},{north:.6f},{east:.6f}"
        notable = '["wikidata"]' if notable_only else ""
        if kind == "restaurant":
            return (
                "[out:json][timeout:20];\n"
                "(\n"
                f'  nwr["amenity"~"^(restaurant|cafe|fast_food)$"]["name"]({bbox_text});\n'
                ");\n"
                "out center 200;"
            )
        return (
            "[out:json][timeout:20];\n"
            "(\n"
            f'  nwr["tourism"~"^(attraction|museum|viewpoint|theme_park|zoo|aquarium|gallery|artwork)$"]["name"]{notable}({bbox_text});\n'
            f'  nwr["historic"~"^(castle|monument|memorial|ruins|fort|palace|temple|shrine|church)$"]["name"]{notable}({bbox_text});\n'
            f'  nwr["leisure"~"^(park|garden|nature_reserve)$"]["name"]{notable}({bbox_text});\n'
            ");\n"
            "out center 300;"
        )

    async def _overpass_post(self, query: str) -> Any:
        urls = list(
            dict.fromkeys(
                url for url in (self.settings.overpass_url, self.settings.overpass_fallback_url) if url
            )
        )
        last_error: TripMateError | None = None
        for attempt in range(2):
            for url in urls:
                try:
                    return await self._post_form_json(url, {"data": query})
                except (ProviderTimeoutError, ProviderUnavailableError) as exc:
                    last_error = exc
                    continue
                except TripMateError:
                    raise
            if attempt == 0:
                await asyncio.sleep(1.0)
        if last_error is not None:
            raise last_error
        raise ProviderUnavailableError("No OpenStreetMap Overpass endpoint is configured.")

    async def _fetch_overpass(
        self, destination: str, kind: str, notable_only: bool
    ) -> list[Place]:
        key = (destination.strip().lower(), kind, notable_only)
        cached = self._overpass_raw_cache.get(key, _MISSING)
        if cached is not _MISSING:
            return cached
        geo = await self._geocode(destination)
        if geo is None:
            self._overpass_raw_cache.set(
                key, [], ttl_seconds=self.settings.live_negative_cache_ttl_seconds
            )
            return []
        data = await self._overpass_post(self._overpass_query(geo["bbox"], kind, notable_only))
        if not isinstance(data, dict) or not isinstance(data.get("elements"), list):
            raise ProviderError("OpenStreetMap Overpass API returned an invalid response.")
        elements = data["elements"]
        if not elements:
            remark = str(data.get("remark") or "").lower()
            if remark and ("timed out" in remark or "error" in remark):
                raise ProviderUnavailableError("OpenStreetMap Overpass API reported a query error.")
            self._overpass_raw_cache.set(
                key, [], ttl_seconds=self.settings.live_negative_cache_ttl_seconds
            )
            return []
        ranked: list[tuple[int, str, Place]] = []
        seen: set[str] = set()
        for element in elements:
            if not isinstance(element, dict):
                continue
            place = self._place_from_osm(element, destination, kind)
            if place is None or place.place_id in seen:
                continue
            seen.add(place.place_id)
            ranked.append((_notability(element.get("tags") or {}), place.name, place))
        ranked.sort(key=lambda item: (-item[0], item[1]))
        places = [item[2] for item in ranked]
        self._overpass_raw_cache.set(
            key,
            places,
            ttl_seconds=(
                self.settings.live_overpass_cache_ttl_seconds
                if places
                else self.settings.live_negative_cache_ttl_seconds
            ),
        )
        return places

    async def _fetch_places(self, destination: str, kind: str) -> list[Place]:
        key = (destination.strip().lower(), kind)
        cached = self._overpass_cache.get(key, _MISSING)
        if cached is not _MISSING:
            return cached
        if kind == "attraction":
            places = await self._fetch_overpass(destination, kind, notable_only=True)
            if len(places) < 8:
                general = await self._fetch_overpass(destination, kind, notable_only=False)
                seen = {place.place_id for place in places}
                places = [*places, *[place for place in general if place.place_id not in seen]]
        else:
            places = await self._fetch_overpass(destination, kind, notable_only=False)
        self._overpass_cache.set(
            key,
            places,
            ttl_seconds=(
                self.settings.live_overpass_cache_ttl_seconds
                if places
                else self.settings.live_negative_cache_ttl_seconds
            ),
        )
        return places

    @staticmethod
    def _interest_score(place: Place, interests: list[str]) -> int:
        score = 0
        name = place.name.lower()
        tags = [tag.lower() for tag in place.tags]
        for interest in interests:
            needle = interest.lower().strip()
            if not needle:
                continue
            if needle in name or any(needle in tag or tag in needle for tag in tags):
                score += 1
        return score

    async def search_attractions(self, destination: str, interests: list[str], limit: int = 5) -> list[Place]:
        places = await self._fetch_places(destination, "attraction")
        ranked = sorted(places, key=lambda place: -self._interest_score(place, interests))
        return ranked[: max(1, min(limit, 20))]

    async def search_restaurants(self, destination: str, preferences: list[str], limit: int = 4) -> list[Place]:
        places = await self._fetch_places(destination, "restaurant")
        ranked = sorted(places, key=lambda place: -self._interest_score(place, preferences))
        return ranked[: max(1, min(limit, 20))]

    async def get_place_details(self, place_id: str) -> Place | None:
        cached = self._place_cache.get(place_id)
        if cached is not None:
            return cached
        match = _OSM_ID_RE.match(place_id)
        if not match:
            return None
        element_type, element_id = match.group(1), match.group(2)
        data = await self._overpass_post(
            f"[out:json][timeout:20];{element_type}({element_id});out center;"
        )
        elements = data.get("elements") if isinstance(data, dict) else None
        if not elements:
            return None
        element = elements[0]
        tags = element.get("tags") or {}
        kind = "restaurant" if tags.get("amenity") in {"restaurant", "cafe", "fast_food"} else "attraction"
        city = (
            tags.get("addr:city")
            or tags.get("addr:suburb")
            or tags.get("is_in:city")
            or "Unknown"
        )
        place = self._place_from_osm(element, str(city), kind)
        return place

    # ------------------------------------------------------------------ weather
    async def _weather_request(
        self,
        url: str,
        geo: dict[str, Any],
        start: date,
        end: date,
        *,
        mode: str,
        source_name: str,
        notes: str,
        location: str,
    ) -> list[WeatherInfo]:
        if mode == "forecast":
            daily = "temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code"
        else:
            daily = "temperature_2m_max,temperature_2m_min,weather_code"
        data = await self._get_json(
            url,
            params={
                "latitude": geo["lat"],
                "longitude": geo["lon"],
                "daily": daily,
                "timezone": "auto",
                "start_date": start.isoformat(),
                "end_date": end.isoformat(),
            },
        )
        daily_data = data.get("daily") if isinstance(data, dict) else None
        if not isinstance(daily_data, dict) or not isinstance(daily_data.get("time"), list):
            raise ProviderError("Open-Meteo returned an invalid daily weather response.")
        times = daily_data["time"]
        results: list[WeatherInfo] = []
        for index, day_text in enumerate(times):
            try:
                day = date.fromisoformat(str(day_text))
            except ValueError:
                continue
            if day < start or day > end:
                continue
            code_value = _list_value(daily_data.get("weather_code"), index)
            try:
                condition = _WMO_CONDITIONS.get(int(code_value)) if code_value is not None else None
            except (TypeError, ValueError):
                condition = None
            max_temp = _list_value(daily_data.get("temperature_2m_max"), index)
            min_temp = _list_value(daily_data.get("temperature_2m_min"), index)
            precipitation_probability = None
            if mode == "forecast":
                raw_probability = _list_value(daily_data.get("precipitation_probability_max"), index)
                if raw_probability is not None:
                    try:
                        precipitation_probability = max(0, min(100, int(round(float(raw_probability)))))
                    except (TypeError, ValueError):
                        precipitation_probability = None
            try:
                max_temp_value = float(max_temp) if max_temp is not None else None
                min_temp_value = float(min_temp) if min_temp is not None else None
            except (TypeError, ValueError):
                max_temp_value = min_temp_value = None
            results.append(
                WeatherInfo(
                    location=location,
                    date=day,
                    condition=condition,
                    min_temperature_c=min_temp_value,
                    max_temperature_c=max_temp_value,
                    precipitation_probability=precipitation_probability,
                    source_name=source_name,
                    source_url=url,
                    retrieved_at=_now(),
                    data_origin=DataOrigin.PROVIDER,
                    notes=notes,
                )
            )
        return results

    async def get_weather(self, location: str, start_date: date, end_date: date) -> list[WeatherInfo]:
        geo = await self._geocode(location)
        if geo is None:
            return []
        dates: list[date] = []
        cursor = start_date
        while cursor <= end_date and len(dates) < 31:
            dates.append(cursor)
            cursor += timedelta(days=1)
        today = datetime.now(timezone.utc).date()
        forecast_dates = [day for day in dates if today - timedelta(days=7) <= day <= today + timedelta(days=15)]
        archive_dates = [day for day in dates if day < today - timedelta(days=7)]
        results: list[WeatherInfo] = []
        if forecast_dates:
            results.extend(
                await self._weather_request(
                    self.settings.open_meteo_forecast_url,
                    geo,
                    min(forecast_dates),
                    max(forecast_dates),
                    mode="forecast",
                    source_name=SOURCE_FORECAST,
                    notes="Open-Meteo 预报/近期观测数据（非官方气象预警）。",
                    location=location,
                )
            )
        if archive_dates:
            results.extend(
                await self._weather_request(
                    self.settings.open_meteo_archive_url,
                    geo,
                    min(archive_dates),
                    max(archive_dates),
                    mode="archive",
                    source_name=SOURCE_ARCHIVE,
                    notes="Open-Meteo 历史再分析数据（非实时预报）。",
                    location=location,
                )
            )
        return sorted([item for item in results if start_date <= item.date <= end_date], key=lambda item: item.date)

    # ------------------------------------------------------------------ routes
    async def _resolve_coordinates(self, name: str) -> tuple[float, float, str] | None:
        place = self._place_cache.get(name)
        if place is None and name.startswith("osm:"):
            place = await self.get_place_details(name)
        if place is None:
            for candidate in self._place_cache.values():
                if candidate.name == name:
                    place = candidate
                    break
        if place is not None and place.latitude is not None and place.longitude is not None:
            return place.latitude, place.longitude, place.name
        geo = await self._geocode(name)
        if geo is not None:
            return geo["lat"], geo["lon"], str(geo.get("name") or name)
        return None

    async def search_route(self, origin: str, destination: str, mode: str) -> RouteEstimate:
        now = _now()
        profiles = {"walking": ("foot", "routed-foot"), "driving": ("driving", "routed-car")}
        if mode not in profiles:
            return RouteEstimate(
                origin_name=origin,
                destination_name=destination,
                mode=mode,
                available=False,
                notes=(
                    "Public transit routing is not available from the configured open routing service; "
                    "use walking/driving or plug in a dedicated transit provider."
                ),
                source_name=SOURCE_ROUTING,
                source_url=self.settings.routing_url,
                retrieved_at=now,
                data_origin=DataOrigin.UNKNOWN,
            )
        origin_coords = await self._resolve_coordinates(origin)
        destination_coords = await self._resolve_coordinates(destination)
        if origin_coords is None or destination_coords is None:
            return RouteEstimate(
                origin_name=origin,
                destination_name=destination,
                mode=mode,
                available=False,
                notes="Could not geocode the origin or destination place.",
                source_name=SOURCE_ROUTING,
                source_url=self.settings.routing_url,
                retrieved_at=now,
                data_origin=DataOrigin.UNKNOWN,
            )
        profile, service = profiles[mode]
        origin_lat, origin_lon, origin_name = origin_coords
        dest_lat, dest_lon, dest_name = destination_coords
        url = (
            f"{self.settings.routing_url.rstrip('/')}/{service}/route/v1/{profile}/"
            f"{origin_lon:.6f},{origin_lat:.6f};{dest_lon:.6f},{dest_lat:.6f}"
        )
        data = await self._get_json(
            url, params={"overview": "false", "alternatives": "false", "steps": "false"}
        )
        routes = data.get("routes") if isinstance(data, dict) else None
        if not isinstance(routes, list) or not routes:
            return RouteEstimate(
                origin_name=origin_name,
                destination_name=dest_name,
                mode=mode,
                available=False,
                notes="No route was returned by the open routing service.",
                source_name=SOURCE_ROUTING,
                source_url=url,
                retrieved_at=now,
                data_origin=DataOrigin.UNKNOWN,
            )
        route = routes[0] or {}
        try:
            distance_m = float(route.get("distance"))
            duration_s = float(route.get("duration"))
        except (TypeError, ValueError):
            return RouteEstimate(
                origin_name=origin_name,
                destination_name=dest_name,
                mode=mode,
                available=False,
                notes="The open routing service returned an incomplete route.",
                source_name=SOURCE_ROUTING,
                source_url=url,
                retrieved_at=now,
                data_origin=DataOrigin.UNKNOWN,
            )
        return RouteEstimate(
            origin_name=origin_name,
            destination_name=dest_name,
            mode=mode,
            distance_km=(Decimal(str(round(distance_m / 1000.0, 2)))),
            duration_minutes=max(1, int(round(duration_s / 60.0))),
            estimated_cost=None,
            currency=None,
            available=True,
            notes="Distance and duration from OSM open routing; fares/tickets are not included.",
            source_name=SOURCE_ROUTING,
            source_url=url,
            retrieved_at=now,
            data_origin=DataOrigin.PROVIDER,
        )

    # ------------------------------------------------------------------ destination info
    async def _wiki_extract(self, api_url: str, title: str) -> tuple[str, str, str] | None:
        data = await self._get_json(
            api_url,
            params={
                "action": "query",
                "prop": "extracts",
                "exintro": 1,
                "explaintext": 1,
                "titles": title,
                "format": "json",
                "redirects": 1,
            },
        )
        pages = ((data.get("query") or {}).get("pages")) if isinstance(data, dict) else None
        if not isinstance(pages, dict):
            return None
        for page in pages.values():
            if not isinstance(page, dict):
                continue
            extract = page.get("extract")
            page_title = page.get("title")
            if isinstance(extract, str) and extract.strip() and page_title:
                base = api_url.split("/w/api.php")[0].rstrip("/")
                page_url = f"{base}/wiki/{quote(str(page_title).replace(' ', '_'))}"
                return str(page_title), extract.strip(), page_url
        return None

    async def search_destination_info(self, destination: str, query: str | None = None) -> list[DestinationInfo]:
        results: list[tuple[str, str, str, str]] = []
        for api_url, source_name in (
            (self.settings.wikipedia_url, SOURCE_WIKI_ZH),
            (self.settings.wikipedia_fallback_url, SOURCE_WIKI_EN),
        ):
            try:
                extracted = await self._wiki_extract(api_url, destination)
            except ProviderError:
                extracted = None
            if extracted is not None:
                title, extract, page_url = extracted
                results.append((source_name, title, extract[:1500], page_url))
                break
        if not results:
            return []
        source_name, _title, summary, page_url = results[0]
        return [
            DestinationInfo(
                destination=destination,
                summary=summary,
                query=query,
                source_name=source_name,
                source_url=page_url,
                retrieved_at=_now(),
                data_origin=DataOrigin.PROVIDER,
            )
        ]
