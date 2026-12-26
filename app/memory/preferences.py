"""Deterministic conversion between TravelRequest fields and preference memories.

The LLM never decides what to remember: preference extraction is ordinary,
testable code over validated request fields plus explicit user feedback.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from pydantic import BaseModel, ConfigDict

from app.models.travel import BudgetBasis, TravelPace, TravelRequest

_PACE_LABELS = {
    TravelPace.RELAXED: "轻松",
    TravelPace.MODERATE: "适中",
    TravelPace.INTENSIVE: "紧凑",
}
_BASIS_LABELS = {
    BudgetBasis.PER_PERSON: "人均预算",
    BudgetBasis.TOTAL: "总预算",
}
_CONTENT_LIMIT = 500
_SPACE_RE = re.compile(r"\s+")


class MemoryDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    memory_type: str
    content: str


def clean_memory_text(value: str) -> str:
    return _SPACE_RE.sub(" ", value).strip()[:_CONTENT_LIMIT]


def memory_id_for(user_id: str, memory_type: str, content: str) -> str:
    """Stable ID so repeated trips upsert the same preference instead of duplicating it."""
    normalized = clean_memory_text(content).casefold()
    payload = f"{user_id}\n{memory_type}\n{normalized}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:32]


def _draft_explicit_fields(draft: Any) -> set[str] | None:
    """Fields explicitly supplied by the user (validated draft), otherwise unknown."""
    if draft is None:
        return None
    if hasattr(draft, "model_dump"):
        data = draft.model_dump(exclude_none=True)
    elif isinstance(draft, dict):
        data = {key: value for key, value in draft.items() if value is not None}
    else:
        return None
    return set(data)


def extract_preferences(
    request: TravelRequest,
    *,
    feedback: list[str] | None = None,
    draft: Any | None = None,
    max_items: int = 20,
) -> list[MemoryDraft]:
    """Derive durable preference statements from one completed trip request.

    ``draft`` (when available) is the pre-validation parse used to avoid
    remembering default values the user never expressed (for example the
    default ``moderate`` pace). Without a draft every populated field is used.
    """
    explicit = _draft_explicit_fields(draft)
    drafts: list[MemoryDraft] = []
    seen: set[tuple[str, str]] = set()

    def add(memory_type: str, content: str) -> None:
        cleaned = clean_memory_text(content)
        if not cleaned:
            return
        key = (memory_type, cleaned.casefold())
        if key in seen:
            return
        seen.add(key)
        drafts.append(MemoryDraft(memory_type=memory_type, content=cleaned))

    def is_explicit(field_name: str) -> bool:
        return explicit is None or field_name in explicit

    if is_explicit("travel_pace"):
        label = _PACE_LABELS.get(request.travel_pace, request.travel_pace.value)
        add("pace", f"用户偏好旅行节奏：{label}（{request.travel_pace.value}）")
    if request.origin:
        add("origin", f"用户常用出发地：{request.origin}")
    for interest in request.interests:
        add("interest", f"用户兴趣偏好：{interest}")
    for requirement in request.requirements:
        add("requirement", f"用户旅行要求：{requirement}")
    for preference in request.transport_preferences:
        add("transport", f"用户交通偏好：{preference}")
    for preference in request.accommodation_preferences:
        add("accommodation", f"用户住宿偏好：{preference}")
    basis_label = _BASIS_LABELS.get(request.budget_basis, request.budget_basis.value)
    if is_explicit("budget_basis") or is_explicit("currency"):
        add(
            "budget_style",
            f"用户预算口径偏好：{basis_label}（{request.budget_basis.value}），常用币种 {request.currency}",
        )
    for item in feedback or []:
        text = item.strip() if isinstance(item, str) else ""
        if text:
            add("feedback", f"用户对行程的反馈：{text}")
    return drafts[:max_items]


def build_recall_query(request: TravelRequest) -> str:
    """Build a semantic-search query describing the current trip's preference context."""
    parts = [f"目的地：{'、'.join(request.destinations)}"]
    if request.origin:
        parts.append(f"出发地：{request.origin}")
    if request.interests:
        parts.append(f"兴趣：{'、'.join(request.interests)}")
    label = _PACE_LABELS.get(request.travel_pace, request.travel_pace.value)
    parts.append(f"旅行节奏：{label}")
    if request.requirements:
        parts.append(f"要求：{'、'.join(request.requirements)}")
    if request.transport_preferences:
        parts.append(f"交通偏好：{'、'.join(request.transport_preferences)}")
    if request.accommodation_preferences:
        parts.append(f"住宿偏好：{'、'.join(request.accommodation_preferences)}")
    parts.append(f"预算口径：{_BASIS_LABELS.get(request.budget_basis, request.budget_basis.value)}")
    return "；".join(parts)


__all__ = [
    "MemoryDraft",
    "build_recall_query",
    "clean_memory_text",
    "extract_preferences",
    "memory_id_for",
]
