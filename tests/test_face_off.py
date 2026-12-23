"""The two facing facts at the top of a finding: exact words from the records, or nothing."""
import pytest

from ui.db import repo
from ui.screens.components import access_label, face_off, lane_name
from test_product_ui import page, screen


def faces(cid):
    events = {e.event_id: e for e in repo.load_events(cid)}
    return {f.subtype: (face_off(f, events), f, events) for f in repo.load_flags(cid)}


def facts(cid, subtype):
    face = faces(cid)[subtype][0]
    return face.stated, face.found


@pytest.mark.parametrize("case, subtype, expected", [
    ("case_b", "amount_mismatch", ("15,000", "Rs 1,50,000.00")),
    ("case_d", "amount_mismatch", ("dedh lakh", "Rs 15,000.00")),
    ("case_a", "identifier_mismatch", ("refund.hdfc@okaxis", "quickpay99@ybl")),
    ("case_c", "claim_vs_evidence_location", ("दिल्ली", "MUMBAI")),
    ("case_b", "time_conflict", ("3 baje call", "10:15, 10:40")),
    ("case_b", "claim_vs_activity", ("so raha tha", "23:50, 02:10")),
])
def test_a_contradiction_shows_both_facts(demo, case, subtype, expected):
    assert facts(demo[case], subtype) == expected


def test_words_shown_large_are_in_the_record(demo):
    for cid in demo.values():
        for face, flag, events in faces(cid).values():
            if face is None:
                continue
            stated, found = events[flag.event_ids[0]], events[flag.event_ids[1]]
            assert face.stated in stated.text
            assert face.found in found.text or all(len(t) == 5 and t[2] == ":" for t in face.found.split(", "))


@pytest.mark.parametrize("subtype", ["missing_timestamp", "possible_duplicate", "sender_header_mismatch"])
def test_findings_that_are_not_a_contradiction_have_no_facing_facts(demo, subtype):
    assert faces(demo["case_a"])[subtype][0] is None


def test_gap_is_stated_in_words(demo):
    assert faces(demo["case_b"])["amount_mismatch"][0].gap == "2 min apart"


def test_a_missing_record_gives_no_facing_facts(demo):
    _, flag, _ = faces(demo["case_b"])["amount_mismatch"]
    assert face_off(flag, {}) is None


def test_investigation_shows_the_facts_and_still_the_full_reason(demo):
    cid = demo["case_b"]
    shown = screen(page("Investigation", cid))
    assert "Rs 1,50,000.00" in shown and "2 min apart" in shown
    assert "the nearest debit is Rs 1,50,000" in shown and "not a confirmed fact" in shown


def test_dashboard_opens_a_contradiction(demo):
    at = page("Dashboard", demo["case_a"], show_samples=True)
    assert "Rs 1,50,000.00" in screen(at)
    flag = next(f for f in repo.load_flags(demo["case_b"]) if f.subtype == "amount_mismatch")
    next(b for b in at.button if b.key == f"dash_{flag.flag_key}").click().run()
    assert not at.exception
    assert (at.session_state["nav"], at.session_state["case_id"], at.session_state["flag_key"]) == \
        ("Investigation", demo["case_b"], flag.flag_key)


@pytest.mark.parametrize("bound, host, local", [
    ("localhost", "localhost:8501", True), ("localhost", "", True), ("localhost", "[::1]:8501", True),
    ("localhost", "some-words.trycloudflare.com", False), ("0.0.0.0", "localhost:8501", False),
])
def test_access_is_only_called_local_when_it_is(bound, host, local):
    text, state = access_label(bound, host)
    assert (text == "This computer only") is local and (state == "on") is local


def test_timeline_lanes_drop_only_the_synthetic_prefix():
    assert lane_name("SYNTHETIC_caseB_bank_sms.csv") == "bank_sms.csv"
    assert lane_name("WhatsApp Chat with Rahul.txt") == "WhatsApp Chat with Rahul.txt"


def test_speech_recognition_words_are_not_called_the_original_record(new_case):
    """The recording is the evidence; the transcript of it is not."""
    from ui.contracts.schemas import AsrSignals
    from ui.screens.components import reason_markup
    from conftest import make_event
    from ui.contracts.schemas import SourceRef
    from ui.extraction.regex_extractor import regex_claims
    from ui.services.engine import run_rules

    def call(text):
        e = make_event(text, event_id="EVD_A-S1", source_kind="audio", type="call_segment", sender="Speaker ?",
                       source=SourceRef(evidence_id="EVD_A", file="call.wav", audio_start=0.0, audio_end=5.0))
        e.claims = regex_claims(e)
        return e

    def debit(vpa):
        return make_event(f"Rs 900 debited to VPA {vpa}", event_id="EVD_S-R1", source_kind="sms", type="payment_debit",
                          sender="AX-HDFCBK", amount=900, vpa=vpa, time_utc="2026-03-12T05:20:00+00:00",
                          time_ist="2026-03-12T10:50:00+05:30", source=SourceRef(evidence_id="EVD_S", file="sms.csv", row=1))
    from ui.contracts.schemas import CaseSettings

    heard = call("UPI ID hai sunita dot shop at the rate ybl")
    heard.asr = AsrSignals(engine="faster-whisper", model="small", transcript_kind="asr")
    paid = debit("quickpay77@okaxis")
    (flag,) = [f for f in run_rules("CASE_T", [heard, paid], CaseSettings()) if f.subtype == "identifier_mismatch"]
    by_id = {e.event_id: e for e in (heard, paid)}
    spoken = reason_markup(flag, face_off(flag, by_id))
    assert "What speech recognition heard" in spoken and "What the record states" not in spoken
    heard.asr = None
    assert "What the record states" in reason_markup(flag, face_off(flag, by_id))
