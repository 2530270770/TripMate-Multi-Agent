"""In-process event bus and repository-backed event sink for progress/SSE."""

from __future__ import annotations

import asyncio
from typing import Any

from app.models.execution import WorkflowEvent
from app.storage.repository import SQLiteTripRepository


class EventBus:
    """Publishes workflow events to bounded per-trip SSE subscriber queues.

    Events are persisted before publication. If a slow subscriber falls behind,
    its queue is collapsed to a replay marker; the SSE endpoint then catches up
    from SQLite instead of allowing unbounded in-memory growth or losing events.
    """

    def __init__(self, *, max_queue_size: int = 256) -> None:
        if max_queue_size < 1:
            raise ValueError("max_queue_size must be at least 1")
        self.max_queue_size = max_queue_size
        self._subscribers: dict[str, set[asyncio.Queue[WorkflowEvent | None]]] = {}

    def subscribe(self, trip_id: str) -> asyncio.Queue[WorkflowEvent | None]:
        queue: asyncio.Queue[WorkflowEvent | None] = asyncio.Queue(maxsize=self.max_queue_size)
        self._subscribers.setdefault(trip_id, set()).add(queue)
        return queue

    def unsubscribe(self, trip_id: str, queue: asyncio.Queue[WorkflowEvent | None]) -> None:
        subscribers = self._subscribers.get(trip_id)
        if subscribers is None:
            return
        subscribers.discard(queue)
        if not subscribers:
            self._subscribers.pop(trip_id, None)

    def publish(self, event: WorkflowEvent) -> None:
        for queue in list(self._subscribers.get(event.trip_id, ())):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                # None means "replay from the durable event log". Collapse the
                # backlog so a disconnected/slow client cannot consume unbounded RAM.
                while not queue.empty():
                    try:
                        queue.get_nowait()
                    except asyncio.QueueEmpty:  # pragma: no cover - defensive race guard
                        break
                queue.put_nowait(None)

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
