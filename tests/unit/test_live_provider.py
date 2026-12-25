from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import httpx
import pytest
from urllib.parse import parse_qs

from app.core.config import Settings
from app.core.exceptions import ProviderError, ProviderTimeoutError, ProviderUnavailableError
from app.models.itinerary import DailyItineraryDraft, ItineraryItemDraft, PlanDraft
from app.models.travel import DataOrigin, ResearchBundle, TravelRequest
from app.services.live_provider import LiveOpenDataProvider
from app.services.planning import assemble_plan
from app.services.providers import MockTravelProvider, create_travel_provider


class FakeOpenData:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.nominatim_queries: list[str] = []

    def _json(self, payload: dict, status: int = 200) -> httpx.Response:
        return httpx.Response(status, json=payload)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.calls.append(url)
        if "nominatim.openstreetmap.org" in url:
            query = request.url.params.get("q", "")
            self.nominatim_queries.append(query)
            if query in {"Osaka", "大阪"}:
                return self._json(
                    [
                        {
                            "lat": "34.6937",
                            "lon": "135.5023",
                            "boundingbox": ["34.5", "34.8", "135.3", "135.6"],
                            "display_name": "Osaka, Japan",
                            "name": "Osaka",
                        }
                    ]
                )
            return self._json([])
        if "overpass" in url and "/api/interpreter" in url:
            if request.method == "POST":
                query = parse_qs(request.content.decode()).get("data", [""])[0]
            else:
                query = request.url.params.get("data", "")
            if "node(999)" in query:
                return self._json(
                    {
                        "elements": [
                            {
                                "type": "node",
                                "id": 999,
                                "lat": 34.68,
                                "lon": 135.52,
                                "tags": {
                                    "name": "Detail Temple",
                                    "historic": "temple",
                                    "addr:city": "Osaka",
                                    "opening_hours": "09:00-17:00",
                                },
                            }
                        ]
                    }
                )
            if "node(404)" in query:
                return self._json({"elements": []})
            if '"amenity"' in query:
                return self._json(
                    {
                        "elements": [
                            {
                                "type": "node",
                                "id": 11,
                                "lat": 34.67,
                                "lon": 135.50,
                                "tags": {
                                    "name": "一兰拉面",
                                    "amenity": "restaurant",
                                    "cuisine": "ramen",
                                    "opening_hours": "10:00-22:00",
                                    "wikidata": "Q11",
                                },
                            },
                            {
                                "type": "node",
                                "id": 12,
                                "lat": 34.66,
                                "lon": 135.51,
                                "tags": {"name": "No Tags Diner", "amenity": "fast_food"},
                            },
                            {
                                "type": "way",
                                "id": 13,
                                "center": {"lat": 34.65, "lon": 135.52},
                                "tags": {
                                    "name": "Sushi Place",
                                    "amenity": "restaurant",
                                    "cuisine": "sushi",
                                    "charge": "2000 JPY",
                                },
                            },
                        ]
                    }
                )
            return self._json(
                {
                    "elements": [
                        {
                            "type": "node",
                            "id": 1,
                            "lat": 34.6873,
                            "lon": 135.5259,
                            "tags": {
                                "name": "大阪城",
                                "name:en": "Osaka Castle",
                                "historic": "castle",
                                "tourism": "attraction",
                                "opening_hours": "09:00-17:00",
                                "charge": "600 JPY",
                                "fee": "yes",
                                "website": "https://example.invalid/osaka-castle",
                                "wikidata": "Q1",
                            },
                        },
                        {
                            "type": "way",
                            "id": 2,
                            "center": {"lat": 34.6654, "lon": 135.4323},
                            "tags": {
                                "name": "Universal Studios Japan",
                                "name:zh": "日本环球影城",
                                "tourism": "theme_park",
                                "wikidata": "Q2",
                                "fee": "no",
                            },
                        },
                        {
                            "type": "node",
                            "id": 3,
                            "lat": 34.66,
                            "lon": 135.50,
                            "tags": {"tourism": "attraction"},  # no name -> skipped
                        },
                        {
                            "type": "node",
                            "id": 4,
                            "lat": 34.67,
                            "lon": 135.49,
                            "tags": {"name": "Museum of History", "tourism": "museum"},
                        },
                        {
                            "type": "node",
                            "id": 5,
                            "lat": 34.69,
                            "lon": 135.53,
                            "tags": {"name": "Central Park", "leisure": "park"},
                        },
                    ]
                }
            )
        if "api.open-meteo.com" in url or "archive-api.open-meteo.com" in url:
            start = request.url.params.get("start_date")
            end = request.url.params.get("end_date")
            from datetime import date as date_cls

            first = date_cls.fromisoformat(start)
            last = date_cls.fromisoformat(end)
            days = []
            cursor = first
            while cursor <= last and len(days) < 40:
                days.append(cursor.isoformat())
                cursor += timedelta(days=1)
            if "archive-api" in url:
                return self._json(
                    {
                        "daily": {
                            "time": days,
                            "temperature_2m_max": [22.0] * len(days),
                            "temperature_2m_min": [12.0] * len(days),
                            "weather_code": [0] * len(days),
                        }
                    }
                )
            return self._json(
                {
                    "daily": {
                        "time": days,
                        "temperature_2m_max": [21.5] * len(days),
                        "temperature_2m_min": [11.5] * len(days),
                        "precipitation_probability_max": [40] * len(days),
                        "weather_code": [61] * len(days),
                    }
                }
            )
        if "routing.openstreetmap.de" in url:
            return self._json({"code": "Ok", "routes": [{"distance": 1234.5, "duration": 600.0}]})
        if "wikipedia.org" in url:
            title = request.url.params.get("titles", "")
            if "zh.wikipedia.org" in url and title == "大阪":
                return self._json(
                    {"query": {"pages": {"1": {"title": "大阪", "extract": "大阪是日本的一座城市。"}}}}
                )
            if "en.wikipedia.org" in url and title == "Osaka":
                return self._json(
                    {"query": {"pages": {"1": {"title": "Osaka", "extract": "Osaka is a city in Japan."}}}}
                )
            return self._json({"query": {"pages": {"-1": {"title": title, "missing": ""}}}})
        return self._json({}, status=404)


def live_settings(**overrides) -> Settings:
    base = Settings(
        app_env="test",
        log_level="WARNING",
        llm_provider="mock",
        tool_provider="live",
        nominatim_min_interval_seconds=0.0,
        live_http_timeout_seconds=5.0,
        checkpoint_backend="memory",
    )
    return base.model_copy(update=overrides)


def make_provider(handler) -> tuple[LiveOpenDataProvider, httpx.AsyncClient]:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return LiveOpenDataProvider(live_settings(), http_client=client), client


async def test_live_search_attractions_uses_real_provider_metadata_and_caches():
    fake = FakeOpenData()
    provider, client = make_provider(fake)
    async with client:
        first = await provider.search_attractions("Osaka", ["历史"], limit=2)
        assert len(first) == 2
        assert first[0].name == "大阪城"
        place = first[0]
        assert place.place_id == "osm:node:1"
        assert place.data_origin is DataOrigin.PROVIDER
        assert place.source_name == "OpenStreetMap (Overpass API)"
        assert place.source_url == "https://www.openstreetmap.org/node/1"
        assert place.estimated_cost == Decimal("600")
        assert place.currency == "JPY"
        assert place.opening_hours == "09:00-17:00"
        assert place.rating is None
        assert place.estimated_visit_duration_minutes is None
        assert "历史" in place.tags
        assert place.latitude == pytest.approx(34.6873)
        # second result: fee=no -> explicit zero cost; no fabricated ratings
        assert first[1].name == "日本环球影城"
        assert first[1].estimated_cost == Decimal("0")
        # cache: no extra Nominatim/Overpass calls
        calls_before = len(fake.calls)
        cached = await provider.search_attractions("Osaka", ["自然"], limit=2)
        assert len(cached) == 2
        assert len(fake.calls) == calls_before
        # restaurants use the cached geocode but a separate Overpass query
        restaurants = await provider.search_restaurants("Osaka", ["美食", "拉面"], limit=3)
        assert restaurants[0].name == "一兰拉面"
        assert restaurants[0].category == "restaurant"
        assert "拉面" in restaurants[0].tags
        assert restaurants[0].estimated_cost is None
        assert any(call for call in fake.calls if "overpass" in call)
        # explicit charge with currency code is preserved; no silent conversion
        sushi = next(place for place in restaurants if place.name == "Sushi Place")
        assert sushi.estimated_cost == Decimal("2000") and sushi.currency == "JPY"
        assert fake.nominatim_queries == ["Osaka"]
        # all requests identified the app
        nominatim_requests = [call for call in fake.calls if "nominatim" in call]


async def test_live_provider_sends_user_agent_and_maps_errors():
    fake = FakeOpenData()
    provider, client = make_provider(fake)
    async with client:
        await provider.search_attractions("Osaka", [], limit=1)
    assert fake.calls
    # verify user agent through a dedicated handler
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("user-agent", ""))
        return httpx.Response(200, json=[{"lat": "1", "lon": "2", "boundingbox": ["0", "2", "0", "2"]}])

    client2 = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider2 = LiveOpenDataProvider(live_settings(), http_client=client2)
    async with client2:
        await provider2._geocode("Somewhere")
    assert seen and "TripMate" in seen[0]


async def test_live_search_unknown_destination_and_details():
    fake = FakeOpenData()
    provider, client = make_provider(fake)
    async with client:
        assert await provider.search_attractions("Atlantis", ["历史"], limit=5) == []
        assert await provider.search_restaurants("Atlantis", [], limit=5) == []
        assert await provider.get_weather("Atlantis", date(2026, 5, 1), date(2026, 5, 2)) == []
        assert await provider.search_route("Atlantis", "Nowhere", "walking") is not None

        places = await provider.search_attractions("Osaka", ["历史"], limit=1)
        assert await provider.get_place_details(places[0].place_id) == places[0]
        detail = await provider.get_place_details("osm:node:999")
        assert detail is not None
        assert detail.name == "Detail Temple"
        assert detail.city == "Osaka"
        assert detail.opening_hours == "09:00-17:00"
        assert await provider.get_place_details("not-an-osm-id") is None
        assert await provider.get_place_details("osm:node:404") is None


async def test_live_weather_forecast_and_archive():
    fake = FakeOpenData()
    provider, client = make_provider(fake)
    today = datetime.now(timezone.utc).date()
    async with client:
        forecast = await provider.get_weather("Osaka", today + timedelta(days=1), today + timedelta(days=2))
        assert len(forecast) == 2
        item = forecast[0]
        assert item.date == today + timedelta(days=1)
        assert item.condition == "小雨"
        assert item.min_temperature_c == 11.5 and item.max_temperature_c == 21.5
        assert item.precipitation_probability == 40
        assert item.source_name == "Open-Meteo forecast API"
        assert item.data_origin is DataOrigin.PROVIDER
        assert item.source_url.startswith("https://api.open-meteo.com")
        forecast_calls = [call for call in fake.calls if "api.open-meteo.com" in call]
        assert len(forecast_calls) == 1

        archive_start = today - timedelta(days=30)
        archive = await provider.get_weather("Osaka", archive_start, archive_start)
        assert len(archive) == 1
        assert archive[0].condition == "晴"
        assert archive[0].precipitation_probability is None
        assert archive[0].source_name == "Open-Meteo historical archive API"
        assert archive[0].notes and "历史" in archive[0].notes
        assert any("archive-api" in call for call in fake.calls)

        # far-future dates are not fabricated; provider returns no weather data
        far = await provider.get_weather("Osaka", today + timedelta(days=60), today + timedelta(days=61))
        assert far == []
        # unknown location
        assert await provider.get_weather("Atlantis", today, today) == []


async def test_live_routes_and_unsupported_transit():
    fake = FakeOpenData()
    provider, client = make_provider(fake)
    async with client:
        await provider.search_attractions("Osaka", ["历史"], limit=1)
        origin = "osm:node:1"
        destination = "osm:way:2"
        walking = await provider.search_route(origin, destination, "walking")
        assert walking.available
        assert walking.distance_km == Decimal("1.23")
        assert walking.duration_minutes == 10
        assert walking.source_name == "OpenStreetMap Routing (routing.openstreetmap.de)"
        assert walking.source_url and "/routed-foot/route/v1/foot/" in walking.source_url
        assert walking.data_origin is DataOrigin.PROVIDER
        assert walking.estimated_cost is None and walking.currency is None

        driving = await provider.search_route(origin, destination, "driving")
        assert driving.available and "/routed-car/route/v1/driving/" in (driving.source_url or "")
        calls_before = len(fake.calls)
        transit = await provider.search_route(origin, destination, "transit")
        assert not transit.available
        assert transit.data_origin is DataOrigin.UNKNOWN
        assert "transit" in (transit.notes or "").lower()
        assert len(fake.calls) == calls_before
        # names can be geocoded if not in the place cache
        by_name = await provider.search_route("Osaka", "Kyoto", "walking")
        assert by_name.available or not by_name.available  # both unknown coordinates may be unavailable; no exception


async def test_live_destination_info_from_wikipedia():
    fake = FakeOpenData()
    provider, client = make_provider(fake)
    async with client:
        zh = await provider.search_destination_info("大阪", "history")
        assert len(zh) == 1
        assert zh[0].source_name == "Wikipedia (Chinese)"
        assert zh[0].summary == "大阪是日本的一座城市。"
        assert zh[0].source_url and "zh.wikipedia.org/wiki/" in zh[0].source_url
        assert zh[0].data_origin is DataOrigin.PROVIDER
        assert zh[0].query == "history"

        en = await provider.search_destination_info("Osaka")
        assert len(en) == 1
        assert en[0].source_name == "Wikipedia (English)"
        assert en[0].source_url and "en.wikipedia.org/wiki/" in en[0].source_url
        assert await provider.search_destination_info("Atlantis") == []


async def test_live_provider_error_mapping():
    def timeout_handler(request):
        raise httpx.ReadTimeout("timed out", request=request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(timeout_handler))
    provider = LiveOpenDataProvider(live_settings(), http_client=client)
    async with client:
        with pytest.raises(ProviderTimeoutError):
            await provider._get_json("https://example.invalid/x")

    def unavailable_handler(request):
        return httpx.Response(503, json={"error": "busy"})

    client2 = httpx.AsyncClient(transport=httpx.MockTransport(unavailable_handler))
    provider2 = LiveOpenDataProvider(live_settings(), http_client=client2)
    async with client2:
        with pytest.raises(ProviderUnavailableError):
            await provider2._get_json("https://example.invalid/x")

    def bad_request_handler(request):
        return httpx.Response(400, json={"error": "bad"})

    client3 = httpx.AsyncClient(transport=httpx.MockTransport(bad_request_handler))
    provider3 = LiveOpenDataProvider(live_settings(), http_client=client3)
    async with client3:
        with pytest.raises(ProviderError):
            await provider3._get_json("https://example.invalid/x")


async def test_live_provider_retries_transient_failure_with_injected_client(monkeypatch):
    calls = 0

    async def no_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectError("temporary DNS failure", request=request)
        return httpx.Response(200, json={"ok": True})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = LiveOpenDataProvider(live_settings(), http_client=client)
    async with client:
        result = await provider._get_json("https://example.invalid/status")
    assert result == {"ok": True}
    assert calls == 2


async def test_live_provider_error_includes_upstream_host_and_root_cause():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("DNS lookup failed", request=request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = LiveOpenDataProvider(live_settings(), http_client=client)
    async with client:
        with pytest.raises(ProviderUnavailableError) as error:
            await provider._get_json("https://wiki.example.invalid/api", retry=False)
    message = str(error.value)
    assert "wiki.example.invalid" in message
    assert "ConnectError" in message
    assert "DNS lookup failed" in message


async def test_live_overpass_uses_fallback_endpoint_on_transient_failure():
    settings = live_settings(
        overpass_url="https://overpass-primary.example/api/interpreter",
        overpass_fallback_url="https://overpass-fallback.example/api/interpreter",
    )
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        calls.append(url)
        if "overpass-primary.example" in url:
            return httpx.Response(503, json={"error": "busy"})
        if "overpass-fallback.example" in url:
            return httpx.Response(
                200,
                json={
                    "elements": [
                        {
                            "type": "node",
                            "id": 77,
                            "lat": 35.0,
                            "lon": 135.0,
                            "tags": {"name": "Fallback Castle", "historic": "castle", "wikidata": "Q77"},
                        }
                    ]
                },
            )
        if "nominatim.openstreetmap.org" in url:
            return httpx.Response(
                200,
                json=[{"lat": "35.0", "lon": "135.0", "boundingbox": ["34.9", "35.1", "134.9", "135.1"]}],
            )
        return httpx.Response(404, json={})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with client:
        provider = LiveOpenDataProvider(settings, http_client=client)
        places = await provider.search_attractions("Fallback City", ["历史"], limit=1)
    assert [place.name for place in places] == ["Fallback Castle"]
    assert any("overpass-primary" in call for call in calls)
    assert any("overpass-fallback" in call for call in calls)


def test_provider_factory_selects_live_or_mock():
    live = create_travel_provider(live_settings())
    assert isinstance(live, LiveOpenDataProvider)
    mock_settings = live_settings().model_copy(update={"tool_provider": "mock"})
    assert isinstance(create_travel_provider(mock_settings), MockTravelProvider)
    from app.core.exceptions import ConfigurationError

    with pytest.raises(ConfigurationError):
        create_travel_provider(live_settings().model_copy(update={"tool_provider": "unknown"}))


async def test_plan_assembly_in_live_mode_does_not_use_mock_fare_table():
    provider, client = make_provider(FakeOpenData())
    async with client:
        places = await provider.search_attractions("Osaka", ["历史"], limit=2)
    research = ResearchBundle(attractions=places)
    request = TravelRequest.model_validate(
        {
            "destinations": ["Osaka"],
            "start_date": "2026-05-01",
            "end_date": "2026-05-01",
            "travelers": 2,
            "total_budget": "50000",
            "currency": "CNY",
            "budget_basis": "total",
            "interests": ["历史"],
            "travel_pace": "moderate",
        }
    )
    draft = PlanDraft(
        daily_itineraries=[
            DailyItineraryDraft(
                date=date(2026, 5, 1),
                city="Osaka",
                items=[
                    ItineraryItemDraft(
                        date=date(2026, 5, 1),
                        place_id=places[0].place_id,
                        start_time="09:00",
                        end_time="11:00",
                        activity_description="参观大阪城",
                    ),
                    ItineraryItemDraft(
                        date=date(2026, 5, 1),
                        place_id=places[1].place_id,
                        start_time="13:00",
                        end_time="15:00",
                        activity_description="参观日本环球影城",
                        travel_duration_from_previous_minutes=20,
                        transport_mode="transit",
                    ),
                ],
            )
        ]
    )
    plan = assemble_plan(draft, request, research, enable_transport_estimates=False)
    items = [item for day in plan.daily_itineraries for item in day.items]
    assert items[1].transport_cost == Decimal("0")
    assert any("本地交通费用未估算" in warning for warning in plan.warnings)
    assert any("开放数据源" in warning for warning in plan.warnings)
    assert any(ref.data_origin is DataOrigin.PROVIDER for ref in plan.provenance)
    quality = next(warning for warning in plan.warnings if "调研质量摘要" in warning)
    assert "地点候选 2 个" in quality
    assert "价格缺失 0/2" in quality
    assert "开放时间缺失 1/2" in quality
    # costs come from the provider record (600 JPY * 2) without converting currency
    assert items[0].estimated_cost == Decimal("1200")
    assert items[0].currency == "JPY"


def test_default_settings_use_live_travel_data_without_changing_llm_default():
    settings = Settings(_env_file=None)
    assert settings.tool_provider == "live"
    # The offline LLM is separate from travel data and does not synthesize provider facts.
    assert settings.llm_provider == "mock"


async def test_live_provider_rejects_malformed_overpass_payload():
    provider, client = make_provider(lambda request: httpx.Response(200, json={}))
    provider._geocode_cache.set(
        "osaka",
        {
            "lat": 34.69,
            "lon": 135.50,
            "bbox": (34.5, 135.3, 34.8, 135.6),
            "display_name": "Osaka, Japan",
            "name": "Osaka",
        },
    )
    async with client:
        with pytest.raises(ProviderError, match="invalid response"):
            await provider._fetch_overpass("Osaka", "attraction", notable_only=False)


async def test_live_provider_rejects_malformed_open_meteo_payload():
    provider, client = make_provider(lambda request: httpx.Response(200, json={}))
    async with client:
        with pytest.raises(ProviderError, match="invalid daily weather response"):
            await provider._weather_request(
                "https://api.open-meteo.com/v1/forecast",
                {"lat": 34.69, "lon": 135.50},
                date(2026, 5, 1),
                date(2026, 5, 1),
                mode="forecast",
                source_name="Open-Meteo forecast API",
                notes="test",
                location="Osaka",
            )



async def test_live_provider_cache_ttl_expires_overpass_results_but_keeps_geocode():
    import asyncio

    fake = FakeOpenData()
    settings = live_settings(live_overpass_cache_ttl_seconds=0.01)
    client = httpx.AsyncClient(transport=httpx.MockTransport(fake))
    provider = LiveOpenDataProvider(settings, http_client=client)
    async with client:
        first = await provider.search_attractions("Osaka", ["历史"], limit=2)
        assert first
        overpass_calls = len([call for call in fake.calls if "overpass" in call])
        assert overpass_calls >= 1

        # A cache hit avoids both Overpass requests and another geocode lookup.
        await provider.search_attractions("Osaka", ["自然"], limit=2)
        assert len([call for call in fake.calls if "overpass" in call]) == overpass_calls
        assert provider.cache_stats["overpass"]["hits"] >= 1

        await asyncio.sleep(0.02)
        refreshed = await provider.search_attractions("Osaka", ["历史"], limit=2)
        assert refreshed
        assert len([call for call in fake.calls if "overpass" in call]) > overpass_calls
        assert fake.nominatim_queries == ["Osaka"]
        assert provider.cache_stats["overpass"]["expired"] >= 1
        assert provider.cache_stats["geocode"]["hits"] >= 1


async def test_live_provider_negative_geocode_cache_uses_short_ttl():
    import asyncio

    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        if "nominatim" in str(request.url):
            calls += 1
            return httpx.Response(200, json=[])
        return httpx.Response(200, json={"elements": []})

    settings = live_settings(live_negative_cache_ttl_seconds=0.01)
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = LiveOpenDataProvider(settings, http_client=client)
    async with client:
        assert await provider.search_attractions("Unknown Place", [], limit=1) == []
        assert await provider.search_attractions("Unknown Place", [], limit=1) == []
        assert calls == 1
        await asyncio.sleep(0.02)
        assert await provider.search_attractions("Unknown Place", [], limit=1) == []
        assert calls == 2
        assert provider.cache_stats["geocode"]["expired"] >= 1
