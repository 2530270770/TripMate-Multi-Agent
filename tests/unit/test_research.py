from __future__ import annotations

from app.agents.research import ResearchBranchResult, merge_research_branches
from tests.helpers import make_place


def test_merge_research_branches_deduplicates_same_place_by_provider_id_and_address():
    first = make_place("osm:node:1", name="Osaka Castle").model_copy(
        update={"address": "1-1 Osakajo, Chuo Ward", "city": "Osaka"}
    )
    duplicate_id = make_place("osm:node:1", name="Osaka Castle").model_copy(
        update={"address": "Different formatting", "city": "Osaka"}
    )
    duplicate_address = make_place("osm:way:2", name="Osaka Castle").model_copy(
        update={"address": "1-1, Osakajo, Chuo Ward.", "city": "Osaka"}
    )
    distinct_branch = make_place("osm:node:3", name="Osaka Castle").model_copy(
        update={"address": "2-2 Osakajo, Chuo Ward", "city": "Osaka"}
    )
    merged = merge_research_branches(
        [
            ResearchBranchResult(branch="attractions", places=[first, duplicate_id]),
            ResearchBranchResult(branch="attractions", places=[duplicate_address, distinct_branch]),
        ]
    )
    assert [place.place_id for place in merged.attractions] == ["osm:node:1", "osm:node:3"]
