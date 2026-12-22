"""Time is compared as moments. How a time is written can never cause or hide a flag."""
import pytest

from modules.timeline.time_normalizer import CHAT_FORMATS, TABLE_FORMATS, instant, parse_email_date, parse_local
from helpers import call, chat, debit, kinds


def test_same_moment_in_utc_and_ist_is_one_time_and_no_flag():
    ist = parse_local("12/03/26, 10:42 am", CHAT_FORMATS, "Asia/Kolkata")
    utc = parse_local("2026-03-12 05:12:00", TABLE_FORMATS, "UTC")
    mail = parse_email_date("Thu, 12 Mar 2026 05:12:00 +0000")
    assert ist.utc == utc.utc == mail.utc == "2026-03-12T05:12:00+00:00"
    assert ist.ist == "2026-03-12T10:42:00+05:30" and ist.raw == "12/03/26, 10:42 am"
    assert kinds(chat(1, "2026-03-12T10:42:00+05:30", "main Mumbai mein hoon"),
                 debit(1, "2026-03-12T05:12:00+00:00", place="Mumbai")) == []


def test_call_at_three_matches_a_log_kept_in_utc():
    said = lambda: chat(1, "2026-03-12T18:00:00+05:30", "maine 3 baje call kiya tha", "Caller")
    assert kinds(call(1, "2026-03-12T09:30:00+00:00"), said()) == []             # 09:30 UTC is 15:00 IST
    assert kinds(call(1, "2026-03-12T03:00:00+00:00"), said()) == ["call_time"]  # "3" in UTC, but 08:30 IST


def test_real_conflict_survives_conversion():
    assert kinds(chat(1, "2026-03-12T10:42:00+05:30", "main Delhi mein hoon"),
                 debit(1, "2026-03-12T05:14:00+00:00", place="Mumbai")) == ["location"]
    # read as text the two clocks look 5.5 hours apart; here they really are
    assert kinds(chat(1, "2026-03-12T10:42:00+05:30", "main Delhi mein hoon"),
                 debit(1, "2026-03-12T10:42:00+00:00", place="Mumbai")) == []


def test_events_across_midnight():
    assert kinds(chat(1, "2026-03-12T23:55:00+05:30", "main Delhi mein hoon"),
                 debit(1, "2026-03-13T00:05:00+05:30", place="Mumbai")) == ["location"]
    midnight = lambda: call(1, "2026-03-11T23:55:00+05:30")
    assert kinds(midnight(), chat(1, "2026-03-12T09:00:00+05:30", "maine 12 baje call kiya tha", "Caller")) == []


@pytest.mark.parametrize("raw", ["", "??", "12/03/26, 25:61 pm", "12/03/26", "kal shaam"])
def test_unreadable_times_are_missing_never_guessed(raw):
    t = parse_local(raw, CHAT_FORMATS, "Asia/Kolkata")
    assert (t.utc, t.ist, t.status, t.raw) == (None, None, "missing", raw)


def test_default_zone_is_marked_assumed_but_a_written_offset_is_exact():
    assert parse_local("12-03-2026 10:42", TABLE_FORMATS, "Asia/Kolkata", zone_confirmed=False).status == "assumed"
    assert parse_local("2026-03-12T10:42:00+05:30", TABLE_FORMATS, "UTC", zone_confirmed=False).status == "exact"


def test_order_uses_moments_not_text():
    assert instant("2026-03-12T10:42:00+05:30") < instant("2026-03-12T06:00:00Z")
