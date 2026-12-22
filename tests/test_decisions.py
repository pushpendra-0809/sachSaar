import pytest

from ui.decisions import flag_key, latest, record


def test_key_ignores_flag_numbers_and_event_order():
    assert flag_key("C", "amount", ["b", "a"]) == flag_key("C", "amount", ["a", "b"])


def test_latest_decision_wins_and_history_is_kept(tmp_path):
    key = flag_key("CASE-B", "amount", ["EV05-L6", "EV01-R1"])
    record("CASE-B", key, "accepted", "Reviewer 1", "", store=tmp_path)
    record("CASE-B", key, "rejected", "Reviewer 1", "different payment", store=tmp_path)
    assert latest("CASE-B", store=tmp_path)[key]["decision"] == "rejected"
    assert len((tmp_path / "CASE-B.jsonl").read_text().splitlines()) == 2


def test_a_rejection_needs_a_note_and_a_reviewer(tmp_path):
    with pytest.raises(ValueError, match="note"):
        record("C", "k", "rejected", "Reviewer 1", " ", store=tmp_path)
    with pytest.raises(ValueError, match="reviewer"):
        record("C", "k", "accepted", "", "", store=tmp_path)
