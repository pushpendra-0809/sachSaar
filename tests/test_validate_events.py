"""The events.json checker: every problem is one plain sentence naming the event and the field."""
import copy
import json
import subprocess
import sys
from pathlib import Path

from modules.timeline.validate_events import check

ROOT = Path(__file__).resolve().parent.parent

CHAT = {
    "event_id": "EV05-L6", "event_type": "message", "source_kind": "chat",
    "description": "Meena says she sent Rs 15,000", "actors": ["Meena Gupta"],
    "sender": "Meena Gupta", "receiver": None, "amount": None, "upi_id": None, "location": None,
    "event_date": "2026-03-18T10:38:00+05:30", "time_text": "18/03/26, 10:38 am", "timezone": "Asia/Kolkata",
    "time_kind": "happened", "date_precision": "exact", "confidence": 0.9,
    "source": {"evidence_id": "EV05", "file": "SYNTHETIC_caseB_chat_caller.txt", "line": 6,
               "quote": "sir 15,000 bhej diye"},
}
SMS = {
    "event_id": "EV01-R1", "event_type": "payment_debit", "source_kind": "sms",
    "description": "Rs 1,50,000 debited to fastcash22@ybl", "actors": ["SBI"],
    "sender": "AX-SBIINB", "receiver": "fastcash22@ybl", "amount": 150000, "upi_id": "fastcash22@ybl", "location": None,
    "event_date": "2026-03-18T10:36:10+05:30", "time_text": "18-03-2026 10:36:10", "timezone": "Asia/Kolkata",
    "time_kind": "recorded", "date_precision": "exact", "confidence": 1.0,
    "source": {"evidence_id": "EV01", "file": "SYNTHETIC_caseB_bank_sms.csv", "row": 1,
               "quote": "Rs 1,50,000.00 debited from A/c XX7710 to VPA fastcash22@ybl on 18-03-26."},
}


def doc(*events):
    return {"schema_version": "1.1", "events": [copy.deepcopy(e) for e in events]}


def test_a_complete_case_has_no_problems():
    assert check(doc(CHAT, SMS)) == []


def test_a_missing_field_is_named_in_plain_words():
    e = copy.deepcopy(CHAT)
    del e["source"]["file"]
    problems = check(doc(e, SMS))
    assert problems == ["EV05-L6 (chat): the source file name is missing (source.file)."]


def test_an_unknown_value_must_be_null_not_absent():
    e = copy.deepcopy(SMS)
    del e["upi_id"]
    assert check(doc(CHAT, e)) == ['EV01-R1 (sms): "upi_id" is missing. If the record has no UPI ID, write null.']


def test_a_missing_amount_key_reads_naturally():
    e = copy.deepcopy(CHAT)
    del e["amount"]
    assert check(doc(e, SMS)) == ['EV05-L6 (chat): "amount" is missing. If the record has no amount, write null.']


def test_placeholder_words_are_treated_as_guesses():
    e = copy.deepcopy(CHAT)
    e["location"] = "unknown"
    assert check(doc(e, SMS)) == ['EV05-L6 (chat): location is "unknown". Write null when a value is not in the record.']


def test_a_time_without_its_original_text_may_be_guessed():
    e = copy.deepcopy(CHAT)
    e["time_text"] = None
    assert check(doc(e, SMS)) == [
        "EV05-L6 (chat): event_date is filled in but time_text is null. Copy the time exactly as written, "
        "or set event_date to null if the record states no time."]


def test_position_must_fit_the_kind_of_source():
    e = copy.deepcopy(SMS)
    del e["source"]["row"]
    e["source"]["line"] = 1
    assert check(doc(CHAT, e)) == ["EV01-R1 (sms): the row number in the file is missing (source.row)."]


def test_a_payment_needs_a_numeric_amount():
    e = copy.deepcopy(SMS)
    e["amount"] = "Rs 1,50,000"
    assert check(doc(CHAT, e)) == ['EV01-R1 (sms): amount must be a number in rupees, like 150000, not "Rs 1,50,000".']


def test_a_case_without_bank_sms_is_reported():
    assert check(doc(CHAT)) == ["The file has no bank SMS events (source_kind \"sms\"). The amount, UPI ID and OTP "
                                "rules have nothing to compare against."]


def test_bad_time_zone_and_duplicate_ids_are_reported():
    e = copy.deepcopy(CHAT)
    e["timezone"] = "India"
    problems = check(doc(e, CHAT, SMS))
    assert 'EV05-L6 (chat): timezone "India" is not a time zone name. Use one like "Asia/Kolkata", or null.' in problems
    assert "EV05-L6: this event ID is used 2 times. Each event needs its own ID." in problems


def test_the_current_team_format_lists_what_is_missing():
    current = {"event_id": "EVT-1", "event_type": "travel", "description": "Speaker was in Delhi", "actors": ["Asha"],
               "location": "Delhi", "event_date": "2026-03-12T10:42:00+05:30", "date_precision": "exact",
               "confidence": 0.9, "review_status": "pending",
               "source": {"evidence_id": "EV-1", "transcript_id": "T1", "segment_id": "S1",
                          "quote": "main Delhi mein hoon", "start_time": 1.0, "end_time": 2.0}}
    problems = check({"schema_version": "1.0", "events": [current]})
    assert "EVT-1: source_kind is missing. Use one of: audio, call_log, chat, email, file_meta, image, sms, video." in problems
    assert "EVT-1: the source file name is missing (source.file)." in problems


def test_the_command_prints_problems_and_fails(tmp_path):
    path = tmp_path / "events.json"
    path.write_text(json.dumps(doc(CHAT)), encoding="utf-8")
    run = subprocess.run([sys.executable, "-m", "modules.timeline.validate_events", str(path)],
                         capture_output=True, text=True, cwd=ROOT)
    assert run.returncode == 1
    assert "1 problem" in run.stdout and "no bank SMS events" in run.stdout


def test_the_command_passes_a_good_file(tmp_path):
    path = tmp_path / "events.json"
    path.write_text(json.dumps(doc(CHAT, SMS)), encoding="utf-8")
    run = subprocess.run([sys.executable, "-m", "modules.timeline.validate_events", str(path)],
                         capture_output=True, text=True, cwd=ROOT)
    assert run.returncode == 0, run.stdout
    assert "No problems" in run.stdout
