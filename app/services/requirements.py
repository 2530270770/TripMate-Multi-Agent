"""Requirement draft merging and deterministic completeness checking."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, ValidationError

from app.models.travel import TravelPace, TravelRequest, TravelRequestDraft

REQUIRED_FIELDS: tuple[str, ...] = (
    "destinations",
    "start_date",
    "end_date",
    "travelers",
    "total_budget",
    "budget_basis",
)

FIELD_LABELS_ZH: dict[str, str] = {
    "destinations": "目的地",
    "start_date": "开始日期（YYYY-MM-DD）",
    "end_date": "结束日期（YYYY-MM-DD）",
    "travelers": "出行人数",
    "total_budget": "预算金额",
    "budget_basis": "预算口径（人均 per_person 或总预算 total）",
    "travel_pace": "出行节奏",
    "currency": "币种",
}


class RequirementCheck(BaseModel):
    """Deterministic outcome of validating a parsed draft."""

    request: TravelRequest | None = None
    missing_fields: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    question: str | None = None
    warnings: list[str] = Field(default_factory=list)

    @property
    def needs_clarification(self) -> bool:
        return self.request is None


def merge_drafts(base: TravelRequestDraft | None, incoming: TravelRequestDraft) -> TravelRequestDraft:
    """Merge non-null fields from `incoming` over `base`."""
    if base is None:
        return incoming
    merged = base.model_dump()
    for field, value in incoming.model_dump().items():
        if value is not None:
            merged[field] = value
    return TravelRequestDraft.model_validate(merged)


def draft_from_dict(data: dict[str, Any], base: TravelRequestDraft | None = None) -> TravelRequestDraft:
    """Merge arbitrary field updates (e.g. a clarification answer dict) into a draft."""
    allowed = set(TravelRequestDraft.model_fields)
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise ValueError(f"unknown request fields: {', '.join(unknown)}")
    incoming = TravelRequestDraft.model_validate(data)
    return merge_drafts(base, incoming)


def check_draft(draft: TravelRequestDraft) -> RequirementCheck:
    """Decide what is missing and validate the request without guessing critical values."""
    data = draft.model_dump()
    missing = [field for field in REQUIRED_FIELDS if data.get(field) in (None, "", [])]
    errors: list[str] = []
    warnings: list[str] = []

    if not missing:
        if data.get("travel_pace") is None:
            data["travel_pace"] = TravelPace.MODERATE.value
            warnings.append("未指定出行节奏，已按 moderate（适中）处理。")
        if data.get("currency") is None:
            data["currency"] = "CNY"
            warnings.append("未指定币种，已按 CNY 处理。")
        # Fill optional list fields with empty lists, keeping the rest conservative.
        for field in (
            "interests",
            "transport_preferences",
            "accommodation_preferences",
            "requirements",
        ):
            if data.get(field) is None:
                data[field] = []
        # Validate budget basis / dates before constructing; report friendly errors.
        if data.get("start_date") and data.get("end_date") and data["end_date"] < data["start_date"]:
            errors.append("结束日期不能早于开始日期。")
        if not errors:
            try:
                request = TravelRequest.model_validate(data)
                return RequirementCheck(
                    request=request,
                    missing_fields=[],
                    errors=[],
                    warnings=warnings,
                )
            except ValidationError as exc:
                for err in exc.errors():
                    location = ".".join(str(part) for part in err.get("loc", ())) or "request"
                    message = str(err.get("msg", "invalid value"))
                    errors.append(f"{location}: {message}")

    question_parts: list[str] = []
    if missing:
        labels = "、".join(FIELD_LABELS_ZH.get(field, field) for field in missing)
        question_parts.append(f"为了生成可行的行程，还需要补充以下信息：{labels}。")
    if errors:
        question_parts.append("发现以下问题需要修正：" + "；".join(errors))
    question_parts.append("请直接回复缺少的信息（例如：2026-05-01 出发，2026-05-05 返回，2 人，人均预算 8000 元）。")
    return RequirementCheck(
        request=None,
        missing_fields=missing,
        errors=errors,
        question="".join(question_parts),
        warnings=warnings,
    )


def apply_request_updates(base: TravelRequest, updates: dict[str, Any]) -> TravelRequest:
    """Apply a partial update onto the stored request, keeping untouched constraints intact."""
    allowed = set(TravelRequest.model_fields)
    unknown = sorted(set(updates) - allowed)
    if unknown:
        raise ValueError(f"unknown request fields: {', '.join(unknown)}")
    data = base.model_dump()
    data.update(updates)
    # Pydantic validates the merged result (cross-field rules included).
    return TravelRequest.model_validate(data)


def apply_user_edit(
    base: TravelRequest,
    *,
    updates: dict[str, Any] | None = None,
    replacement: TravelRequest | None = None,
    feedback: str | None = None,
) -> TravelRequest:
    """Merge a validated user edit into the stored request without dropping untouched constraints.

    - `updates`: partial field overrides merged onto `base` and re-validated.
    - `replacement`: an explicitly full request supplied by the user.
    - `feedback`: appended to `requirements` (deduplicated) for planner/replanning guidance.
    """
    if replacement is not None and updates:
        raise ValueError("provide either replacement or updates, not both")
    if replacement is not None:
        updated = replacement
    elif updates:
        updated = apply_request_updates(base, updates)
    else:
        updated = base
    text = (feedback or "").strip()
    if text:
        requirements = list(updated.requirements)
        if text not in requirements:
            requirements.append(text)
        updated = TravelRequest.model_validate({**updated.model_dump(), "requirements": requirements})
    if updated == base and not text:
        raise ValueError("no changes were requested")
    return updated
