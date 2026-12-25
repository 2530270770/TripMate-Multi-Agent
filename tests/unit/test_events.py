from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Request

from app.api.routes import stream_events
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



@pytest.mark.asyncio
async def test_sse_replays_durable_events_after_subscriber_overflow():
    first = _event(1)
    second = _event(2)

    class ReplayRepository:
        def __init__(self):
            self.calls = 0

        def list_events(self, trip_id, *, after_id=None):
            self.calls += 1
            if self.calls == 1:
                assert after_id == 0
                return [first]
            assert after_id == 1
            return [second]

        def get_trip(self, trip_id):
            return SimpleNamespace(status=SimpleNamespace(is_resting=True))

    class OverflowMarkerBus(EventBus):
        def subscribe(self, trip_id):
            queue = super().subscribe(trip_id)
            queue.put_nowait(None)
            return queue

    repository = ReplayRepository()
    bus = OverflowMarkerBus()
    service = SimpleNamespace(
        repository=repository,
        event_bus=bus,
        require_trip=lambda trip_id: object(),
    )
    app = FastAPI()
    app.state.trip_service = service
    request = Request({"type": "http", "app": app})

    response = await stream_events(
        "trip-1",
        request,
        follow=True,
        after_id=0,
        last_event_id=None,
    )
    chunks = []
    async for chunk in response.body_iterator:
        chunks.append(chunk.decode() if isinstance(chunk, bytes) else chunk)
    body = "".join(chunks)

    assert "id: 1\\n" in body
    assert "id: 2\\n" in body
    assert '"event_id":2' in body
    assert repository.calls == 2
    assert bus.subscriber_count("trip-1") == 0
