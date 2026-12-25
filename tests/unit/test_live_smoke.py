from __future__ import annotations

from scripts.live_smoke import build_quality_summary, render_markdown


def test_live_smoke_quality_summary_reports_missing_fields_and_duplicates():
    city = {
        "destination": "Osaka",
        "attractions": [
            {
                "place_id": "osm:node:1",
                "source_name": "OpenStreetMap",
                "estimated_cost": None,
                "opening_hours": None,
                "latitude": 34.6,
                "longitude": 135.5,
            },
            {
                "place_id": "osm:node:2",
                "source_name": "OpenStreetMap",
                "estimated_cost": "600",
                "opening_hours": "09:00-17:00",
                "latitude": 34.7,
                "longitude": 135.5,
            },
        ],
        "restaurants": [
            {
                "place_id": "osm:node:1",
                "source_name": "OpenStreetMap",
                "estimated_cost": None,
                "opening_hours": None,
                "latitude": None,
                "longitude": None,
            }
        ],
        "weather": [{"source_name": "Open-Meteo"}],
        "destination_info": [{"source_name": "Wikipedia"}],
        "routes": [{"source_name": "OSRM", "available": True}],
    }

    summary = build_quality_summary([city])

    assert summary["place_count"] == 3
    assert summary["unique_place_count"] == 2
    assert summary["duplicate_place_count"] == 1
    assert summary["price_missing_count"] == 2
    assert summary["opening_hours_missing_count"] == 2
    assert summary["coordinates_missing_count"] == 1
    assert summary["destinations_with_weather"] == 1
    assert summary["routes_checked"] == 1
    assert summary["routes_available"] == 1
    assert summary["source_counts"] == {
        "OpenStreetMap": 3,
        "Open-Meteo": 1,
        "Wikipedia": 1,
        "OSRM": 1,
    }


def test_live_smoke_markdown_discloses_partial_results_without_fabrication():
    report = {
        "generated_at": "2026-12-25T00:00:00+00:00",
        "provider": "live",
        "status": "partial",
        "weather_date": "2026-12-26",
        "destinations": [{
            "destination": "Osaka",
            "attractions": [],
            "restaurants": [],
            "weather": [],
            "destination_info": [],
            "routes": [],
        }],
        "quality_summary": build_quality_summary([{
            "destination": "Osaka",
            "attractions": [],
            "restaurants": [],
            "weather": [],
            "destination_info": [],
            "routes": [],
        }]),
        "cache_stats": {},
        "errors": [],
        "warnings": ["Osaka: attractions returned no records."],
    }

    markdown = render_markdown(report)

    assert "Status: **partial**" in markdown
    assert "Osaka: attractions returned no records." in markdown
    assert "Missing prices, hours, ratings, and fares remain unknown" in markdown
    assert "Walking routes: 0 available / 0 checked" in markdown
