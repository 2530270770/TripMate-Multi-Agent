"""SQLite persistence for trips, plan versions, and workflow events.

Plan storage is separate from LangGraph checkpoint storage (see
`app/storage/checkpoint.py`); this repository never stores graph internals.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.core.exceptions import TripNotFoundError
from app.memory.models import TripMemory
from app.models.execution import WorkflowEvent
from app.models.itinerary import TravelPlan
from app.models.review import ReviewResult
from app.models.travel import TravelRequest
from app.models.trip import PendingInput, TripRecord, TripStatus, TripTrace, TripVersionRecord

_SCHEMA = """
CREATE TABLE IF NOT EXISTS trips (
    trip_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL,
    user_id TEXT,
    status TEXT NOT NULL,
    request_json TEXT,
    plan_json TEXT,
    review_json TEXT,
    warnings_json TEXT NOT NULL DEFAULT '[]',
    pending_json TEXT,
    final_response_json TEXT,
    error TEXT,
    trace_json TEXT NOT NULL DEFAULT '{}',
    memory_json TEXT NOT NULL DEFAULT '{}',
    plan_version INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS trip_versions (
    trip_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    request_json TEXT,
    plan_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (trip_id, version)
);

CREATE TABLE IF NOT EXISTS trip_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trip_id TEXT NOT NULL,
    type TEXT NOT NULL,
    message TEXT NOT NULL,
    agent TEXT,
    data_json TEXT NOT NULL,
    timestamp TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_trip_events_trip ON trip_events(trip_id, id);
"""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _dumps(value: Any) -> str | None:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False, default=str)


def _loads(text: str | None, default: Any = None) -> Any:
    if not text:
        return default
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return default


class SQLiteTripRepository:
    """Thread-safe SQLite repository with one connection guarded by a re-entrant lock."""

    def __init__(self, database_path: str | Path) -> None:
        self.path = str(database_path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False, timeout=10.0)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            if self.path != ":memory:":
                try:
                    self._conn.execute("PRAGMA journal_mode=WAL")
                except sqlite3.OperationalError:
                    pass
            self._conn.executescript(_SCHEMA)
            self._migrate()
            self._conn.commit()

    def _migrate(self) -> None:
        """Add columns introduced after the first schema version to existing databases."""
        columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(trips)").fetchall()}
        if "user_id" not in columns:
            self._conn.execute("ALTER TABLE trips ADD COLUMN user_id TEXT")
        if "memory_json" not in columns:
            self._conn.execute(
                "ALTER TABLE trips ADD COLUMN memory_json TEXT NOT NULL DEFAULT '{}'"
            )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------------ trips
    def create_trip(
        self,
        trip_id: str,
        *,
        thread_id: str | None = None,
        user_id: str | None = None,
        request: TravelRequest | None = None,
        status: TripStatus | str = TripStatus.RUNNING,
    ) -> TripRecord:
        now = _utcnow().isoformat()
        status_value = status.value if isinstance(status, TripStatus) else status
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO trips (
                    trip_id, thread_id, user_id, status, request_json, plan_json, review_json,
                    warnings_json, pending_json, final_response_json, error, trace_json,
                    memory_json, plan_version, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, NULL, NULL, '[]', NULL, NULL, NULL, '{}', '{}', 0, ?, ?)
                """,
                (
                    trip_id,
                    thread_id or trip_id,
                    user_id,
                    status_value,
                    _dumps(request.model_dump(mode="json") if request else None),
                    now,
                    now,
                ),
            )
            self._conn.commit()
            return self._get_trip_locked(trip_id)

    def _row_to_record(self, row: sqlite3.Row) -> TripRecord:
        trace_data = _loads(row["trace_json"], {}) or {}
        if not isinstance(trace_data, dict):
            trace_data = {}
        memory_data = _loads(row["memory_json"], {}) or {}
        try:
            memory = TripMemory.model_validate(memory_data if isinstance(memory_data, dict) else {})
        except ValueError:
            memory = TripMemory()
        return TripRecord(
            trip_id=row["trip_id"],
            thread_id=row["thread_id"],
            status=TripStatus(row["status"]),
            user_id=row["user_id"],
            request=TravelRequest.model_validate_json(row["request_json"]) if row["request_json"] else None,
            plan=TravelPlan.model_validate_json(row["plan_json"]) if row["plan_json"] else None,
            review=ReviewResult.model_validate_json(row["review_json"]) if row["review_json"] else None,
            warnings=_loads(row["warnings_json"], []) or [],
            pending_input=PendingInput.model_validate_json(row["pending_json"]) if row["pending_json"] else None,
            final_response=_loads(row["final_response_json"], None),
            error=row["error"],
            trace=TripTrace(
                agent_records=trace_data.get("agent_records") or [],
                tool_records=trace_data.get("tool_records") or [],
            ),
            memory=memory,
            plan_version=int(row["plan_version"] or 0),
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    def _get_trip_locked(self, trip_id: str) -> TripRecord:
        row = self._conn.execute("SELECT * FROM trips WHERE trip_id = ?", (trip_id,)).fetchone()
        if row is None:
            raise TripNotFoundError(f"Trip '{trip_id}' was not found.")
        return self._row_to_record(row)

    def get_trip(self, trip_id: str) -> TripRecord | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM trips WHERE trip_id = ?", (trip_id,)).fetchone()
            return self._row_to_record(row) if row is not None else None

    def require_trip(self, trip_id: str) -> TripRecord:
        with self._lock:
            return self._get_trip_locked(trip_id)

    def update_run_context(
        self,
        trip_id: str,
        *,
        thread_id: str,
        request: TravelRequest,
        status: TripStatus | str = TripStatus.RUNNING,
    ) -> TripRecord:
        status_value = status.value if isinstance(status, TripStatus) else status
        now = _utcnow().isoformat()
        with self._lock:
            self._get_trip_locked(trip_id)
            self._conn.execute(
                """
                UPDATE trips
                SET thread_id = ?, status = ?, request_json = ?, pending_json = NULL,
                    error = NULL, updated_at = ?
                WHERE trip_id = ?
                """,
                (thread_id, status_value, request.model_dump_json(), now, trip_id),
            )
            self._conn.commit()
            return self._get_trip_locked(trip_id)

    def save_trip_state(
        self,
        trip_id: str,
        *,
        thread_id: str,
        status: TripStatus | str,
        pending: PendingInput | None,
        state: dict[str, Any],
    ) -> TripRecord:
        """Persist the result of a workflow run/resume (state is the JSON-serializable graph state)."""
        status_value = status.value if isinstance(status, TripStatus) else status
        now = _utcnow().isoformat()
        with self._lock:
            existing = self._get_trip_locked(trip_id)
            request = (
                TravelRequest.model_validate(state["travel_request"])
                if state.get("travel_request")
                else existing.request
            )
            plan = TravelPlan.model_validate(state["plan"]) if state.get("plan") else None
            review = (
                ReviewResult.model_validate(state["combined_review"])
                if state.get("combined_review")
                else None
            )
            warnings = list(plan.warnings) if plan is not None else list(state.get("requirement_warnings") or [])
            trace = {
                "agent_records": state.get("agent_records") or [],
                "tool_records": state.get("tool_records") or [],
            }
            plan_version = plan.plan_version if plan is not None else existing.plan_version
            memory = existing.memory
            memory_state = state.get("user_memory")
            if isinstance(memory_state, dict):
                try:
                    memory = TripMemory.model_validate(memory_state)
                except ValueError:
                    memory = existing.memory
            user_id = state.get("user_id") or existing.user_id
            self._conn.execute(
                """
                UPDATE trips SET
                    thread_id = ?, user_id = ?, status = ?, request_json = ?, plan_json = ?, review_json = ?,
                    warnings_json = ?, pending_json = ?, final_response_json = ?, error = ?,
                    trace_json = ?, memory_json = ?, plan_version = ?, updated_at = ?
                WHERE trip_id = ?
                """,
                (
                    thread_id,
                    user_id,
                    status_value,
                    _dumps(request.model_dump(mode="json") if request else None),
                    plan.model_dump_json() if plan else None,
                    review.model_dump_json() if review else None,
                    _dumps(warnings),
                    pending.model_dump_json() if pending else None,
                    _dumps(state.get("final_response")),
                    state.get("error"),
                    _dumps(trace),
                    memory.model_dump_json(),
                    plan_version,
                    now,
                    trip_id,
                ),
            )
            if status_value == TripStatus.COMPLETED.value and plan is not None:
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO trip_versions (trip_id, version, request_json, plan_json, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (trip_id, plan.plan_version, _dumps(plan.request.model_dump(mode="json")), plan.model_dump_json(), now),
                )
            self._conn.commit()
            return self._get_trip_locked(trip_id)

    def mark_failed(self, trip_id: str, error: str) -> TripRecord:
        now = _utcnow().isoformat()
        with self._lock:
            self._get_trip_locked(trip_id)
            self._conn.execute(
                """
                UPDATE trips SET status = ?, error = ?, pending_json = NULL,
                    final_response_json = ?, updated_at = ?
                WHERE trip_id = ?
                """,
                (
                    TripStatus.FAILED.value,
                    error,
                    _dumps({"status": "failed", "error": error}),
                    now,
                    trip_id,
                ),
            )
            self._conn.commit()
            return self._get_trip_locked(trip_id)

    def list_versions(self, trip_id: str) -> list[TripVersionRecord]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM trip_versions WHERE trip_id = ? ORDER BY version ASC", (trip_id,)
            ).fetchall()
            versions: list[TripVersionRecord] = []
            for row in rows:
                versions.append(
                    TripVersionRecord(
                        trip_id=row["trip_id"],
                        version=int(row["version"]),
                        request=(
                            TravelRequest.model_validate_json(row["request_json"])
                            if row["request_json"]
                            else None
                        ),
                        plan=TravelPlan.model_validate_json(row["plan_json"]),
                        created_at=datetime.fromisoformat(row["created_at"]),
                    )
                )
            return versions

    # ------------------------------------------------------------------ events
    def append_event(self, event: WorkflowEvent) -> WorkflowEvent:
        with self._lock:
            cursor = self._conn.execute(
                """
                INSERT INTO trip_events (trip_id, type, message, agent, data_json, timestamp)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    event.trip_id,
                    event.type,
                    event.message,
                    event.agent,
                    _dumps(event.data) or "{}",
                    event.timestamp.isoformat(),
                ),
            )
            self._conn.commit()
            return event.model_copy(update={"event_id": int(cursor.lastrowid)})

    def list_events(self, trip_id: str, *, after_id: int | None = None) -> list[WorkflowEvent]:
        with self._lock:
            if after_id is None:
                rows = self._conn.execute(
                    "SELECT * FROM trip_events WHERE trip_id = ? ORDER BY id ASC", (trip_id,)
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM trip_events WHERE trip_id = ? AND id > ? ORDER BY id ASC",
                    (trip_id, after_id),
                ).fetchall()
            events: list[WorkflowEvent] = []
            for row in rows:
                events.append(
                    WorkflowEvent(
                        event_id=int(row["id"]),
                        trip_id=row["trip_id"],
                        type=row["type"],
                        message=row["message"],
                        agent=row["agent"],
                        data=_loads(row["data_json"], {}) or {},
                        timestamp=datetime.fromisoformat(row["timestamp"]),
                    )
                )
            return events
