"""Travel data provider protocol, mock adapter, and factory."""

from __future__ import annotations

import hashlib
import math
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Protocol

from app.core.config import Settings
from app.core.exceptions import ConfigurationError
from app.models.travel import (
    DataOrigin,
    DestinationInfo,
    Place,
    RouteEstimate,
    WeatherInfo,
)
from app.services.cities import canonical_city, supported_cities
from app.services.mock_data import (
    MOCK_CURRENCY,
    MOCK_INFO_SOURCE,
    MOCK_ROUTE_SOURCE,
    MOCK_WEATHER_SOURCE,
    build_catalog,
)


class TravelDataProvider(Protocol):
    """Adapter boundary: agents/tools depend on this, never on a provider SDK."""

    name: str

    async def search_attractions(
        self, destination: str, interests: list[str], limit: int = 5
    ) -> list[Place]: ...

    async def search_restaurants(
        self, destination: str, preferences: list[str], limit: int = 4
    ) -> list[Place]: ...

    async def get_place_details(self, place_id: str) -> Place | None: ...

    async def get_weather(self, location: str, start_date: date, end_date: date) -> list[WeatherInfo]: ...

    async def search_route(self, origin: str, destination: str, mode: str) -> RouteEstimate: ...

    async def search_destination_info(
        self, destination: str, query: str | None = None
    ) -> list[DestinationInfo]: ...


def _match_score(tags: list[str], interests: list[str]) -> int:
    if not interests:
        return 0
    score = 0
    lowered_tags = [tag.lower() for tag in tags]
    for interest in interests:
        needle = interest.lower().strip()
        if not needle:
            continue
        if any(needle in tag or tag in needle for tag in lowered_tags):
            score += 1
    return score


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * radius * math.asin(min(1.0, math.sqrt(a)))


class MockTravelProvider:
    """Deterministic, offline provider backed by the synthetic fixture catalog."""

    name = "mock"

    def __init__(self, retrieved_at: datetime | None = None) -> None:
        self._retrieved_at = retrieved_at or datetime.now(timezone.utc)
        self._catalog = build_catalog(self._retrieved_at)
        self._by_id = {place.place_id: place for place in self._catalog}

    def _ranking(self, places: list[Place], interests: list[str]) -> list[Place]:
        return sorted(
            places,
            key=lambda place: (
                -_match_score(place.tags, interests),
                -(place.rating or 0.0),
                place.place_id,
            ),
        )

    async def search_attractions(
        self, destination: str, interests: list[str], limit: int = 5
    ) -> list[Place]:
        canonical = canonical_city(destination)
        places = [p for p in self._catalog if p.category == "attraction" and p.city == canonical]
        return self._ranking(places, interests)[: max(1, min(limit, 20))]

    async def search_restaurants(
        self, destination: str, preferences: list[str], limit: int = 4
    ) -> list[Place]:
        canonical = canonical_city(destination)
        places = [p for p in self._catalog if p.category == "restaurant" and p.city == canonical]
        return self._ranking(places, preferences)[: max(1, min(limit, 20))]

    async def get_place_details(self, place_id: str) -> Place | None:
        return self._by_id.get(place_id)

    async def get_weather(self, location: str, start_date: date, end_date: date) -> list[WeatherInfo]:
        canonical = canonical_city(location)
        if canonical.lower() not in {city.lower() for city in supported_cities()}:
            return []
        conditions = ["晴", "多云", "阴", "小雨", "晴间多云"]
        results: list[WeatherInfo] = []
        cursor = start_date
        while cursor <= end_date and len(results) < 31:
            digest = hashlib.sha256(f"{canonical}:{cursor.isoformat()}".encode("utf-8")).hexdigest()
            seed = int(digest[:8], 16) % 1000
            month = cursor.month
            base = 4 + 12 * math.sin((month - 4) / 12 * 2 * math.pi) + 12
            condition = conditions[seed % len(conditions)]
            results.append(
                WeatherInfo(
                    location=canonical,
                    date=cursor,
                    condition=condition,
                    min_temperature_c=round(base - 4, 1),
                    max_temperature_c=round(base + 3, 1),
                    precipitation_probability=seed % 80,
                    source_name=MOCK_WEATHER_SOURCE,
                    source_url=None,
                    retrieved_at=self._retrieved_at,
                    data_origin=DataOrigin.MOCK,
                    notes="Mock 生成数据，仅用于演示；不是真实天气预报。",
                )
            )
            cursor += timedelta(days=1)
        return results

    async def search_route(self, origin: str, destination: str, mode: str) -> RouteEstimate:
        origin_place = self._by_id.get(origin) or next(
            (p for p in self._catalog if p.name == origin), None
        )
        dest_place = self._by_id.get(destination) or next(
            (p for p in self._catalog if p.name == destination), None
        )
        if origin_place is None or dest_place is None:
            return RouteEstimate(
                origin_name=origin,
                destination_name=destination,
                mode=mode,
                available=False,
                notes="One or both places are not in the mock catalog; no route can be estimated.",
                source_name=MOCK_ROUTE_SOURCE,
                source_url=None,
                retrieved_at=self._retrieved_at,
                data_origin=DataOrigin.UNKNOWN,
            )
        if (
            origin_place.latitude is None
            or origin_place.longitude is None
            or dest_place.latitude is None
            or dest_place.longitude is None
        ):
            return RouteEstimate(
                origin_name=origin_place.name,
                destination_name=dest_place.name,
                mode=mode,
                available=False,
                notes="Coordinates are unavailable for one or both places.",
                source_name=MOCK_ROUTE_SOURCE,
                source_url=None,
                retrieved_at=self._retrieved_at,
                data_origin=DataOrigin.UNKNOWN,
            )
        distance = _haversine_km(
            origin_place.latitude,
            origin_place.longitude,
            dest_place.latitude,
            dest_place.longitude,
        )
        speeds = {"walking": 4.5, "transit": 18.0, "driving": 25.0}
        waits = {"walking": 0, "transit": 8, "driving": 5}
        speed = speeds.get(mode, 18.0)
        wait = waits.get(mode, 8)
        duration = max(1, int(round(distance / speed * 60 + wait)))
        fares = {"walking": Decimal("0"), "transit": Decimal("5"), "driving": Decimal("40")}
        fare = fares.get(mode)
        if fare is not None and origin_place.city != dest_place.city:
            fare = None
        return RouteEstimate(
            origin_name=origin_place.name,
            destination_name=dest_place.name,
            mode=mode,
            distance_km=Decimal(f"{distance:.1f}"),
            duration_minutes=duration,
            estimated_cost=fare,
            currency=MOCK_CURRENCY if fare is not None else None,
            available=True,
            notes="Straight-line mock estimate; not a real route or schedule.",
            source_name=MOCK_ROUTE_SOURCE,
            source_url=None,
            retrieved_at=self._retrieved_at,
            data_origin=DataOrigin.MOCK,
        )

    async def search_destination_info(
        self, destination: str, query: str | None = None
    ) -> list[DestinationInfo]:
        canonical = canonical_city(destination)
        if canonical.lower() not in {city.lower() for city in supported_cities()}:
            return []
        return [
            DestinationInfo(
                destination=canonical,
                query=query,
                summary=(
                    f"{canonical} 的 Mock 目的地资料：TripMate 演示目录中的景点和餐厅均为合成条目。"
                    "请在真实出行前用官方渠道核验开放时间、价格和交通。"
                ),
                source_name=MOCK_INFO_SOURCE,
                source_url=None,
                retrieved_at=self._retrieved_at,
                data_origin=DataOrigin.MOCK,
            )
        ]


def create_travel_provider(settings: Settings) -> TravelDataProvider:
    if settings.tool_provider == "mock":
        return MockTravelProvider()
    if settings.tool_provider == "live":
        from app.services.live_provider import LiveOpenDataProvider

        return LiveOpenDataProvider(settings)
    raise ConfigurationError(
        f"Unsupported TOOL_PROVIDER '{settings.tool_provider}'. Use 'mock' or 'live'; "
        "add a TravelDataProvider adapter to integrate another provider."
    )
