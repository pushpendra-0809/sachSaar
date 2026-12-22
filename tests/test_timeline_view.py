"""The investigation timeline shows the events that exist, in order, and says what is known about each."""
from ui.db import repo
from ui.review.decisions import decide, review_states
from ui.screens.timeline_view import day_groups, event_marks, timeline_markup
from test_product_ui import case_with, page, screen


def load(cid):
    events = repo.load_events(cid)
    flags = repo.load_flags(cid)
    return events, flags, review_states(cid, flags)


def test_every_timed_event_appears_once_in_time_order(demo):
    for cid in demo.values():
        events, flags, states = load(cid)
        timed = [e for e in events if e.time_utc]
        shown = [row.event for day in day_groups(timed) for row in day.rows]
        assert [e.event_id for e in shown] == [e.event_id for e in sorted(timed, key=lambda e: (e.time_utc, e.event_id))]
        assert all(day.rows for day in day_groups(timed))


def test_untimed_events_are_never_given_a_day(demo):
    events, _, _ = load(demo["case_a"])
    untimed = [e for e in events if not e.time_utc]
    assert untimed and day_groups(untimed) == []


def test_days_are_ist_calendar_days(demo):
    events, _, _ = load(demo["case_b"])
    days = day_groups([e for e in events if e.time_utc])
    assert [d.label for d in days] == ["Wed 18 Mar 2026", "Thu 19 Mar 2026"]   # 02:10 IST on the 19th is its own day


def test_marks_say_what_is_uncertain_and_what_a_person_reviewed(demo, new_case):
    events, flags, states = load(demo["case_a"])
    in_flags = {i for f in flags for i in f.event_ids}
    plain = next(e for e in events if e.time_utc and not e.needs_review and e.time_status == "exact" and e.event_id not in in_flags)
    assert event_marks(plain, flags, states) == []
    unconfirmed = case_with(new_case, b"12/03/26, 10:42 am - A: one\n")
    e, = [x for x in repo.load_events(unconfirmed) if x.time_utc]
    assert [m.text for m in event_marks(e, [], {})] == ["Time zone assumed, not confirmed"]
    events, flags, states = load(demo["case_b"])
    from ui.contracts.schemas import AsrSignals
    heard = next(e for e in events if e.source_kind == "audio").model_copy(deep=True)
    heard.asr = AsrSignals(engine="faster-whisper", model="small", transcript_kind="asr", uncertain=True,
                           uncertain_reason="avg_logprob -1.2 < -1.0")
    assert any(m.kind == "check" and "speech" in m.text.lower() for m in event_marks(heard, flags, states))
    amount = next(f for f in flags if f.subtype == "amount_mismatch")
    chat = next(e for e in events if e.event_id == amount.event_ids[0])
    (mark,) = event_marks(chat, flags, states)
    if states[amount.flag_key].status == "open":   # other tests may already have decided it
        assert mark.kind == "finding" and "not reviewed" in mark.text
    else:
        assert mark.kind == "reviewed" and amount.flag_id in mark.text
    assert not any(m.text.lower().startswith("confirmed") for e in events for m in event_marks(e, flags, states))


def test_a_decision_shows_as_reviewed(new_case):
    cid = case_with(new_case, b"12/03/26, 99:99 - A: one\n12/03/26, 10:44 am - A: main Delhi mein hoon\n")
    events, flags, states = load(cid)
    if not flags:
        return
    decide(cid, flags[0], "R", "accepted")
    events, flags, states = load(cid)
    marks = [m for e in events for m in event_marks(e, flags, states)]
    assert any(m.kind == "reviewed" for m in marks)


def test_expanded_event_shows_its_source_and_connections(demo):
    events, flags, states = load(demo["case_b"])
    amount = next(f for f in flags if f.subtype == "amount_mismatch")
    html = timeline_markup(day_groups([e for e in events if e.time_utc]), flags, states, {e.event_id: e for e in events})
    assert "SYNTHETIC_caseB_chat_caller.txt line 6" in html and "written as" in html
    assert "SYNTHETIC_caseB_bank_sms.csv row 1" in html and amount.flag_id in html
    assert "<script" not in html


def test_evidence_text_is_escaped(new_case):
    cid = case_with(new_case, b"12/03/26, 10:42 am - A: <img src=x onerror=alert(1)> hi\n")
    events, flags, states = load(cid)
    html = timeline_markup(day_groups(events), flags, states, {e.event_id: e for e in events})
    assert "<img" not in html and "&lt;img" in html


def test_timeline_tab_renders_and_filters_by_event_type(demo):
    at = page("Investigation", demo["case_b"])
    assert not at.exception
    shown = screen(at)
    assert "Wed 18 Mar 2026" in shown and "Thu 19 Mar 2026" in shown
    kinds = next(m for m in at.multiselect if m.label == "Event type")
    kinds.set_value(["call"]).run()
    shown = screen(at)
    assert not at.exception and "Call log" in shown and "Meena Gupta" not in shown.split("Wed 18 Mar 2026", 1)[-1]


def test_row_marks_are_short_and_the_full_reason_is_in_the_details(demo):
    events, flags, states = load(demo["case_b"])
    for e in events:
        for m in event_marks(e, flags, states):
            assert len(m.short) <= 18, m.short
    sms = next(e for e in events if e.event_id == next(f for f in flags if f.subtype == "amount_mismatch").event_ids[1])
    html = timeline_markup(day_groups([sms]), flags, states, {e.event_id: e for e in events})
    assert all(m.text in html for m in event_marks(sms, flags, states))
