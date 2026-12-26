"""Thin HTTP client and pure parsing helpers for the Streamlit demo UI."""

from __future__ import annotations

import json
import re
from typing import Any, Iterator

import httpx

DEFAULT_API_BASE = "http://127.0.0.1:8000"
_DEFAULT_TIMEOUT = httpx.Timeout(300.0, connect=10.0)


class TripMateAPIError(Exception):
    """Safe, user-facing API error."""


def _base(base_url: str) -> str:
    return base_url.rstrip("/")


def _handle(response: httpx.Response) -> Any:
    if response.status_code >= 400:
        message = f"HTTP {response.status_code}"
        try:
            data = response.json()
            error = data.get("error") if isinstance(data, dict) else None
            if isinstance(error, dict):
                message = str(error.get("message") or message)
        except Exception:
            pass
        raise TripMateAPIError(f"API 错误（{response.status_code}）：{message}")
    if not response.content:
        return None
    try:
        return response.json()
    except ValueError as exc:
        raise TripMateAPIError("API 返回了无法解析的响应。") from exc


def create_trip(
    base_url: str, payload: dict[str, Any], *, background: bool = False
) -> dict[str, Any]:
    params = {"background": "true"} if background else None
    with httpx.Client(timeout=_DEFAULT_TIMEOUT) as client:
        response = client.post(
            f"{_base(base_url)}/api/trips", json=payload, params=params
        )
    return _handle(response)


def get_trip(base_url: str, trip_id: str) -> dict[str, Any]:
    with httpx.Client(timeout=_DEFAULT_TIMEOUT) as client:
        response = client.get(f"{_base(base_url)}/api/trips/{trip_id}")
    return _handle(response)


def patch_trip(base_url: str, trip_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    with httpx.Client(timeout=_DEFAULT_TIMEOUT) as client:
        response = client.patch(f"{_base(base_url)}/api/trips/{trip_id}", json=payload)
    return _handle(response)


def resume_trip(base_url: str, trip_id: str, answer: Any) -> dict[str, Any]:
    with httpx.Client(timeout=_DEFAULT_TIMEOUT) as client:
        response = client.post(
            f"{_base(base_url)}/api/trips/{trip_id}/resume", json={"answer": answer}
        )
    return _handle(response)


def fetch_versions(base_url: str, trip_id: str) -> list[dict[str, Any]]:
    with httpx.Client(timeout=_DEFAULT_TIMEOUT) as client:
        response = client.get(f"{_base(base_url)}/api/trips/{trip_id}/versions")
    data = _handle(response)
    return data or []


def fetch_events(base_url: str, trip_id: str) -> list[dict[str, Any]]:
    """Replay persisted SSE events (follow=false) and return parsed event payloads."""
    with httpx.Client(timeout=_DEFAULT_TIMEOUT) as client:
        response = client.get(
            f"{_base(base_url)}/api/trips/{trip_id}/events", params={"follow": "false"}
        )
    if response.status_code >= 400:
        _handle(response)
    return parse_sse_events(response.text)


def stream_trip_events(
    base_url: str, trip_id: str, *, last_event_id: int | None = None
) -> Iterator[dict[str, Any]]:
    """Yield live SSE events while the API keeps the trip's workflow active."""
    headers = {"Last-Event-ID": str(last_event_id)} if last_event_id is not None else {}
    timeout = httpx.Timeout(35.0, connect=10.0, write=10.0, pool=10.0)
    with httpx.Client(timeout=timeout) as client:
        with client.stream(
            "GET",
            f"{_base(base_url)}/api/trips/{trip_id}/events",
            params={"follow": "true"},
            headers=headers,
        ) as response:
            if response.status_code >= 400:
                response.read()
                _handle(response)
            event_name: str | None = None
            event_id: str | None = None
            data_lines: list[str] = []
            for line in response.iter_lines():
                if line == "":
                    if data_lines:
                        try:
                            payload = json.loads("\\n".join(data_lines))
                        except json.JSONDecodeError:
                            payload = None
                        if isinstance(payload, dict):
                            if event_name:
                                payload.setdefault("_event", event_name)
                            if event_id:
                                payload.setdefault("_sse_id", event_id)
                            yield payload
                    event_name = None
                    event_id = None
                    data_lines = []
                    continue
                if line.startswith(":"):
                    continue
                field, separator, value = line.partition(":")
                if not separator:
                    value = ""
                elif value.startswith(" "):
                    value = value[1:]
                if field == "event":
                    event_name = value
                elif field == "id":
                    event_id = value
                elif field == "data":
                    data_lines.append(value)


def parse_sse_events(text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for block in re.split(r"\r?\n\r?\n", (text or "").strip()):
        data_lines: list[str] = []
        event_name: str | None = None
        for line in block.splitlines():
            if line.startswith("event:"):
                event_name = line[len("event:") :].strip()
            elif line.startswith("data:"):
                data_lines.append(line[len("data:") :].lstrip())
        if not data_lines:
            continue
        try:
            payload = json.loads("\n".join(data_lines))
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            if event_name:
                payload.setdefault("_event", event_name)
            events.append(payload)
    return events


def split_list(text: str) -> list[str]:
    """Split user-entered comma/Chinese-comma/newline separated values, preserving order."""
    if not text:
        return []
    parts = re.split(r"[,，、;\n\r]+", text)
    return list(dict.fromkeys(part.strip() for part in parts if part.strip()))
