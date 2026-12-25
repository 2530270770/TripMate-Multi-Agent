"""Test/evaluation fault injection wrapper for travel data providers.

Used to verify timeout/retry classification and partial-failure behaviour
without any live dependency. Not used by default in the API/CLI.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from typing import Any, Callable

from app.models.travel import DestinationInfo, Place, RouteEstimate, WeatherInfo
from app.services.providers import TravelDataProvider


class FaultInjectingProvider:
    """Wrap a provider and raise configured failures for the first N calls per method."""

    def __init__(
        self,
        inner: TravelDataProvider,
        failures: dict[str, list[Exception]] | None = None,
        *,
        delay_seconds: float = 0.0,
    ) -> None:
        self._inner = inner
        self._failures: dict[str, list[Exception]] = {
            key: list(values) for key, values in (failures or {}).items()
        }
        self._delay = delay_seconds
        self.name = f"{getattr(inner, 'name', 'provider')}+faults"
        self.calls: dict[str, int] = defaultdict(int)

    async def _before(self, method: str) -> None:
        self.calls[method] += 1
        if self._delay:
            import asyncio

            await asyncio.sleep(self._delay)
        queue = self._failures.get(method)
        if queue:
            error = queue.pop(0)
            raise error

    async def search_attractions(self, destination: str, interests: list[str], limit: int = 5) -> list[Place]:
        await self._before("search_attractions")
        return await self._inner.search_attractions(destination, interests, limit)

    async def search_restaurants(
        self, destination: str, preferences: list[str], limit: int = 4
    ) -> list[Place]:
        await self._before("search_restaurants")
        return await self._inner.search_restaurants(destination, preferences, limit)

    async def get_place_details(self, place_id: str) -> Place | None:
        await self._before("get_place_details")
        return await self._inner.get_place_details(place_id)

    async def get_weather(self, location: str, start_date: date, end_date: date) -> list[WeatherInfo]:
        await self._before("get_weather")
        return await self._inner.get_weather(location, start_date, end_date)

    async def search_route(self, origin: str, destination: str, mode: str) -> RouteEstimate:
        await self._before("search_route")
        return await self._inner.search_route(origin, destination, mode)

    async def search_destination_info(
        self, destination: str, query: str | None = None
    ) -> list[DestinationInfo]:
        await self._before("search_destination_info")
        return await self._inner.search_destination_info(destination, query)


def make_failing_executor(provider: TravelDataProvider, failures: dict[str, list[Exception]], **kwargs: Any):
    """Convenience factory kept intentionally tiny for eval/test wiring."""
    return FaultInjectingProvider(provider, failures, **kwargs)
