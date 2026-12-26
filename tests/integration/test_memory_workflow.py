from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from fastapi.testclient import TestClient

from app.bootstrap import build_workflow_dependencies
from app.main import create_app
from app.memory.models import MemoryItem
from app.memory.service import UserMemoryService
from app.models.itinerary import TravelPlan
from app.models.travel import TravelRequest
from app.models.trip import TripStatus
from app.orchestration.graph import build_travel_graph
from app.orchestration.state import make_initial_state
from app.storage.repository import SQLiteTripRepository
from tests.fakes.memory import FakeEmbeddings, FakeMemoryStore
from tests.helpers import demo_request


class RecordingPlanner:
    def __init__(self, inner) -> None:
        self.inner = inner
        self.calls: list[dict] = []

    async def plan(self, **kwargs):
        self.calls.append(kwargs)
        return await self.inner.plan(**kwargs)


class CapturingExecutor:
    """Records structured-input prompts while still executing the real agent."""

    def __init__(self, inner) -> None:
        self.inner = inner
        self.inputs: list[str] = []

    async def run_structured(self, **kwargs):
        self.inputs.append(kwargs["input_text"])
        return await self.inner.run_structured(**kwargs)


class ExplodingMemory:
    async def recall(self, **kwargs):
        raise RuntimeError("recall exploded")

    async def remember(self, **kwargs):
        raise RuntimeError("write exploded")

    async def aclose(self) -> None:
        pass


async def test_cross_session_preferences_are_recalled_and_injected(core, suite, sample_request):
    store = FakeMemoryStore(score=0.9)
    memory = UserMemoryService(store, FakeEmbeddings(), top_k=5, min_score=0.35)
    deps = build_workflow_dependencies(core, suite, memory=memory)
    graph = build_travel_graph(deps)
    config = {"recursion_limit": 80}

    first = await graph.ainvoke(
        make_initial_state(
            session_id="memory-session-1", user_id="memory-user", structured_request=sample_request
        ),
        config,
    )
    assert first["status"] == "completed", first.get("error")
    assert first["user_memory"]["stored_count"] > 0
    assert first["user_memory"]["recalled"] == []
    assert first["user_memory"]["warnings"] == []
    assert store.items
    stored_contents = {item.content for item in store.items.values()}
    assert "用户兴趣偏好：美食" in stored_contents

    # Second, separate session for the same user: memory is recalled and injected.
    capturing = CapturingExecutor(suite.planner.executor)
    suite.planner.executor = capturing
    planner = RecordingPlanner(suite.planner)
    deps.planner = planner
    second = await graph.ainvoke(
        make_initial_state(
            session_id="memory-session-2", user_id="memory-user", structured_request=sample_request
        ),
        config,
    )
    assert second["status"] == "completed", second.get("error")
    recalled = second["user_memory"]["recalled"]
    assert recalled
    assert all(item["score"] == 0.9 for item in recalled)
    assert planner.calls[0]["recalled_preferences"] == recalled
    assert any("用户兴趣偏好：美食" in item["content"] for item in recalled)
    planner_input = capturing.inputs[0]
    assert "recalled_preferences" in planner_input
    assert "用户兴趣偏好：美食" in planner_input
    assert TravelPlan.model_validate(second["plan"])

    # A different user never sees another user's preferences.
    third = await graph.ainvoke(
        make_initial_state(
            session_id="memory-session-3", user_id="other-user", structured_request=sample_request
        ),
        config,
    )
    assert third["status"] == "completed", third.get("error")
    assert third["user_memory"]["recalled"] == []
    assert planner.calls[-1]["recalled_preferences"] == []


async def test_memory_failures_do_not_block_planning_and_are_surfaced(core, suite, sample_request):
    deps = build_workflow_dependencies(core, suite, memory=ExplodingMemory())
    graph = build_travel_graph(deps)
    state = await graph.ainvoke(
        make_initial_state(
            session_id="memory-failure", user_id="memory-user", structured_request=sample_request
        ),
        {"recursion_limit": 80},
    )
    assert state["status"] == "completed", state.get("error")
    assert state["user_memory"]["recalled"] == []
    assert state["user_memory"]["stored_count"] == 0
    warnings = [warning for warning in state["user_memory"]["warnings"]]
    assert any("检索失败" in warning for warning in warnings)
    assert any("写入失败" in warning for warning in warnings)
    plan = TravelPlan.model_validate(state["plan"])
    assert any("长期偏好记忆检索失败" in warning for warning in plan.warnings)
    assert any("长期偏好记忆写入失败" in warning for warning in plan.warnings)
    assert any("长期偏好记忆" in warning for warning in state["final_response"]["warnings"])


def _structured_payload(request: TravelRequest, **extra) -> dict:
    return {"request": request.model_dump(mode="json"), **extra}


def test_api_user_memory_roundtrip_and_validation(settings, sample_request):
    store = FakeMemoryStore(score=0.9)
    memory = UserMemoryService(store, FakeEmbeddings(), top_k=5, min_score=0.35)
    app = create_app(settings, memory_service=memory)
    with TestClient(app) as client:
        first = client.post(
            "/api/trips",
            json=_structured_payload(sample_request, user_id="api-user"),
        )
        assert first.status_code == 201, first.text
        first_data = first.json()
        assert first_data["user_id"] == "api-user"
        assert first_data["memory"]["stored_count"] > 0
        assert first_data["memory"]["recalled"] == []

        second = client.post(
            "/api/trips",
            json=_structured_payload(sample_request, user_id="api-user"),
        )
        assert second.status_code == 201, second.text
        second_data = second.json()
        recalled = second_data["memory"]["recalled"]
        assert recalled
        assert any("用户兴趣偏好：美食" in item["content"] for item in recalled)
        assert all("score" in item for item in recalled)

        listed = client.get("/api/memories", params={"user_id": "api-user"})
        assert listed.status_code == 200
        listed_data = listed.json()
        assert listed_data["enabled"] is True
        assert listed_data["items"]
        assert {item["user_id"] for item in listed_data["items"]} == {"api-user"}

        status = client.get("/api/system/status").json()
        assert status["memory"]["enabled"] is True
        assert status["mcp"]["enabled"] is False

        invalid = client.post(
            "/api/trips",
            json=_structured_payload(sample_request, user_id="bad id!"),
        )
        assert invalid.status_code == 422
        assert invalid.json()["error"]["code"] == "validation_error"

        invalid_query = client.get("/api/memories", params={"user_id": "bad id!"})
        assert invalid_query.status_code == 422

        no_user = client.post("/api/trips", json=_structured_payload(sample_request))
        assert no_user.status_code == 201, no_user.text
        no_user_data = no_user.json()
        assert no_user_data["user_id"] is None
        assert no_user_data["memory"]["recalled"] == []
        assert no_user_data["memory"]["stored_count"] == 0
    assert store.closed is True


def test_memory_diagnostics_when_disabled(api_client):
    listed = api_client.get("/api/memories", params={"user_id": "someone"})
    assert listed.status_code == 200
    assert listed.json() == {"enabled": False, "items": []}
    status = api_client.get("/api/system/status")
    assert status.status_code == 200
    data = status.json()
    assert data["memory"] == {"enabled": False, "backend": "disabled"}
    assert data["mcp"]["enabled"] is False


def test_repository_migrates_legacy_schema_and_persists_memory(tmp_path):
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE trips (
            trip_id TEXT PRIMARY KEY,
            thread_id TEXT NOT NULL,
            status TEXT NOT NULL,
            request_json TEXT,
            plan_json TEXT,
            review_json TEXT,
            warnings_json TEXT NOT NULL DEFAULT '[]',
            pending_json TEXT,
            final_response_json TEXT,
            error TEXT,
            trace_json TEXT NOT NULL DEFAULT '{}',
            plan_version INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )
    conn.commit()
    conn.close()

    repo = SQLiteTripRepository(db_path)
    try:
        columns = {
            row["name"] for row in repo._conn.execute("PRAGMA table_info(trips)").fetchall()
        }
        assert {"user_id", "memory_json"} <= columns
        record = repo.create_trip(
            "legacy-trip",
            thread_id="legacy-trip",
            user_id="legacy-user",
            request=demo_request(),
            status=TripStatus.RUNNING,
        )
        assert record.user_id == "legacy-user"
        assert record.memory.recalled == []

        recalled = MemoryItem(
            memory_id="m1",
            user_id="legacy-user",
            memory_type="interest",
            content="用户兴趣偏好：历史",
            source_trip_id="older-trip",
            created_at=datetime(2026, 5, 1, tzinfo=timezone.utc),
            score=0.75,
        )
        state = {
            "travel_request": record.request.model_dump(mode="json"),
            "user_memory": {
                "recalled": [recalled.model_dump(mode="json")],
                "stored_count": 3,
                "warnings": ["记忆提示"],
            },
        }
        saved = repo.save_trip_state(
            "legacy-trip",
            thread_id="legacy-trip",
            status=TripStatus.AWAITING_CONFIRMATION,
            pending=None,
            state=state,
        )
        assert saved.user_id == "legacy-user"
        assert saved.memory.stored_count == 3
        assert saved.memory.recalled[0].memory_id == "m1"
        assert saved.memory.recalled[0].score == 0.75
        assert saved.memory.warnings == ["记忆提示"]
    finally:
        repo.close()
