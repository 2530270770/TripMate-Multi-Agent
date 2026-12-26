"""Application service coordinating trips, the workflow runner, persistence, and events."""

from __future__ import annotations

import logging
from typing import Any
from uuid import uuid4

from pydantic import ValidationError

from app.core.config import Settings
from app.core.exceptions import (
    InvalidUserInputError,
    TripNotFoundError,
    WorkflowExecutionError,
    WorkflowStateError,
)
from app.memory.models import validate_user_id
from app.models.execution import WorkflowEvent
from app.models.travel import TravelRequest
from app.models.trip import TripRecord, TripStatus, TripVersionRecord
from app.observability.events import EventBus, make_event_sink
from app.orchestration.runner import WorkflowRunner, WorkflowRunResult
from app.services.requirements import apply_user_edit
from app.storage.repository import SQLiteTripRepository

logger = logging.getLogger("tripmate.service")


def _validation_detail(exc: ValidationError) -> str:
    parts: list[str] = []
    for error in exc.errors()[:3]:
        location = ".".join(str(part) for part in error.get("loc", ())) or "request"
        parts.append(f"{location}: {error.get('msg', 'invalid value')}")
    return "; ".join(parts)


class TripService:
    def __init__(
        self,
        repository: SQLiteTripRepository,
        runner: WorkflowRunner,
        event_bus: EventBus,
        settings: Settings,
    ) -> None:
        self.repository = repository
        self.runner = runner
        self.event_bus = event_bus
        self.settings = settings
        self._sink = make_event_sink(repository, event_bus)

    # ------------------------------------------------------------------ reads
    def get_trip(self, trip_id: str) -> TripRecord | None:
        return self.repository.get_trip(trip_id)

    def require_trip(self, trip_id: str) -> TripRecord:
        record = self.repository.get_trip(trip_id)
        if record is None:
            raise TripNotFoundError(f"Trip '{trip_id}' was not found.")
        return record

    def list_events(self, trip_id: str, *, after_id: int | None = None) -> list[WorkflowEvent]:
        self.require_trip(trip_id)
        return self.repository.list_events(trip_id, after_id=after_id)

    def list_versions(self, trip_id: str) -> list[TripVersionRecord]:
        self.require_trip(trip_id)
        return self.repository.list_versions(trip_id)

    # ------------------------------------------------------------------ writes
    def prepare_trip(
        self,
        *,
        query: str | None,
        request: TravelRequest | None,
        user_id: str | None = None,
    ) -> TripRecord:
        """Persist a running trip and its creation event without executing the workflow."""
        try:
            cleaned_user_id = validate_user_id(user_id)
        except ValueError as exc:
            raise InvalidUserInputError(f"user_id 无效：{exc}") from exc
        trip_id = uuid4().hex
        self.repository.create_trip(
            trip_id,
            thread_id=trip_id,
            user_id=cleaned_user_id,
            request=request,
            status=TripStatus.RUNNING,
        )
        self._sink(
            trip_id=trip_id,
            type="trip_created",
            message="Trip planning started",
            data={"has_structured_request": request is not None},
            agent="supervisor",
        )
        return self.require_trip(trip_id)

    async def execute_trip_background(
        self, trip_id: str, *, query: str | None, require_confirmation: bool | None = None
    ) -> TripRecord:
        """Execute a previously prepared trip; persist failures instead of leaking task errors."""
        record = self.require_trip(trip_id)
        if record.status is not TripStatus.RUNNING:
            return record
        try:
            result = await self.runner.start(
                session_id=record.thread_id,
                trip_id=trip_id,
                user_id=record.user_id,
                user_request=query,
                structured_request=record.request,
                require_confirmation=require_confirmation,
            )
        except Exception:
            logger.exception("background trip workflow failed: %s", trip_id)
            self._record_failure(trip_id, "工作流执行失败，请稍后重试。")
            return self.require_trip(trip_id)
        return self._persist_result(trip_id, record.thread_id, result)

    async def create_trip(
        self,
        *,
        query: str | None,
        request: TravelRequest | None,
        user_id: str | None = None,
        require_confirmation: bool | None = None,
    ) -> TripRecord:
        try:
            cleaned_user_id = validate_user_id(user_id)
        except ValueError as exc:
            raise InvalidUserInputError(f"user_id 无效：{exc}") from exc
        trip_id = uuid4().hex
        thread_id = trip_id
        self.repository.create_trip(
            trip_id,
            thread_id=thread_id,
            user_id=cleaned_user_id,
            request=request,
            status=TripStatus.RUNNING,
        )
        self._sink(
            trip_id=trip_id,
            type="trip_created",
            message="Trip planning started",
            data={"has_structured_request": request is not None},
            agent="supervisor",
        )
        try:
            result = await self.runner.start(
                session_id=thread_id,
                trip_id=trip_id,
                user_id=cleaned_user_id,
                user_request=query,
                structured_request=request,
                require_confirmation=require_confirmation,
            )
        except WorkflowStateError:
            raise
        except Exception as exc:
            logger.exception("trip creation workflow failed")
            self._record_failure(trip_id, "工作流执行失败，请稍后重试。")
            raise WorkflowExecutionError("工作流执行失败，请稍后重试。") from exc
        return self._persist_result(trip_id, thread_id, result)

    async def resume_trip(self, trip_id: str, answer: Any) -> TripRecord:
        record = self.require_trip(trip_id)
        if record.status not in {
            TripStatus.AWAITING_CLARIFICATION,
            TripStatus.AWAITING_CONFIRMATION,
        }:
            raise WorkflowStateError("Trip is not waiting for user input.")
        if answer is None:
            raise InvalidUserInputError("answer is required to resume the workflow.")
        try:
            result = await self.runner.resume(session_id=record.thread_id, answer=answer)
        except WorkflowStateError:
            raise
        except Exception as exc:
            logger.exception("trip resume workflow failed")
            self._record_failure(trip_id, "恢复工作流失败，请稍后重试。")
            raise WorkflowExecutionError("恢复工作流失败，请稍后重试。") from exc
        record = self._persist_result(trip_id, record.thread_id, result)
        self._sink(
            trip_id=trip_id,
            type="trip_resumed",
            message="Trip workflow resumed",
            data={"status": record.status.value, "plan_version": record.plan_version},
            agent="supervisor",
        )
        return record

    async def update_trip(
        self,
        trip_id: str,
        *,
        updates: dict[str, Any] | None = None,
        replacement: TravelRequest | None = None,
        feedback: str | None = None,
        require_confirmation: bool | None = None,
    ) -> TripRecord:
        record = self.require_trip(trip_id)
        base = record.request
        if replacement is not None and updates:
            raise InvalidUserInputError("provide either request or updates, not both.")
        try:
            if replacement is not None:
                edited = apply_user_edit(
                    base or replacement, replacement=replacement, feedback=feedback
                )
            elif updates is not None or (feedback and feedback.strip()):
                if base is None:
                    raise WorkflowStateError(
                        "No validated travel request is stored yet; complete clarification first "
                        "or provide a full request."
                    )
                edited = apply_user_edit(base, updates=updates, feedback=feedback)
            else:
                raise InvalidUserInputError("No changes were requested.")
        except (ValidationError, ValueError) as exc:
            detail = _validation_detail(exc) if isinstance(exc, ValidationError) else str(exc)
            raise InvalidUserInputError(f"旅行需求修改无效：{detail}") from exc

        new_thread_id = f"{trip_id}:rev{uuid4().hex[:10]}"
        plan_version_start = record.plan_version
        self.repository.update_run_context(
            trip_id,
            thread_id=new_thread_id,
            request=edited,
            status=TripStatus.RUNNING,
        )
        self._sink(
            trip_id=trip_id,
            type="trip_updated",
            message="Trip constraints updated; replanning started",
            data={
                "plan_version_start": plan_version_start,
                "has_feedback": bool(feedback and feedback.strip()),
            },
            agent="supervisor",
        )
        try:
            result = await self.runner.start(
                session_id=new_thread_id,
                trip_id=trip_id,
                structured_request=edited,
                user_id=record.user_id,
                require_confirmation=require_confirmation,
                plan_version_start=plan_version_start,
            )
        except WorkflowStateError:
            raise
        except Exception as exc:
            logger.exception("trip update workflow failed")
            self._record_failure(trip_id, "重新规划失败，请稍后重试。")
            raise WorkflowExecutionError("重新规划失败，请稍后重试。") from exc
        return self._persist_result(trip_id, new_thread_id, result)

    # ------------------------------------------------------------------ helpers
    def _persist_result(
        self, trip_id: str, thread_id: str, result: WorkflowRunResult
    ) -> TripRecord:
        return self.repository.save_trip_state(
            trip_id,
            thread_id=thread_id,
            status=result.status,
            pending=result.pending,
            state=result.state,
        )

    def _record_failure(self, trip_id: str, message: str) -> None:
        try:
            self._sink(
                trip_id=trip_id,
                type="workflow_failed",
                message=message,
                data={"error": message},
                agent="supervisor",
            )
            self.repository.mark_failed(trip_id, message)
        except Exception:  # pragma: no cover - best effort failure recording
            logger.exception("failed to record workflow failure")
