"""CLI entry point for the experimental CrewAI workflow.

Usage:
    uv run python -m app.crewai_cli path/to/travel-request.json
"""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path
from typing import Any

from app.core.config import get_settings
from app.models.travel import TravelRequest
from app.crewai_workflow import run_crewai_trip


def _json_default(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if hasattr(value, "value"):
        return value.value
    raise TypeError(f"Cannot serialize {type(value).__name__}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run TripMate with CrewAI multi-agent orchestration.")
    parser.add_argument("request_file", type=Path, help="Path to a JSON file matching TravelRequest.")
    args = parser.parse_args()

    request = TravelRequest.model_validate_json(args.request_file.read_text(encoding="utf-8"))
    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    result = run_crewai_trip(request, settings)
    print(json.dumps(result, ensure_ascii=False, indent=2, default=_json_default))


if __name__ == "__main__":
    main()
