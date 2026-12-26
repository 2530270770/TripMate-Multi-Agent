"""Workflow dependencies and event emitter protocol."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from app.agents.planner import PlannerAgent
from app.agents.research import ResearchAgent
from app.agents.reviewer import ReviewerAgent
from app.agents.supervisor import SupervisorAgent
from app.core.config import Settings

# event_sink(trip_id=..., type=..., message=..., data=..., agent=...)
EventSink = Callable[..., None]


@dataclass
class WorkflowDependencies:
    settings: Settings
    supervisor: SupervisorAgent
    research: ResearchAgent
    planner: PlannerAgent
    reviewer: ReviewerAgent
    event_sink: EventSink | None = None
    hitl_enabled: bool = False
    require_confirmation: bool = False
    # Optional persistence hook (repository protocol implemented in M5)
    repository: Any | None = None
    # Optional long-term preference memory (UserMemoryService)
    memory: Any | None = None

    def emit(
        self,
        *,
        trip_id: str,
        type: str,
        message: str,
        data: dict[str, Any] | None = None,
        agent: str | None = None,
    ) -> None:
        if self.event_sink is None:
            return
        self.event_sink(
            trip_id=trip_id,
            type=type,
            message=message,
            data=data or {},
            agent=agent,
        )
