from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

from fastapi.testclient import TestClient

from app.main import create_app
from app.models.itinerary import TravelPlan
from app.models.travel import BudgetBasis, TravelPace, TravelRequest
from app.services.validation import validate_plan
from tests.helpers import demo_request


def structured_payload(request: TravelRequest, **extra) -> dict:
    return {"request": request.model_dump(mode="json"), **extra}


def affordable_request() -> TravelRequest:
    base = demo_request()
    return TravelRequest.model_validate(
        {
            **base.model_dump(),
            "end_date": date(2026, 5, 2),
            "destinations": ["Osaka"],
            "total_budget": Decimal("50000"),
            "budget_basis": BudgetBasis.TOTAL,
            "travel_pace": TravelPace.RELAXED,
        }
    )


def parse_sse(text: str) -> list[dict]:
    events: list[dict] = []
    for block in text.strip().split("\n\n"):
        data_lines = [line[5:].strip() for line in block.splitlines() if line.startswith("data:")]
        event_lines = [line[6:].strip() for line in block.splitlines() if line.startswith("event:")]
        if data_lines:
            payload = json.loads("\n".join(data_lines))
            if event_lines:
                payload["_event"] = event_lines[0]
            events.append(payload)
    return events


def create_trip(client: TestClient, request: TravelRequest, **extra) -> dict:
    response = client.post("/api/trips", json=structured_payload(request, **extra))
    assert response.status_code == 201, response.text
    return response.json()


def test_health_and_openapi(api_client):
    assert api_client.get("/health").json() == {"status": "ok"}
    schema = api_client.get("/openapi.json")
    assert schema.status_code == 200
    paths = schema.json()["paths"]
    for path in ("/api/trips", "/api/trips/{trip_id}", "/api/trips/{trip_id}/resume", "/api/trips/{trip_id}/events"):
        assert path in paths


def test_create_get_versions_and_trace(api_client):
    request = demo_request()
    response = api_client.post("/api/trips", json=structured_payload(request))
    assert response.status_code == 201, response.text
    data = response.json()
    trip_id = data["trip_id"]
    assert data["status"] == "completed"
    assert data["plan_version"] == 1
    assert data["request"]["destinations"] == request.destinations
    plan = TravelPlan.model_validate(data["plan"])
    assert plan.request == request
    assert validate_plan(plan).passed
    assert data["review"]["passed"] is True
    assert data["warnings"]
    assert data["trace"]["agent_records"]
    assert data["trace"]["tool_records"]
    assert any(record["tool_name"] == "search_attractions" for record in data["trace"]["tool_records"])
    assert data["pending_input"] is None

    fetched = api_client.get(f"/api/trips/{trip_id}")
    assert fetched.status_code == 200
    assert fetched.json()["plan"]["plan_id"] == data["plan"]["plan_id"]

    versions = api_client.get(f"/api/trips/{trip_id}/versions")
    assert versions.status_code == 200
    version_list = versions.json()
    assert len(version_list) == 1
    assert version_list[0]["version"] == 1
    assert version_list[0]["plan"]["plan_id"] == data["plan"]["plan_id"]


def test_create_from_natural_language_query(api_client):
    text = (
        "计划 2026-05-01 到 2026-05-03 去大阪和京都旅行，2人，人均预算8000元，"
        "喜欢动漫、美食、自然和历史，行程轻松一点，要求：不要安排太满"
    )
    response = api_client.post("/api/trips", json={"query": text})
    assert response.status_code == 201, response.text
    data = response.json()
    assert data["status"] == "completed"
    assert TravelPlan.model_validate(data["plan"]).request.destinations == ["Osaka", "Kyoto"]


def test_clarification_pause_and_resume(api_client):
    response = api_client.post(
        "/api/trips",
        json={"query": "计划去大阪旅行5天，2人，人均预算8000元，喜欢美食"},
    )
    assert response.status_code == 201
    data = response.json()
    trip_id = data["trip_id"]
    assert data["status"] == "awaiting_clarification"
    assert data["plan"] is None
    assert data["pending_input"]["type"] == "clarification"
    assert set(data["pending_input"]["missing_fields"]) == {"start_date", "end_date"}
    assert data["trace"]["tool_records"] == []
    assert api_client.get(f"/api/trips/{trip_id}/versions").json() == []

    resumed = api_client.post(
        f"/api/trips/{trip_id}/resume",
        json={"answer": {"start_date": "2026-05-01", "end_date": "2026-05-05"}},
    )
    assert resumed.status_code == 200, resumed.text
    body = resumed.json()
    assert body["status"] == "completed"
    assert body["pending_input"] is None
    plan = TravelPlan.model_validate(body["plan"])
    assert plan.request.start_date.isoformat() == "2026-05-01"
    assert plan.request.end_date.isoformat() == "2026-05-05"
    assert validate_plan(plan).passed

    # second resume on a completed workflow is a state conflict
    again = api_client.post(f"/api/trips/{trip_id}/resume", json={"answer": "more"})
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "invalid_workflow_state"


def test_confirmation_pause_and_approve(api_client):
    response = api_client.post(
        "/api/trips", json=structured_payload(affordable_request(), require_confirmation=True)
    )
    assert response.status_code == 201
    data = response.json()
    trip_id = data["trip_id"]
    assert data["status"] == "awaiting_confirmation"
    assert data["pending_input"]["type"] == "confirmation"
    assert data["pending_input"]["plan_version"] == 1
    assert data["plan"] is not None
    assert data["final_response"] is None
    assert api_client.get(f"/api/trips/{trip_id}/versions").json() == []

    approved = api_client.post(f"/api/trips/{trip_id}/resume", json={"answer": {"approved": True}})
    assert approved.status_code == 200, approved.text
    body = approved.json()
    assert body["status"] == "completed"
    assert body["pending_input"] is None
    assert body["final_response"]["status"] == "completed"
    plan = TravelPlan.model_validate(body["plan"])
    assert plan.review_status.value in {"passed", "passed_with_warnings"}
    assert len(api_client.get(f"/api/trips/{trip_id}/versions").json()) == 1


def test_patch_updates_constraints_preserves_others_and_versions_plan(api_client):
    request = affordable_request()
    first = create_trip(api_client, request)
    trip_id = first["trip_id"]
    original_thread = first["thread_id"]

    patched = api_client.patch(
        f"/api/trips/{trip_id}",
        json={"updates": {"total_budget": 60000}, "feedback": "希望安排一天自由活动"},
    )
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["status"] == "completed"
    assert body["plan_version"] == 2
    assert body["thread_id"] != original_thread
    edited = TravelRequest.model_validate(body["request"])
    assert edited.total_budget == Decimal("60000")
    assert edited.destinations == request.destinations
    assert edited.start_date == request.start_date and edited.end_date == request.end_date
    assert edited.travelers == request.travelers
    assert edited.budget_basis == request.budget_basis
    assert edited.interests == request.interests
    assert edited.travel_pace == request.travel_pace
    assert edited.requirements == [*request.requirements, "希望安排一天自由活动"]
    plan = TravelPlan.model_validate(body["plan"])
    assert plan.plan_version == 2
    assert plan.request == edited
    assert validate_plan(plan).passed
    versions = api_client.get(f"/api/trips/{trip_id}/versions").json()
    assert [item["version"] for item in versions] == [1, 2]


def test_patch_validation_and_errors(api_client):
    request = affordable_request()
    data = create_trip(api_client, request)
    trip_id = data["trip_id"]

    invalid = api_client.patch(f"/api/trips/{trip_id}", json={"updates": {"end_date": "2026-04-01"}})
    assert invalid.status_code == 422
    assert invalid.json()["error"]["code"] == "invalid_user_input"
    assert "end_date" in invalid.json()["error"]["message"]

    unknown_field = api_client.patch(f"/api/trips/{trip_id}", json={"updates": {"nope": 1}})
    assert unknown_field.status_code == 422

    empty = api_client.patch(f"/api/trips/{trip_id}", json={})
    assert empty.status_code == 422
    assert empty.json()["error"]["code"] == "validation_error"

    both = api_client.patch(
        f"/api/trips/{trip_id}",
        json={"updates": {"total_budget": 1}, "request": request.model_dump(mode="json")},
    )
    assert both.status_code == 422

    # failed edits must not have changed the stored trip
    current = api_client.get(f"/api/trips/{trip_id}").json()
    assert current["plan_version"] == 1
    assert Decimal(str(current["request"]["total_budget"])) == Decimal("50000")


def test_not_found_and_validation_errors_have_consistent_shape(api_client):
    missing = api_client.get("/api/trips/does-not-exist")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "trip_not_found"
    assert "message" in missing.json()["error"]

    assert api_client.patch("/api/trips/does-not-exist", json={"feedback": "x"}).status_code == 404
    assert api_client.post("/api/trips/does-not-exist/resume", json={"answer": "x"}).status_code == 404
    assert api_client.get("/api/trips/does-not-exist/events").status_code == 404

    neither = api_client.post("/api/trips", json={})
    assert neither.status_code == 422
    assert neither.json()["error"]["code"] == "validation_error"
    assert neither.json()["error"]["details"]

    request = affordable_request()
    both = api_client.post("/api/trips", json={"query": "hi", "request": request.model_dump(mode="json")})
    assert both.status_code == 422
    assert api_client.post("/api/trips", json={"query": "   "}).status_code == 422

    trip_id = create_trip(api_client, request)["trip_id"]
    completed_resume = api_client.post(f"/api/trips/{trip_id}/resume", json={"answer": "x"})
    assert completed_resume.status_code == 409
    null_answer = api_client.post(f"/api/trips/{trip_id}/resume", json={"answer": None})
    assert null_answer.status_code == 422


def test_patch_on_trip_without_validated_request_is_conflict(api_client):
    data = api_client.post(
        "/api/trips", json={"query": "计划去大阪旅行5天，2人，人均预算8000元，喜欢美食"}
    ).json()
    response = api_client.patch(f"/api/trips/{data['trip_id']}", json={"updates": {"total_budget": 9000}})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "invalid_workflow_state"


def test_sse_events_replay_and_after_id(api_client):
    data = create_trip(api_client, affordable_request())
    trip_id = data["trip_id"]
    response = api_client.get(f"/api/trips/{trip_id}/events", params={"follow": "false"})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = parse_sse(response.text)
    assert events
    types = [event["_event"] for event in events]
    assert types[0] == "trip_created"
    assert "requirements_started" in types
    assert "requirements_parsed" in types
    assert types.count("research_branch_started") == 3
    assert types.count("research_branch_completed") == 3
    assert "research_merge_started" in types
    assert "plan_started" in types
    assert "validation_started" in types
    assert "semantic_review_started" in types
    assert "plan_finalized" in types
    assert "workflow_completed" in types
    assert all(event["trip_id"] == trip_id for event in events)
    assert all(isinstance(event["event_id"], int) for event in events)
    assert f"id: {events[0]['event_id']}" in response.text

    after = events[2]["event_id"]
    filtered = api_client.get(
        f"/api/trips/{trip_id}/events", params={"follow": "false", "after_id": after}
    )
    assert filtered.status_code == 200
    filtered_events = parse_sse(filtered.text)
    assert all(event["event_id"] > after for event in filtered_events)
    assert [event["event_id"] for event in filtered_events] == sorted(
        event["event_id"] for event in filtered_events
    )
    assert [event["event_id"] for event in filtered_events] == [
        event["event_id"] for event in events if event["event_id"] > after
    ]

    # Standard SSE clients reconnect with Last-Event-ID rather than a custom query.
    resumed = api_client.get(
        f"/api/trips/{trip_id}/events",
        params={"follow": "false"},
        headers={"Last-Event-ID": str(after)},
    )
    assert resumed.status_code == 200
    resumed_events = parse_sse(resumed.text)
    assert [event["event_id"] for event in resumed_events] == [
        event["event_id"] for event in events if event["event_id"] > after
    ]

    # An explicit after_id query parameter wins when both cursors are supplied.
    query_cursor = events[-2]["event_id"]
    precedence = api_client.get(
        f"/api/trips/{trip_id}/events",
        params={"follow": "false", "after_id": query_cursor},
        headers={"Last-Event-ID": str(after)},
    )
    precedence_events = parse_sse(precedence.text)
    assert [event["event_id"] for event in precedence_events] == [
        event["event_id"] for event in events if event["event_id"] > query_cursor
    ]

    invalid_cursor = api_client.get(
        f"/api/trips/{trip_id}/events",
        headers={"Last-Event-ID": "not-an-integer"},
    )
    assert invalid_cursor.status_code == 422


def test_plan_persists_across_application_restart(settings):
    app1 = create_app(settings)
    with TestClient(app1) as client1:
        data = create_trip(client1, affordable_request())
        trip_id = data["trip_id"]
        plan_id = data["plan"]["plan_id"]
        assert data["status"] == "completed"

    app2 = create_app(settings)
    with TestClient(app2) as client2:
        fetched = client2.get(f"/api/trips/{trip_id}")
        assert fetched.status_code == 200
        body = fetched.json()
        assert body["status"] == "completed"
        assert body["plan"]["plan_id"] == plan_id
        assert body["request"]["destinations"] == ["Osaka"]
        assert body["trace"]["tool_records"]
        versions = client2.get(f"/api/trips/{trip_id}/versions")
        assert [item["version"] for item in versions.json()] == [1]
