"""Merging: one order, and no record lost."""
import random

from modules.timeline.timeline import build_timeline
from helpers import chat, debit


def test_sources_are_merged_in_order_and_undated_records_are_kept():
    tl = build_timeline([debit(1, "2026-03-12T05:14:00+00:00"), chat(2, None, "?", raw_time="25:61"), chat(1, "2026-03-12T10:42:00+05:30", "a")])
    assert [e.event_id for e in tl.timed] == ["chat-1", "sms-1"] and [e.event_id for e in tl.undated] == ["chat-2"]
    assert tl.undated[0].raw_time == "25:61" and tl.undated[0].time_status == "missing"


def test_input_order_does_not_matter():
    events = [chat(i, f"2026-03-12T10:{i % 3:02d}:00+05:30", "x") for i in range(1, 13)]
    expected = [e.event_id for e in build_timeline(events).timed]
    for seed in range(5):
        mixed = random.Random(seed).sample(events, len(events))
        assert [e.event_id for e in build_timeline(mixed).timed] == expected


def test_two_records_with_one_id_are_both_kept():
    a, b = chat(1, "2026-03-12T10:42:00+05:30", "one"), chat(1, "2026-03-12T10:43:00+05:30", "two")
    tl = build_timeline([a, b, a])
    assert [(e.event_id, e.text) for e in tl.timed] == [("chat-1", "one"), ("chat-1~2", "two")] and len(tl.notes) == 2


def test_a_file_with_far_off_dates_is_marked():
    events = [chat(1, "2026-12-03T10:00:00+05:30", "x"), debit(1, "2026-03-12T10:00:00+05:30"),
              debit(2, "2026-03-12T10:00:00+05:30").model_copy(update={"source": debit(2, None).source.model_copy(update={"evidence_id": "third"})})]
    tl = build_timeline(events)
    assert len(tl.warnings) == 1 and [e.time_status for e in tl.timed if e.source_kind == "chat"] == ["ambiguous"]
