"""Review / validation contracts."""

from __future__ import annotations

from datetime import date, datetime, timezone
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, model_validator


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class IssueSeverity(str, Enum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


class IssueCategory(str, Enum):
    SCHEDULE = "schedule"
    BUDGET = "budget"
    ROUTE = "route"
    PREFERENCE = "preference"
    DATA_QUALITY = "data_quality"
    OTHER = "other"


class ReviewIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    severity: IssueSeverity
    category: IssueCategory
    description: str = Field(min_length=1)
    affected_date: date | None = None
    affected_item: str | None = None
    suggested_fix: str | None = None

    def key(self) -> tuple[str, str, str, str | None, str | None]:
        return (
            self.severity.value,
            self.category.value,
            self.description,
            self.affected_date.isoformat() if self.affected_date else None,
            self.affected_item,
        )


class ReviewResult(BaseModel):
    """Structured review outcome. `passed` is always derived from error issues."""

    model_config = ConfigDict(extra="forbid")

    passed: bool = True
    issues: list[ReviewIssue] = Field(default_factory=list)
    summary: str = ""
    reviewer: str = "deterministic"
    model: str | None = None
    checked_at: datetime = Field(default_factory=utcnow)

    @model_validator(mode="after")
    def _derive_passed(self) -> "ReviewResult":
        self.passed = not any(issue.severity is IssueSeverity.ERROR for issue in self.issues)
        return self

    @property
    def errors(self) -> list[ReviewIssue]:
        return [issue for issue in self.issues if issue.severity is IssueSeverity.ERROR]

    @property
    def warnings(self) -> list[ReviewIssue]:
        return [issue for issue in self.issues if issue.severity is IssueSeverity.WARNING]


class SemanticReviewOutput(BaseModel):
    """Structured output requested from the semantic Reviewer model."""

    model_config = ConfigDict(extra="forbid")

    passed: bool = True
    issues: list[ReviewIssue] = Field(default_factory=list)
    summary: str = ""

    @model_validator(mode="after")
    def _derive_passed(self) -> "SemanticReviewOutput":
        self.passed = not any(issue.severity is IssueSeverity.ERROR for issue in self.issues)
        return self


def combine_reviews(results: list[ReviewResult], reviewer: str = "combined") -> ReviewResult:
    """Deterministically merge review results, de-duplicating identical issues."""
    issues: list[ReviewIssue] = []
    seen: set[tuple[str, str, str, str | None, str | None]] = set()
    for result in results:
        for issue in result.issues:
            key = issue.key()
            if key not in seen:
                seen.add(key)
                issues.append(issue)
    error_count = sum(1 for issue in issues if issue.severity is IssueSeverity.ERROR)
    warning_count = sum(1 for issue in issues if issue.severity is IssueSeverity.WARNING)
    summary = "; ".join(f"{item.reviewer}: {item.summary}" for item in results if item.summary)
    return ReviewResult(
        passed=error_count == 0,
        issues=issues,
        summary=summary or "No review results.",
        reviewer=reviewer,
        checked_at=utcnow(),
    )
