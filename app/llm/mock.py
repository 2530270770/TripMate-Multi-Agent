"""Deterministic offline chat model used for local development, tests, and evaluation.

This is explicitly a MOCK provider: its outputs are deterministic and derived
from the structured context it receives (plus a small heuristic parser for
natural-language requirements). It never claims to be a real LLM.
"""

from __future__ import annotations

import json
from typing import Any, Sequence
from uuid import uuid4

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import ConfigDict, Field

from app.llm.heuristic import parse_request_heuristic
from app.llm.protocol import (
    TASK_PARSE,
    TASK_PLAN,
    TASK_RESEARCH,
    TASK_REVIEW,
    extract_input_payload,
    find_task_channel,
)
from app.models.itinerary import TravelPlan
from app.models.review import (
    IssueCategory,
    IssueSeverity,
    ReviewIssue,
    ReviewResult,
    SemanticReviewOutput,
)
from app.models.travel import ResearchBundle, TravelRequest
from app.services.planning import compose_plan_draft


def mock_semantic_review(request: TravelRequest, plan: TravelPlan) -> SemanticReviewOutput:
    """Rule-based stand-in for semantic LLM review (always labelled as mock)."""
    issues: list[ReviewIssue] = []
    lowered_tags = [tag.lower() for _, item in plan.all_items() for tag in item.place.tags]
    matched_interests: list[str] = []
    for interest in request.interests:
        needle = interest.lower().strip()
        if needle and any(needle in tag or tag in needle for tag in lowered_tags):
            matched_interests.append(interest)
    if request.interests:
        missing = [interest for interest in request.interests if interest not in matched_interests]
        if not matched_interests:
            issues.append(
                ReviewIssue(
                    severity=IssueSeverity.WARNING,
                    category=IssueCategory.PREFERENCE,
                    description=f"行程中没有覆盖任何明确兴趣：{'、'.join(request.interests)}。",
                    suggested_fix="在 research 中寻找与用户兴趣更匹配的候选地点并替换部分活动。",
                )
            )
        elif missing:
            issues.append(
                ReviewIssue(
                    severity=IssueSeverity.WARNING,
                    category=IssueCategory.PREFERENCE,
                    description=f"以下兴趣未在行程中找到匹配地点：{'、'.join(missing)}。",
                    suggested_fix="如候选数据允许，补充与缺失兴趣相关的活动。",
                )
            )
    for day in plan.daily_itineraries:
        if day.items and not any(item.cost_category.value == "food" for item in day.items):
            issues.append(
                ReviewIssue(
                    severity=IssueSeverity.WARNING,
                    category=IssueCategory.PREFERENCE,
                    description=f"{day.date.isoformat()} 没有安排任何用餐地点。",
                    affected_date=day.date,
                    suggested_fix="在该日加入 research 中的餐厅作为午餐或晚餐。",
                )
            )
    for requirement in request.requirements:
        issues.append(
            ReviewIssue(
                severity=IssueSeverity.INFO,
                category=IssueCategory.PREFERENCE,
                description=f"请人工确认特殊要求是否满足：{requirement}",
                suggested_fix="如不满足，请在反馈中说明期望的调整方式。",
            )
        )
    return SemanticReviewOutput(
        passed=True,
        issues=issues,
        summary=(
            f"语义审核（Mock）：兴趣覆盖 {len(matched_interests)}/{len(request.interests)}，"
            f"给出 {len(issues)} 条提示。"
        ),
    )


def _tool_names(tools: Any) -> list[str]:
    names: list[str] = []
    for tool in tools or []:
        if isinstance(tool, dict):
            name = tool.get("name")
            if not name and isinstance(tool.get("function"), dict):
                name = tool["function"].get("name")
        else:
            name = getattr(tool, "name", None)
        if name:
            names.append(str(name))
    return names


def _research_tool_calls(payload: dict[str, Any], tool_names: Sequence[str]) -> list[dict[str, Any]]:
    request_data = payload.get("original_constraints")
    if not isinstance(request_data, dict):
        return []
    try:
        request = TravelRequest.model_validate(request_data)
    except Exception:
        return []
    calls: list[dict[str, Any]] = []
    restaurant_branch = "search_restaurants" in tool_names
    attraction_branch = "search_attractions" in tool_names
    tip_keywords = "美食" if restaurant_branch else "景点" if attraction_branch else None
    for destination in request.destinations:
        if "search_attractions" in tool_names:
            calls.append(
                {
                    "name": "search_attractions",
                    "args": {"destination": destination, "interests": request.interests, "limit": 6},
                }
            )
        if "search_restaurants" in tool_names:
            calls.append(
                {
                    "name": "search_restaurants",
                    "args": {"destination": destination, "preferences": request.interests, "limit": 4},
                }
            )
        if "get_weather" in tool_names:
            calls.append(
                {
                    "name": "get_weather",
                    "args": {
                        "location": destination,
                        "start_date": request.start_date.isoformat(),
                        "end_date": request.end_date.isoformat(),
                    },
                }
            )
        if "search_destination_info" in tool_names:
            calls.append(
                {
                    "name": "search_destination_info",
                    "args": {"destination": destination, "query": "transport and practical tips"},
                }
            )
        if "maps_input_tips" in tool_names and tip_keywords:
            calls.append(
                {
                    "name": "maps_input_tips",
                    "args": {"keywords": tip_keywords, "city": destination},
                }
            )
        if "maps_weather" in tool_names:
            calls.append(
                {
                    "name": "maps_weather",
                    "args": {"city": destination},
                }
            )
    for call in calls:
        call["id"] = f"mock_call_{uuid4().hex[:12]}"
        call["type"] = "tool_call"
    return calls


class MockTravelChatModel(BaseChatModel):
    """Offline deterministic BaseChatModel used when LLM_PROVIDER=mock."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    model_name: str = Field(default="mock-travel")

    @property
    def _llm_type(self) -> str:
        return "mock-travel"

    def bind_tools(self, tools, *, tool_choice=None, **kwargs):  # type: ignore[override]
        return self.bind(tools=tools, tool_choice=tool_choice, **kwargs)

    def _respond(self, messages: list[BaseMessage], **kwargs: Any) -> ChatResult:
        system_text = "\n".join(
            str(message.content) for message in messages if isinstance(message, SystemMessage)
        )
        channel = find_task_channel(system_text)
        last_human = next(
            (message for message in reversed(messages) if isinstance(message, HumanMessage)), None
        )
        payload = extract_input_payload(str(last_human.content)) if last_human else {}

        message: AIMessage
        if channel == TASK_PARSE:
            task = payload.get("task") if isinstance(payload.get("task"), dict) else {}
            text = task.get("user_request") or payload.get("user_request") or ""
            draft = parse_request_heuristic(str(text))
            content = json.dumps(draft.model_dump(mode="json", exclude_none=True), ensure_ascii=False)
            message = AIMessage(content=content)
        elif channel == TASK_RESEARCH:
            if messages and isinstance(messages[-1], ToolMessage):
                message = AIMessage(content="调研工具调用已完成，数据已收集。")
            else:
                calls = _research_tool_calls(payload, _tool_names(kwargs.get("tools")))
                if calls:
                    message = AIMessage(content="", tool_calls=calls)
                else:
                    message = AIMessage(content="没有可调用的调研工具。")
        elif channel == TASK_PLAN:
            request = TravelRequest.model_validate(payload.get("original_constraints") or {})
            research = ResearchBundle.model_validate(payload.get("research") or {})
            feedback = [
                issue if isinstance(issue, ReviewIssue) else ReviewIssue.model_validate(issue)
                for issue in payload.get("reviewer_feedback") or []
            ]
            previous = None
            if payload.get("current_plan"):
                previous = TravelPlan.model_validate(payload["current_plan"])
            draft = compose_plan_draft(request, research, feedback=feedback, previous_plan=previous)
            content = json.dumps(draft.model_dump(mode="json"), ensure_ascii=False)
            message = AIMessage(content=content)
        elif channel == TASK_REVIEW:
            request = TravelRequest.model_validate(payload.get("original_constraints") or {})
            plan = TravelPlan.model_validate(payload.get("current_plan") or {})
            review = mock_semantic_review(request, plan)
            content = json.dumps(review.model_dump(mode="json"), ensure_ascii=False)
            message = AIMessage(content=content)
        else:
            message = AIMessage(content="TripMate mock LLM: no task channel was provided.")
        message.response_metadata = {**dict(message.response_metadata), "model_name": self.model_name}
        return ChatResult(generations=[ChatGeneration(message=message)])

    def _generate(self, messages, stop=None, run_manager=None, **kwargs: Any) -> ChatResult:
        return self._respond(list(messages), **kwargs)

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs: Any) -> ChatResult:
        return self._respond(list(messages), **kwargs)


__all__ = ["MockTravelChatModel", "mock_semantic_review"]
