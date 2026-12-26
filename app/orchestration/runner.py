"""WorkflowRunner: stable thread IDs, LangGraph interrupts/resume, pending-input detection."""

from __future__ import annotations

from typing import Any

from langgraph.types import Command
from pydantic import BaseModel, ConfigDict

from app.core.exceptions import ConfigurationError, WorkflowStateError
from app.models.trip import PendingInput
from app.orchestration.state import make_initial_state


class WorkflowRunResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str
    status: str
    pending: PendingInput | None = None
    state: dict[str, Any] = {}

    @property
    def is_complete(self) -> bool:
        return self.pending is None and self.status in {"completed", "failed"}


class WorkflowRunner:
    """Run/resume a compiled LangGraph workflow using a stable thread_id == session_id."""

    def __init__(
        self,
        graph: Any,
        *,
        default_require_confirmation: bool = False,
        recursion_limit: int = 100,
    ) -> None:
        if getattr(graph, "checkpointer", None) is None:
            raise ConfigurationError(
                "WorkflowRunner requires a graph compiled with a LangGraph checkpointer "
                "so interrupts and resume are possible."
            )
        self.graph = graph
        self.default_require_confirmation = default_require_confirmation
        self.recursion_limit = recursion_limit

    def _config(self, session_id: str) -> dict[str, Any]:
        return {
            "configurable": {"thread_id": session_id},
            "recursion_limit": self.recursion_limit,
        }

    @staticmethod
    def _pending_from_interrupts(interrupts: Any) -> PendingInput | None:
        if not interrupts:
            return None
        first = interrupts[0] if isinstance(interrupts, (list, tuple)) else interrupts
        value = getattr(first, "value", first)
        if isinstance(value, dict):
            try:
                return PendingInput.model_validate(value)
            except Exception:
                return None
        return None

    @classmethod
    def _extract(cls, raw_state: dict[str, Any]) -> tuple[dict[str, Any], PendingInput | None]:
        pending = cls._pending_from_interrupts(raw_state.get("__interrupt__"))
        clean = {key: value for key, value in raw_state.items() if key != "__interrupt__"}
        return clean, pending

    @staticmethod
    def _status(state: dict[str, Any], pending: PendingInput | None) -> str:
        if pending is not None:
            return (
                "awaiting_confirmation"
                if pending.type == "confirmation"
                else "awaiting_clarification"
            )
        return str(state.get("status") or "failed")

    def _result(self, session_id: str, raw_state: dict[str, Any]) -> WorkflowRunResult:
        clean, pending = self._extract(raw_state)
        return WorkflowRunResult(
            session_id=session_id,
            status=self._status(clean, pending),
            pending=pending,
            state=clean,
        )

    async def start(
        self,
        *,
        session_id: str,
        trip_id: str | None = None,
        user_id: str | None = None,
        user_request: str | None = None,
        structured_request: Any | None = None,
        require_confirmation: bool | None = None,
        plan_version_start: int = 0,
    ) -> WorkflowRunResult:
        initial = make_initial_state(
            session_id=session_id,
            trip_id=trip_id,
            user_id=user_id,
            user_request=user_request,
            structured_request=structured_request,
            require_confirmation=(
                self.default_require_confirmation
                if require_confirmation is None
                else require_confirmation
            ),
        )
        if plan_version_start:
            initial["plan_version"] = int(plan_version_start)
        raw_state = await self.graph.ainvoke(initial, self._config(session_id))
        return self._result(session_id, raw_state)

    async def resume(self, *, session_id: str, answer: Any) -> WorkflowRunResult:
        config = self._config(session_id)
        snapshot = await self.graph.aget_state(config)
        if not snapshot.interrupts:
            raise WorkflowStateError("Workflow is not waiting for user input.")
        raw_state = await self.graph.ainvoke(Command(resume=answer), config)
        return self._result(session_id, raw_state)

    async def get_pending(self, session_id: str) -> PendingInput | None:
        snapshot = await self.graph.aget_state(self._config(session_id))
        return self._pending_from_interrupts(snapshot.interrupts)

    async def get_state(self, session_id: str) -> dict[str, Any] | None:
        snapshot = await self.graph.aget_state(self._config(session_id))
        if not snapshot.values:
            return None
        return dict(snapshot.values)


__all__ = ["WorkflowRunResult", "WorkflowRunner"]
