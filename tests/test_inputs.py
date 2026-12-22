"""Raw folders, the app's events.json and the team repository's events.json."""
import json
from pathlib import Path

import pytest

import modules.flags.run as command
from modules.flags import run_case, run_events

ROOT = Path(__file__).resolve().parent.parent
TEAM = {"event_id": "EVT-1", "event_type": "travel", "description": "Speaker was in Delhi", "actors": ["Asha"], "location": "Delhi",
        "event_date": "2026-03-12T10:42:00+05:30", "date_precision": "exact", "confidence": 0.9, "review_status": "pending",
        "source": {"evidence_id": "EV-1", "transcript_id": "T1", "segment_id": "S1", "quote": "main Delhi mein hoon", "start_time": 1.0, "end_time": 2.0}}


def folder(tmp_path, notes=None):
    case = tmp_path / "case"
    case.mkdir()
    (case / "chat.txt").write_text("12/03/26, 10:42 am - Asha: main Delhi mein hoon\n12/03/26, 25:61 pm - Asha: haan\n", encoding="utf-8")
    (case / "sms.csv").write_text("datetime,sender,body\n2026-03-12 05:14:00,AX-MYBANK,Rs 100.00 spent on Card at SHOP MUMBAI on 12-03-26\n", encoding="utf-8")
    if notes is not None:
        (case / "case_notes.json").write_text(json.dumps(notes), encoding="utf-8")
    return case


def test_stated_zone_is_exact_and_default_zone_is_assumed(tmp_path):
    notes = {"account_holder": "Asha", "sources": {"chat.txt": {"kind": "chat", "timezone": "Asia/Kolkata"},
                                                    "sms.csv": {"kind": "sms", "default_timezone": "UTC"}}}
    r = run_case(folder(tmp_path, notes))
    status = {e.source.file: (e.time_status, e.time_utc) for e in r.timeline.timed}
    assert status == {"chat.txt": ("exact", "2026-03-12T05:12:00+00:00"), "sms.csv": ("assumed", "2026-03-12T05:14:00+00:00")}
    assert [f.subtype for f in r.flags] == ["location", "missing_timestamp"]
    assert r.flags[0].confidence == 0.55 and "assumed" in r.flags[0].confidence_steps[1].why


def test_no_notes_still_works_and_says_what_is_assumed(tmp_path):
    r = run_case(folder(tmp_path), default_zone="UTC")
    assert {e.time_status for e in r.timeline.timed} == {"assumed"} and r.timeline.timed[0].time_utc == "2026-03-12T05:14:00+00:00"
    assert any("No case_notes.json" in n for n in r.notes)


def test_unusable_files_are_listed_and_the_rest_is_used(tmp_path):
    case = folder(tmp_path, {"sources": {"gone.txt": {"kind": "chat"}, "sms.csv": {"kind": "sms", "timezone": "Mars/Base"}}})
    (case / "photo.xyz").write_bytes(b"x")
    (case / "call.wav").write_bytes(b"not transcribed")
    r = run_case(case)
    assert {p["file"] for p in r.problems} == {"gone.txt", "sms.csv", "photo.xyz", "call.wav"} and len(r.events) == 2


def test_answer_key_is_never_read(tmp_path):
    case = folder(tmp_path)
    (case / "ground_truth.json").write_text("not even json")
    assert run_case(case).problems == []


def test_app_events_give_the_same_flags_as_the_raw_files():
    raw = run_case(ROOT / "data" / "synthetic_cases" / "case_a")
    records = [{**e.model_dump(mode="json"), "time_status": e.time_status} for e in raw.events]
    again = run_events(records, json.loads((ROOT / "data/synthetic_cases/case_a/case_notes.json").read_text(encoding="utf-8")))
    assert [f.model_dump() for f in again.flags] == [f.model_dump() for f in raw.flags]


def test_app_word_for_assumed_and_bad_records():
    e = run_case(ROOT / "data" / "synthetic_cases" / "case_a").timeline.timed[0].model_dump(mode="json")
    r = run_events([{**e, "time_status": "assumed_zone"}, {"event_id": "x"}, "text"])
    assert r.events[0].time_status == "assumed" and len(r.problems) == 2 and r.problems[1]["record"] == "text"


@pytest.mark.parametrize("change, status", [
    ({}, "exact"), ({"event_date": "2026-03-12T10:42:00"}, "assumed"), ({"event_date": "2026-03-12T00:00:00+05:30"}, "ambiguous"),
    ({"date_precision": "relative"}, "ambiguous"), ({"event_date": None}, "missing")])
def test_team_events_keep_their_doubts(change, status):
    r = run_events({"schema_version": "1.0", "events": [{**TEAM, **change}]})
    (e,) = r.events
    assert e.time_status == status and e.source.label() == "evidence EV-1 1.0s to 2.0s" and r.problems == []
    assert not e.time_utc or "not provided" in e.raw_time


def test_team_events_are_compared_and_the_missing_fields_are_named():
    notes = {"account_holder": "Asha", "evidence_files": {"EV-1": "call.wav"}}
    r = run_events({"events": [TEAM]}, notes)
    assert r.events[0].source.file == "call.wav" and [c.value for c in r.events[0].claims] == ["Delhi"]
    assert any("not provided" in n for n in r.notes)


def test_command_writes_both_files_the_same_way_every_time(tmp_path):
    outs = [tmp_path / "one", tmp_path / "two"]
    for out in outs:
        assert command.main([str(ROOT / "data/synthetic_cases/case_a"), "--out", str(out)]) == 0
    timeline, found = (json.loads((outs[0] / n).read_text(encoding="utf-8")) for n in ("timeline.json", "flags.json"))
    assert len(timeline["events"]) + len(timeline["undated"]) == 81 and len(timeline["undated"]) == 1 and found["flags"]
    for n in ("timeline.json", "flags.json"):
        assert (outs[0] / n).read_bytes() == (outs[1] / n).read_bytes()


def test_command_refuses_bad_input_and_never_writes_into_the_evidence(tmp_path, capsys):
    assert command.main([str(tmp_path / "nothing"), "--out", str(tmp_path / "o")]) == 2
    case = folder(tmp_path)
    assert command.main([str(case), "--out", str(case / "out")]) == 2 and not (case / "out").exists()
    (tmp_path / "bad.json").write_text("{")
    assert command.main([str(tmp_path / "bad.json"), "--out", str(tmp_path / "o")]) == 2 and not (tmp_path / "o").exists()
