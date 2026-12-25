"""Bounded structured context for an agent, with hard constraints preserved."""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.llm.protocol import dump_input_payload


class AgentContext(BaseModel):
    model_config = ConfigDict(extra="forbid")

    original_constraints: dict[str, Any] | None = None
    task: dict[str, Any] = Field(default_factory=dict)
    research: dict[str, Any] | None = None
    current_plan: dict[str, Any] | None = None
    reviewer_feedback: list[dict[str, Any]] = Field(default_factory=list)
    execution_summary: list[str] = Field(default_factory=list)
    extra: dict[str, Any] = Field(default_factory=dict)


def _json_size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, default=str))


def _halve_list_in(obj: dict[str, Any], key: str) -> bool:
    value = obj.get(key)
    if isinstance(value, list) and value:
        obj[key] = value[: len(value) // 2]
        return True
    return False


class ContextManager:
    """Stores separate context sections and renders a bounded JSON prompt payload.

    `original_constraints` and `task` are never truncated. When the overall
    payload is too large, research evidence, previous plan, execution summary,
    extra data, and feedback tails are shrunk first and marked as truncated.
    """

    def __init__(
        self,
        *,
        original_constraints: dict[str, Any] | None = None,
        max_chars: int = 24000,
    ) -> None:
        self.context = AgentContext()
        self.set_original_constraints(original_constraints)
        self.max_chars = max_chars
        self.truncated_sections: list[str] = []

    def set_original_constraints(self, constraints: Any) -> "ContextManager":
        if constraints is None:
            self.context.original_constraints = None
        elif hasattr(constraints, "model_dump"):
            self.context.original_constraints = constraints.model_dump(mode="json")
        else:
            self.context.original_constraints = dict(constraints)
        return self

    def set_task(self, task: dict[str, Any]) -> "ContextManager":
        self.context.task = dict(task)
        return self

    def set_research(self, research: Any) -> "ContextManager":
        if research is None:
            self.context.research = None
        elif hasattr(research, "model_dump"):
            self.context.research = research.model_dump(mode="json")
        else:
            self.context.research = dict(research)
        return self

    def set_plan(self, plan: Any) -> "ContextManager":
        if plan is None:
            self.context.current_plan = None
        elif hasattr(plan, "model_dump"):
            self.context.current_plan = plan.model_dump(mode="json")
        else:
            self.context.current_plan = dict(plan)
        return self

    def set_feedback(self, issues: list[Any] | None) -> "ContextManager":
        feedback: list[dict[str, Any]] = []
        for issue in issues or []:
            if hasattr(issue, "model_dump"):
                feedback.append(issue.model_dump(mode="json"))
            elif isinstance(issue, dict):
                feedback.append(issue)
        self.context.reviewer_feedback = feedback
        return self

    def add_execution_summary(self, line: str) -> "ContextManager":
        self.context.execution_summary.append(line)
        return self

    def set_execution_summary(self, lines: list[str]) -> "ContextManager":
        self.context.execution_summary = list(lines)
        return self

    def set_extra(self, key: str, value: Any) -> "ContextManager":
        self.context.extra[key] = value
        return self

    def _shrink_research(self, payload: dict[str, Any]) -> bool:
        research = payload.get("research")
        if not isinstance(research, dict):
            return False
        if not research:
            return False
        list_keys = [
            "attractions",
            "restaurants",
            "weather",
            "destination_info",
            "routes",
            "warnings",
        ]
        changed = False
        for key in list_keys:
            if _halve_list_in(research, key):
                changed = True
        if changed:
            research["_truncated"] = True
            self._mark("research")
            return True
        if research.get("_omitted") is not True:
            research.clear()
            research["_truncated"] = True
            research["_omitted"] = True
            self._mark("research")
            return True
        return False

    def _shrink_plan(self, payload: dict[str, Any]) -> bool:
        plan = payload.get("current_plan")
        if not isinstance(plan, dict) or not plan:
            return False
        days = plan.get("daily_itineraries")
        changed = False
        if isinstance(days, list) and days:
            for day in days:
                if isinstance(day, dict) and _halve_list_in(day, "items"):
                    changed = True
            if not changed:
                plan["daily_itineraries"] = days[: len(days) // 2]
                changed = len(plan.get("daily_itineraries") or []) < len(days) if False else True
        elif isinstance(plan.get("provenance"), list) and plan["provenance"]:
            plan["provenance"] = plan["provenance"][: len(plan["provenance"]) // 2]
            changed = True
        elif not plan.get("_truncated"):
            plan.clear()
            plan["_truncated"] = True
            return True
        if changed:
            plan["_truncated"] = True
            self._mark("current_plan")
        return changed

    def _mark(self, section: str) -> None:
        if section not in self.truncated_sections:
            self.truncated_sections.append(section)

    def build_payload(self) -> dict[str, Any]:
        """Return a JSON-serializable payload; constraints/task stay intact even past the limit."""
        payload = self.context.model_dump(mode="json")
        self.truncated_sections = []
        if _json_size(payload) <= self.max_chars:
            return payload

        if payload.get("extra"):
            payload["extra"] = {}
            self._mark("extra")
        if payload.get("execution_summary"):
            payload["execution_summary"] = payload["execution_summary"][-2:]
            if _json_size(payload) <= self.max_chars:
                return payload

        while _json_size(payload) > self.max_chars and self._shrink_research(payload):
            pass
        if _json_size(payload) <= self.max_chars:
            return payload

        while _json_size(payload) > self.max_chars and self._shrink_plan(payload):
            pass
        if _json_size(payload) <= self.max_chars:
            return payload

        if payload.get("reviewer_feedback"):
            while len(payload["reviewer_feedback"]) > 1 and _json_size(payload) > self.max_chars:
                payload["reviewer_feedback"] = payload["reviewer_feedback"][:-1]
                self._mark("reviewer_feedback")
        if payload.get("execution_summary"):
            payload["execution_summary"] = []
            self._mark("execution_summary")
        return payload

    def to_prompt_text(self) -> str:
        return dump_input_payload(self.build_payload())

    def snapshot(self) -> AgentContext:
        return AgentContext.model_validate(self.context.model_dump())
