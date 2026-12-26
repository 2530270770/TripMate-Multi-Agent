from __future__ import annotations

from datetime import datetime, timezone

from app.agents.planner import _compact_research_payload
from app.models.travel import Place, ResearchBundle


def make_place(place_id: str, city: str, category: str) -> Place:
    return Place(
        place_id=place_id,
        name=f"地点 {place_id}",
        city=city,
        category=category,
        description="较长的地点介绍" * 20,
        tags=["文化", "步行"],
        latitude=31.2,
        longitude=121.4,
        estimated_cost=80,
        currency="CNY",
        source_name="test-provider",
        source_url="https://example.com/place",
        retrieved_at=datetime.now(timezone.utc),
    )


def test_planner_context_keeps_a_bounded_shortlist_for_each_city():
    research = ResearchBundle(
        attractions=[
            *(make_place(f"a-{index}", "上海", "attraction") for index in range(9)),
            *(make_place(f"b-{index}", "杭州", "attraction") for index in range(8)),
        ],
        restaurants=[
            *(make_place(f"r-a-{index}", "上海", "restaurant") for index in range(7)),
            *(make_place(f"r-b-{index}", "杭州", "restaurant") for index in range(6)),
        ],
    )

    compact = _compact_research_payload(research)

    attraction_counts = {}
    for place in compact["attractions"]:
        attraction_counts[place["city"]] = attraction_counts.get(place["city"], 0) + 1
    restaurant_counts = {}
    for place in compact["restaurants"]:
        restaurant_counts[place["city"]] = restaurant_counts.get(place["city"], 0) + 1

    assert attraction_counts == {"上海": 6, "杭州": 6}
    assert restaurant_counts == {"上海": 4, "杭州": 4}
    assert "latitude" not in compact["attractions"][0]
    assert "source_url" not in compact["attractions"][0]
    assert len(str(compact)) < len(str(research.model_dump(mode="json")))
