"""Explicit network-backed smoke test for TripMate live data providers.

Run:
    uv run python -m scripts.live_smoke
    uv run python -m scripts.live_smoke --destinations Singapore
    uv run python -m scripts.live_smoke --no-routes

This command contacts public services and is intentionally not part of pytest.
It never falls back to Mock data.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

from app.core.config import get_settings
from app.services.live_provider import LiveOpenDataProvider

DEFAULT_DESTINATIONS = ("Osaka", "Kyoto")
DEFAULT_OUTPUT_DIR = Path("eval/reports/live-smoke")


def _payload(record: Any) -> dict[str, Any]:
    return record.model_dump(mode="json")


def build_quality_summary(cities: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute transparent completeness metrics from returned provider records."""
    places = [
        item
        for city in cities
        for key in ("attractions", "restaurants")
        for item in city.get(key, [])
    ]
    ids = [str(item.get("place_id") or "") for item in places]
    unique_ids = {value for value in ids if value}
    total = len(places)

    def count_missing(predicate) -> int:
        return sum(predicate(item) for item in places)

    missing_price = count_missing(lambda item: item.get("estimated_cost") is None)
    missing_hours = count_missing(lambda item: not item.get("opening_hours"))
    missing_coordinates = count_missing(
        lambda item: item.get("latitude") is None or item.get("longitude") is None
    )
    route_records = [route for city in cities for route in city.get("routes", [])]
    routes_available = sum(bool(route.get("available")) for route in route_records)
    sources = Counter(
        str(record.get("source_name") or "unknown")
        for city in cities
        for key in ("attractions", "restaurants", "weather", "destination_info", "routes")
        for record in city.get(key, [])
    )
    return {
        "destination_count": len(cities),
        "destinations_with_attractions": sum(bool(city.get("attractions")) for city in cities),
        "destinations_with_restaurants": sum(bool(city.get("restaurants")) for city in cities),
        "destinations_with_weather": sum(bool(city.get("weather")) for city in cities),
        "destinations_with_destination_info": sum(bool(city.get("destination_info")) for city in cities),
        "place_count": total,
        "unique_place_count": len(unique_ids),
        "duplicate_place_count": total - len(unique_ids),
        "duplicate_place_rate": round((total - len(unique_ids)) / total, 4) if total else None,
        "price_missing_count": missing_price,
        "price_missing_rate": round(missing_price / total, 4) if total else None,
        "opening_hours_missing_count": missing_hours,
        "opening_hours_missing_rate": round(missing_hours / total, 4) if total else None,
        "coordinates_missing_count": missing_coordinates,
        "coordinates_missing_rate": round(missing_coordinates / total, 4) if total else None,
        "routes_checked": len(route_records),
        "routes_available": routes_available,
        "routes_unavailable": len(route_records) - routes_available,
        "source_counts": dict(sources),
    }


def render_markdown(report: dict[str, Any]) -> str:
    metrics = report["quality_summary"]
    lines = [
        "# TripMate Live Data Smoke Report",
        "",
        f"- Generated at: {report['generated_at']}",
        f"- Status: **{report['status']}**",
        f"- Provider: {report['provider']}",
        f"- Weather date: {report['weather_date']}",
        "",
        "## Destination coverage",
        "",
        "| Destination | Attractions | Restaurants | Weather | Destination info | Routes checked |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for city in report["destinations"]:
        lines.append(
            f"| {city['destination']} | {len(city['attractions'])} | "
            f"{len(city['restaurants'])} | {len(city['weather'])} | "
            f"{len(city['destination_info'])} | {len(city['routes'])} |"
        )
    lines.extend([
        "",
        "## Data completeness",
        "",
        f"- Places: {metrics['place_count']} total / {metrics['unique_place_count']} unique",
        f"- Missing price: {metrics['price_missing_count']} "
        f"({metrics['price_missing_rate'] if metrics['price_missing_rate'] is not None else 'n/a'})",
        f"- Missing opening hours: {metrics['opening_hours_missing_count']} "
        f"({metrics['opening_hours_missing_rate'] if metrics['opening_hours_missing_rate'] is not None else 'n/a'})",
        f"- Missing coordinates: {metrics['coordinates_missing_count']} "
        f"({metrics['coordinates_missing_rate'] if metrics['coordinates_missing_rate'] is not None else 'n/a'})",
        f"- Walking routes: {metrics['routes_available']} available / {metrics['routes_checked']} checked",
        "",
        "## Provider sources",
        "",
    ])
    for source, count in sorted(metrics["source_counts"].items()):
        lines.append(f"- {source}: {count}")
    lines.extend(["", "## Errors and warnings", ""])
    lines.extend(f"- ERROR: {item}" for item in report["errors"])
    lines.extend(f"- WARNING: {item}" for item in report["warnings"])
    if not report["errors"] and not report["warnings"]:
        lines.append("- None")
    lines.extend([
        "",
        "> This report measures availability and field completeness, not factual correctness. "
        "Missing prices, hours, ratings, and fares remain unknown; no values are synthesized.",
        "",
    ])
    return "\n".join(lines)


async def collect_live_data(
    destinations: list[str], *, check_routes: bool = True
) -> dict[str, Any]:
    settings = get_settings().model_copy(update={"tool_provider": "live"})
    weather_day = date.today() + timedelta(days=1)
    errors: list[str] = []
    warnings: list[str] = []
    city_results: list[dict[str, Any]] = []

    async with httpx.AsyncClient(
        timeout=httpx.Timeout(settings.live_http_timeout_seconds),
        follow_redirects=True,
    ) as client:
        provider = LiveOpenDataProvider(settings, http_client=client)
        for destination in destinations:
            city: dict[str, Any] = {
                "destination": destination,
                "attractions": [],
                "restaurants": [],
                "weather": [],
                "destination_info": [],
                "routes": [],
                "errors": [],
            }
            operations = (
                ("attractions", lambda: provider.search_attractions(destination, [], limit=8)),
                ("restaurants", lambda: provider.search_restaurants(destination, [], limit=6)),
                ("weather", lambda: provider.get_weather(destination, weather_day, weather_day)),
                ("destination_info", lambda: provider.search_destination_info(destination)),
            )
            for key, operation in operations:
                try:
                    records = await operation()
                    city[key] = [_payload(record) for record in records]
                    if not records:
                        warnings.append(f"{destination}: {key} returned no records.")
                except Exception as exc:
                    message = f"{destination} {key}: {type(exc).__name__}: {exc}"
                    city["errors"].append(message)
                    errors.append(message)

            if check_routes:
                candidates = city["attractions"]
                if len(candidates) >= 2:
                    try:
                        route = await provider.search_route(
                            candidates[0]["place_id"], candidates[1]["place_id"], "walking"
                        )
                        city["routes"] = [_payload(route)]
                        if not route.available:
                            warnings.append(
                                f"{destination}: walking route unavailable: {route.notes or 'unknown reason'}"
                            )
                    except Exception as exc:
                        message = f"{destination} route: {type(exc).__name__}: {exc}"
                        city["errors"].append(message)
                        errors.append(message)
                else:
                    warnings.append(
                        f"{destination}: route check skipped; fewer than two attractions were returned."
                    )
            city_results.append(city)
        cache_stats = provider.cache_stats

    categories = ("attractions", "restaurants", "weather", "destination_info")
    available = sum(bool(city[key]) for city in city_results for key in categories)
    expected = len(city_results) * len(categories)
    status = "passed" if expected and available == expected and not errors else (
        "partial" if available else "failed"
    )
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "provider": "live",
        "status": status,
        "weather_date": weather_day.isoformat(),
        "destinations": city_results,
        "quality_summary": build_quality_summary(city_results),
        "cache_stats": cache_stats,
        "errors": errors,
        "warnings": warnings,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Smoke-test live TripMate travel data sources.")
    parser.add_argument(
        "--destinations",
        default=",".join(DEFAULT_DESTINATIONS),
        help="Comma-separated city names (default: Osaka,Kyoto).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help="Directory for timestamped JSON and Markdown reports.",
    )
    parser.add_argument(
        "--no-routes",
        action="store_true",
        help="Skip optional walking-route checks to reduce external requests.",
    )
    return parser.parse_args()


async def async_main(args: argparse.Namespace) -> int:
    destinations = list(dict.fromkeys(
        value.strip() for value in args.destinations.split(",") if value.strip()
    ))
    if not destinations:
        print("At least one destination is required.", file=sys.stderr)
        return 2

    report = await collect_live_data(destinations, check_routes=not args.no_routes)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    json_path = args.output_dir / f"live-smoke-{stamp}.json"
    markdown_path = args.output_dir / f"live-smoke-{stamp}.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    markdown_path.write_text(render_markdown(report), encoding="utf-8")

    metrics = report["quality_summary"]
    print(f"Live provider smoke status: {report['status']}")
    print(f"Destinations: {', '.join(destinations)}")
    print(
        f"Places: {metrics['place_count']} total / {metrics['unique_place_count']} unique; "
        f"missing price={metrics['price_missing_count']}, "
        f"missing hours={metrics['opening_hours_missing_count']}, "
        f"missing coordinates={metrics['coordinates_missing_count']}"
    )
    print(f"JSON report: {json_path}")
    print(f"Markdown report: {markdown_path}")
    print(f"Errors: {len(report['errors'])}; warnings: {len(report['warnings'])}")
    return {"passed": 0, "failed": 1, "partial": 2}[report["status"]]


def main() -> int:
    return asyncio.run(async_main(parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
