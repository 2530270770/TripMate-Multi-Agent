from __future__ import annotations

import json
from pathlib import Path

from frontend.api_client import parse_sse_events, split_list


def test_split_list_handles_common_separators_and_dedupes():
    assert split_list("动漫, 美食，自然、历史\n动漫") == ["动漫", "美食", "自然", "历史"]
    assert split_list("") == []
    assert split_list(" , \n") == []


def test_parse_sse_events():
    payload = {"event_id": 1, "trip_id": "t1", "type": "plan_created", "message": "Plan"}
    text = f"event: plan_created\ndata: {json.dumps(payload)}\n\n: keep-alive\n\n"
    events = parse_sse_events(text)
    assert len(events) == 1
    assert events[0]["_event"] == "plan_created"
    assert events[0]["trip_id"] == "t1"
    assert parse_sse_events("") == []
    assert parse_sse_events("event: x\ndata: not-json\n\n") == []


def test_streamlit_app_renders_without_exception():
    from streamlit.testing.v1 import AppTest

    script = Path(__file__).resolve().parents[2] / "frontend" / "app.py"
    app = AppTest.from_file(str(script), default_timeout=30)
    app.run()
    assert not app.exception
    assert app.title[0].value.startswith("🧭 TripMate")
    # request form and submit button are present
    assert any(button.label == "生成行程" for button in app.button)


def test_streamlit_ui_submits_request_and_renders_plan(monkeypatch):
    from streamlit.testing.v1 import AppTest

    import frontend.api_client as api_client

    plan = {
        "plan_id": "p1",
        "request": None,
        "daily_itineraries": [
            {
                "date": "2026-05-01",
                "city": "Osaka",
                "notes": None,
                "warnings": [],
                "daily_cost_estimate": "120",
                "items": [
                    {
                        "date": "2026-05-01",
                        "place": {
                            "place_id": "osaka_castle",
                            "name": "大阪城",
                            "city": "Osaka",
                            "category": "attraction",
                            "tags": ["历史"],
                            "source_name": "TripMate mock fixture catalog",
                            "source_url": None,
                            "retrieved_at": "2026-05-01T00:00:00Z",
                            "data_origin": "mock",
                        },
                        "start_time": "09:00:00",
                        "end_time": "10:00:00",
                        "activity_description": "参观大阪城",
                        "estimated_cost": "120",
                        "currency": "CNY",
                        "transport_cost": "0",
                        "transport_from_previous": None,
                        "travel_duration_from_previous_minutes": None,
                        "warnings": [],
                    }
                ],
            }
        ],
        "cost_breakdown": {
            "attractions": "120",
            "food": "0",
            "transport": "0",
            "accommodation": "0",
            "other": "0",
            "total": "120",
        },
        "total_estimated_cost": "120",
        "budget_cap": "1000",
        "remaining_budget": "880",
        "currency": "CNY",
        "budget_basis": "total",
        "review_status": "passed",
        "issues": [],
        "warnings": ["部分数据来自 Mock"],
        "provenance": [],
        "summary": "2 天行程",
        "plan_version": 1,
    }
    trip = {
        "trip_id": "trip-ui-1",
        "thread_id": "trip-ui-1",
        "status": "completed",
        "request": None,
        "plan": plan,
        "review": {
            "passed": True,
            "issues": [],
            "summary": "ok",
            "reviewer": "combined",
            "checked_at": "2026-05-01T00:00:00Z",
        },
        "warnings": ["部分数据来自 Mock"],
        "pending_input": None,
        "final_response": {"status": "completed", "summary": "完成"},
        "error": None,
        "trace": {"agent_records": [], "tool_records": []},
        "plan_version": 1,
        "created_at": "2026-05-01T00:00:00Z",
        "updated_at": "2026-05-01T00:00:00Z",
    }
    calls: dict = {}

    def fake_create_trip(base_url, payload, *, background=False):
        calls["payload"] = payload
        calls["background"] = background
        return trip

    monkeypatch.setattr(api_client, "create_trip", fake_create_trip)
    monkeypatch.setattr(api_client, "fetch_events", lambda base_url, trip_id: [])
    monkeypatch.setattr(api_client, "fetch_versions", lambda base_url, trip_id: [])

    script = Path(__file__).resolve().parents[2] / "frontend" / "app.py"
    app = AppTest.from_file(str(script), default_timeout=30)
    app.run()
    next(button for button in app.button if button.label == "生成行程").click().run()
    assert not app.exception
    assert calls["background"] is True
    assert calls["payload"]["request"]["destinations"] == ["Osaka", "Kyoto"]
    assert calls["payload"]["request"]["budget_basis"] == "per_person"
    assert any("每日行程" in item.value for item in app.markdown)
    assert any("大阪城" in item.value for item in app.markdown)
