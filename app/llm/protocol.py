"""Task-channel protocol used by agents and the deterministic mock LLM.

The channel tag appears in the system prompt of every structured agent call.
Real LLMs can ignore it; the mock LLM uses it to pick deterministic behavior.
"""

from __future__ import annotations

import json
import re
from typing import Any

from app.core.exceptions import StructuredOutputError

TASK_PARSE = "parse_requirements"
TASK_RESEARCH = "research"
TASK_PLAN = "plan_itinerary"
TASK_REVIEW = "semantic_review"
TASK_CHANNELS = {TASK_PARSE, TASK_RESEARCH, TASK_PLAN, TASK_REVIEW}

_CHANNEL_RE = re.compile(r"TASK_CHANNEL\s*=\s*([A-Za-z_]+)")
_INPUT_MARKER = "INPUT_JSON:"


def channel_tag(channel: str) -> str:
    return f"TASK_CHANNEL={channel}"


def find_task_channel(text: str) -> str | None:
    match = _CHANNEL_RE.search(text or "")
    return match.group(1) if match else None


def dump_input_payload(payload: dict[str, Any]) -> str:
    """Serialization used in the human message; parsing is done by JSON decoder, not regex."""
    return f"{_INPUT_MARKER}\n{json.dumps(payload, ensure_ascii=False, default=str)}"


def extract_input_payload(text: str) -> dict[str, Any]:
    """Parse the JSON payload after the last INPUT_JSON marker."""
    if not text:
        return {}
    index = text.rfind(_INPUT_MARKER)
    if index < 0:
        return {}
    start = index + len(_INPUT_MARKER)
    while start < len(text) and text[start] in " \t\r\n":
        start += 1
    if start >= len(text) or text[start] != "{":
        return {}
    try:
        payload, _ = json.JSONDecoder().raw_decode(text[start:])
    except json.JSONDecodeError:
        return {}
    return payload if isinstance(payload, dict) else {}


def extract_json_object(text: str) -> dict[str, Any]:
    """Extract the first JSON object from a model response (tolerates code fences/prose)."""
    if not text or not text.strip():
        raise StructuredOutputError("Model returned an empty response where JSON was required.")
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    start = cleaned.find("{")
    if start < 0:
        raise StructuredOutputError("Model response did not contain a JSON object.")
    try:
        payload, _ = json.JSONDecoder().raw_decode(cleaned[start:])
    except json.JSONDecodeError as exc:
        raise StructuredOutputError(f"Model response is not valid JSON: {exc.msg}.") from exc
    if not isinstance(payload, dict):
        raise StructuredOutputError("Model response JSON must be an object.")
    return payload
