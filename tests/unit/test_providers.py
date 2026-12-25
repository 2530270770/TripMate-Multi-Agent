from __future__ import annotations

from datetime import date

from app.models.travel import DataOrigin
from app.services.providers import MockTravelProvider


async def test_mock_provider_returns_labelled_places():
    provider = MockTravelProvider()
    attractions = await provider.search_attractions("大阪", ["历史", "动漫"], limit=3)
    assert len(attractions) == 3
    assert all(place.city == "Osaka" for place in attractions)
    assert all(place.data_origin is DataOrigin.MOCK for place in attractions)
    assert all(place.source_name for place in attractions)
    assert all(place.source_url is None for place in attractions)
    # interest ranking puts matching tags first
    assert any({"历史", "动漫"} & set(place.tags) for place in attractions)


async def test_mock_provider_unknown_city_returns_empty():
    provider = MockTravelProvider()
    assert await provider.search_attractions("Atlantis", ["历史"], 3) == []
    assert await provider.search_restaurants("Atlantis", [], 3) == []
    assert await provider.get_weather("Atlantis", date(2026, 5, 1), date(2026, 5, 2)) == []
    info = await provider.search_destination_info("Atlantis")
    assert info == []


async def test_get_place_details():
    provider = MockTravelProvider()
    place = await provider.get_place_details("osaka_castle")
    assert place is not None and place.name == "大阪城"
    assert await provider.get_place_details("missing") is None


async def test_weather_covers_requested_range_and_is_mock():
    provider = MockTravelProvider()
    weather = await provider.get_weather("Kyoto", date(2026, 5, 1), date(2026, 5, 3))
    assert [item.date.isoformat() for item in weather] == ["2026-05-01", "2026-05-02", "2026-05-03"]
    assert all(item.location == "Kyoto" and item.data_origin is DataOrigin.MOCK for item in weather)
    assert all(item.source_name.startswith("TripMate mock weather") for item in weather)


async def test_route_estimate_and_unknown_route():
    provider = MockTravelProvider()
    route = await provider.search_route("osaka_castle", "dotonbori", "transit")
    assert route.available
    assert route.duration_minutes is not None and route.duration_minutes > 0
    assert route.distance_km is not None
    assert route.data_origin is DataOrigin.MOCK
    assert route.estimated_cost is not None
    missing = await provider.search_route("nowhere", "dotonbori", "walking")
    assert not missing.available
    assert missing.data_origin is DataOrigin.UNKNOWN
    assert missing.duration_minutes is None


async def test_destination_info_is_marked_mock():
    provider = MockTravelProvider()
    info = await provider.search_destination_info("Tokyo", "transport")
    assert len(info) == 1
    assert info[0].data_origin is DataOrigin.MOCK
    assert "mock" in info[0].source_name.lower()
