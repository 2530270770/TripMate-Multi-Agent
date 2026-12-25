from __future__ import annotations

import pytest

from app.models.execution import WorkflowEvent
from app.observability.events import EventBus


def _event(event_id: int) -> WorkflowEvent:
    return WorkflowEvent(
        event_id=event_id,
        trip_id="trip-1",
        type="progress",
        message=f"event {event_id}",
    )


def test_event_bus_bounds_slow_subscriber_queue_and_requests_replay():
    bus = EventBus(max_queue_size=2)
    queue = bus.subscribe("trip-1")

    bus.publish(_event(1))
    bus.publish(_event(2))
    bus.publish(_event(3))

    # Overflow collapses queued transient notifications to a durable-log replay marker.
    assert queue.qsize() == 1
    assert queue.get_nowait() is None
    assert queue.empty()

    bus.unsubscribe("trip-1", queue)
    assert bus.subscriber_count("trip-1") == 0


def test_event_bus_rejects_non_positive_queue_capacity():
    with pytest.raises(ValueError, match="at least 1"):
        EventBus(max_queue_size=0)
