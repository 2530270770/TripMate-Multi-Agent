"""In-process event bus and repository-backed event sink for progress/SSE."""

from __future__ import annotations

import asyncio
from typing import Any

from app.models.execution import WorkflowEvent
from app.storage.repository import SQLiteTripRepository


class EventBus:
    """Publishes workflow events to live SSE subscribers (per trip)."""

    def __init__(self) -> None:
        self._subscribers: dict[str, set[asyncio.Queue]] = {}

    def subscribe(self, trip_id: str) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue()
        self._subscribers.setdefault(trip_id, set()).add(queue)
        return queue

    def unsubscribe(self, trip_id: str, queue: asyncio.Queue) -> None:
        subscribers = self._subscribers.get(trip_id)
        if subscribers is None:
            return
        subscribers.discard(queue)
        if not subscribers:
            self._subscribers.pop(trip_id, None)

    def publish(self, event: WorkflowEvent) -> None:
        for queue in list(self._subscribers.get(event.trip_id, ())):
            queue.put_nowait(event)

    def subscriber_count(self, trip_id: str) -> int:
        return len(self._subscribers.get(trip_id, ()))


def make_event_sink(repository: SQLiteTripRepository, bus: EventBus):
    """Return a WorkflowDependencies-compatible event sink."""

    def sink(
        *,
        trip_id: str,
        type: str,
        message: str,
        data: dict[str, Any] | None = None,
        agent: str | None = None,
    ) -> None:
        event = WorkflowEvent(
            trip_id=trip_id,
            type=type,
            message=message,
            agent=agent,
            data=data or {},
        )
        saved = repository.append_event(event)
        bus.publish(saved)

    return sink
