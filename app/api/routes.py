"""FastAPI routes for trip planning, retrieval, edits, resume, versions, and SSE events."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, BackgroundTasks, Header, Query, Request
from fastapi.responses import StreamingResponse

from app.api.schemas import TripCreatePayload, TripPatchPayload, TripResumePayload
from app.models.execution import WorkflowEvent
from app.models.trip import TripRecord, TripVersionRecord
from app.services.trip_service import TripService

router = APIRouter(prefix="/api/trips", tags=["trips"])


def _service(request: Request) -> TripService:
    return request.app.state.trip_service


def _sse(event: WorkflowEvent) -> str:
    event_id = f"id: {event.event_id}\n" if event.event_id is not None else ""
    return f"{event_id}event: {event.type}\ndata: {event.model_dump_json()}\n\n"


@router.post("", response_model=TripRecord, status_code=201)
async def create_trip(
    payload: TripCreatePayload,
    request: Request,
    background_tasks: BackgroundTasks,
    background: bool = Query(default=False, description="Return immediately and execute the workflow in the background"),
) -> TripRecord:
    """Create a trip; optionally return immediately while the workflow runs in the background."""
    service = _service(request)
    if background:
        record = service.prepare_trip(
            query=payload.query,
            request=payload.request,
            user_id=payload.user_id,
        )
        background_tasks.add_task(
            service.execute_trip_background,
            record.trip_id,
            query=payload.query,
            require_confirmation=payload.require_confirmation,
        )
        return record
    return await service.create_trip(
        query=payload.query,
        request=payload.request,
        user_id=payload.user_id,
        require_confirmation=payload.require_confirmation,
    )


@router.get("/{trip_id}", response_model=TripRecord)
async def get_trip(trip_id: str, request: Request) -> TripRecord:
    service = _service(request)
    return service.require_trip(trip_id)


@router.patch("/{trip_id}", response_model=TripRecord)
async def update_trip(trip_id: str, payload: TripPatchPayload, request: Request) -> TripRecord:
    """Update constraints (partial updates merged onto the stored request) or request replanning."""
    service = _service(request)
    return await service.update_trip(
        trip_id,
        updates=payload.updates,
        replacement=payload.request,
        feedback=payload.feedback,
        require_confirmation=payload.require_confirmation,
    )


@router.post("/{trip_id}/resume", response_model=TripRecord)
async def resume_trip(trip_id: str, payload: TripResumePayload, request: Request) -> TripRecord:
    """Resume a workflow paused for clarification or confirmation."""
    service = _service(request)
    return await service.resume_trip(trip_id, payload.answer)


@router.get("/{trip_id}/versions", response_model=list[TripVersionRecord])
async def list_versions(trip_id: str, request: Request) -> list[TripVersionRecord]:
    service = _service(request)
    return service.list_versions(trip_id)


@router.get("/{trip_id}/events")
async def stream_events(
    trip_id: str,
    request: Request,
    follow: bool = Query(default=True, description="Keep following live events while the trip is active"),
    after_id: int | None = Query(default=None, ge=0, description="Only return events with id greater than this"),
    last_event_id: int | None = Header(default=None, alias="Last-Event-ID", ge=0),
) -> StreamingResponse:
    """Replay/follow persisted SSE events; supports standard Last-Event-ID reconnects."""
    service = _service(request)
    service.require_trip(trip_id)
    repository = service.repository
    bus = service.event_bus
    queue = bus.subscribe(trip_id)
    # An explicit query parameter takes precedence over the standard SSE reconnect header.
    resume_after_id = after_id if after_id is not None else last_event_id

    async def event_stream():
        last_sent = resume_after_id or 0
        try:
            for event in repository.list_events(trip_id, after_id=resume_after_id):
                if event.event_id is not None and event.event_id > last_sent:
                    last_sent = event.event_id
                    yield _sse(event)
            if not follow:
                return
            while True:
                if queue.empty():
                    record = repository.get_trip(trip_id)
                    if record is None or record.status.is_resting:
                        # The workflow may publish its terminal event just before persisting
                        # the terminal trip status. Re-check after the short grace period.
                        await asyncio.sleep(0.05)
                        record = repository.get_trip(trip_id)
                        if queue.empty() and (record is None or record.status.is_resting):
                            break
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    # Keep proxies and browsers from treating an active stream as idle.
                    yield ": keep-alive\n\n"
                    continue
                if event is None:
                    # A bounded subscriber queue overflowed. Recover every missed
                    # event from the durable log, then resume consuming live events.
                    for missed in repository.list_events(trip_id, after_id=last_sent):
                        if missed.event_id is not None and missed.event_id > last_sent:
                            last_sent = missed.event_id
                            yield _sse(missed)
                    continue
                if event.event_id is not None and event.event_id <= last_sent:
                    continue
                if event.event_id is not None:
                    last_sent = event.event_id
                yield _sse(event)
        finally:
            bus.unsubscribe(trip_id, queue)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )
