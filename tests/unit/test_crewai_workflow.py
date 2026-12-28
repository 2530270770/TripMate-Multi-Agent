from app.crewai_workflow import split_csv


def test_split_csv_trims_and_drops_empty_values() -> None:
    assert split_csv("food, history, , nature ") == ["food", "history", "nature"]


def test_split_csv_handles_none_and_empty_string() -> None:
    assert split_csv(None) == []
    assert split_csv("") == []
