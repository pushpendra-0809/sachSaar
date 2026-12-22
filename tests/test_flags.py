"""What every flag must carry."""
import re
from pathlib import Path

import pytest

from modules.flags import run_case
from modules.timeline.models import AsrSignals, Claim
from modules.flags.scoring import score
from helpers import chat, debit, event, flags
from test_rules import CASES

CASE_DIR = Path(__file__).resolve().parent.parent / "data" / "synthetic_cases"
BLAME = re.compile(r"\b(guilt\w*|lie[sd]?|lying|liar|proves?|proof|crimin\w*|fraud\w*)\b", re.I)


@pytest.mark.parametrize("case", sorted(p.parent.name for p in CASE_DIR.glob("*/case_notes.json")))
def test_flags_point_to_real_records(case):
    r = run_case(CASE_DIR / case)
    by_id = {e.event_id: e for e in r.events}
    assert r.flags and len({f.flag_id for f in r.flags}) == len(r.flags)
    for f in r.flags:
        assert set(f.event_ids) <= set(by_id) and f.status == "open, not reviewed" and f.detected_by == "rule"
        assert 0 <= f.confidence <= 1 and f.confidence == pytest.approx(sum(s.points for s in f.confidence_steps))
        assert not BLAME.search(f.reason + f.not_shown)
        for side in (f.record_a, f.record_b):
            if side and side.event_id:
                src = by_id[side.event_id].source
                assert side.file == src.file and side.value and side.source_text == by_id[side.event_id].text
                assert side.line == src.line and side.row == src.row and side.audio_start == src.audio_start


@pytest.mark.parametrize("name", CASES)
def test_both_values_unless_it_is_one_record(name):
    (f,) = flags(*CASES[name][0])
    assert f.record_a.value and (f.record_b is None) == (name == "missing_timestamp")


def test_values_and_gap():
    (f,) = flags(chat(4, "2026-03-12T10:42:00+05:30", "main Delhi mein hoon"), debit(3, "2026-03-12T05:14:10+00:00", place="Mumbai"))
    assert (f.record_a.value, f.record_a.line, f.record_b.value, f.record_b.row) == ("Delhi", 4, "Mumbai", 3)
    assert (f.time_gap.seconds, f.time_gap.text) == (130, "2 min 10 s") and f.reason.startswith("These records disagree")


def test_score_follows_the_table():
    e = chat(1, "2026-03-12T10:42:00+05:30", "x")
    assert score("exact", [e])[0] == 0.90 and score("linked", [e])[0] == 0.70
    assumed = e.model_copy(update={"time_status": "assumed"})
    assert score("linked", [assumed, assumed])[0] == 0.55  # once per reason
    unsure = AsrSignals(engine="w", model="s", transcript_kind="asr", uncertain=True)
    worst = event(1, "audio", "2026-03-12T10:42:00+05:30", "x", asr=unsure, is_forwarded=True).model_copy(update={"time_status": "ambiguous"})
    total, steps = score("llm", [worst], [Claim(kind="location", value="x", quote="x", explicit=False, spoken=True)])
    assert total == 0.05 and sum(s.points for s in steps) == pytest.approx(0.05)
