"""Every rule: one case that must flag and one, as close as possible, that must not."""
import pytest

from modules.flags import rules
from helpers import CASE, call, chat, debit, event, file_row, flags, kinds

T = "2026-03-12T10:40:00+05:30"
T5 = "2026-03-12T10:45:00+05:30"
KYC = "Your bank KYC expires today"


def sms(n, time, text, sender="AX-MYBANK"):
    return event(n, "sms", time, text, sender, "bank_notice")


CASES = {
    "location": ([chat(1, T, "main Delhi mein hoon"), debit(1, T5, place="Mumbai")],
                 [chat(1, T, "main Mumbai mein hoon"), debit(1, T5, place="Mumbai")]),
    "amount": ([chat(1, T5, "15,000 bhej diye"), debit(1, T, amount=150000.0)],
               [chat(1, T5, "1,50,000 bhej diye"), debit(1, T, amount=150000.0)]),
    "upi_id": ([chat(1, T, "shop.one@okaxis pe bhejo", "Caller"), debit(1, T5, vpa="other22@ybl")],
               [chat(1, T, "Shop.One@okaxis pe bhejo", "Caller"), debit(1, T5, vpa="shop.one@okaxis")]),
    "otp_then_debit": ([chat(1, T, "OTP 482913 hai"), debit(1, T5, amount=500.0)],
                       [chat(1, T5, "OTP 482913 hai"), debit(1, T, amount=500.0)]),
    "missing_timestamp": ([chat(1, None, "hello", raw_time="25:61")], [chat(1, T, "hello")]),
    "repeated_sms": ([sms(1, T, "Rs 500 paid, ref 111"), sms(2, T, "Rs 500 paid, ref 111")],
                     [sms(1, T, "Rs 500 paid, ref 111"), sms(2, T, "Rs 500 paid, ref 112")]),
    "sender_id": ([sms(1, T, KYC, "VK-OTHERS")], [sms(1, T, KYC, "ax-mybank")]),
    "asleep_but_active": ([chat(1, "2026-03-12T02:10:00+05:30", "reply karo", "Caller"), chat(2, "2026-03-12T09:00:00+05:30", "main so raha tha", "Caller")],
                          [chat(1, "2026-03-12T02:10:00+05:30", "reply karo", "Asha"), chat(2, "2026-03-12T09:00:00+05:30", "main so raha tha", "Caller")]),
    "call_time": ([call(1, "2026-03-12T10:15:00+05:30"), chat(1, "2026-03-12T18:00:00+05:30", "maine 3 baje call kiya tha", "Caller")],
                  [call(1, "2026-03-12T15:20:00+05:30"), chat(1, "2026-03-12T18:00:00+05:30", "maine 3 baje call kiya tha", "Caller")]),
    "file_dates": ([file_row(1, "2026-03-12T05:00:00+00:00", "2026-03-11T05:00:00+00:00")],
                   [file_row(1, "2026-03-12T05:00:00+00:00", "2026-03-12T05:00:00+00:00")]),
    "cdr_imei_change": (
        [call(1, T, target_number="9000000001", imei="111111111111111"),
         call(2, T5, target_number="9000000001", imei="222222222222222")],
        [call(1, T, target_number="9000000001", imei="111111111111111"),
         call(2, T5, target_number="9000000001", imei="111111111111111")],
    ),
    "cdr_imsi_change": (
        [call(1, T, target_number="9800000001", imsi="404540000000001"),
         call(2, T5, target_number="9800000001", imsi="404540000000002")],
        [call(1, T, target_number="9800000001", imsi="404540000000001"),
         call(2, T5, target_number="9800000001", imsi="404540000000001")],
    ),
    "cdr_overlapping_calls": (
        [call(1, "2026-03-12T10:40:00+05:30", number="9000000001", seconds=120, target_number="9800000001"),
         call(2, "2026-03-12T10:41:00+05:30", number="9000000002", seconds=60, target_number="9800000001")],
        [call(1, "2026-03-12T10:40:00+05:30", number="9000000001", seconds=60, target_number="9800000001"),
         call(2, "2026-03-12T10:41:00+05:30", number="9000000002", seconds=60, target_number="9800000001")],
    ),
    "cdr_impossible_travel": (
        [call(1, T, target_number="9800000001", first_lat_lon="28.6139, 77.2090"),
         call(2, T5, target_number="9800000001", first_lat_lon="19.0760, 72.8777")],
        [call(1, T, target_number="9800000001", first_lat_lon="28.6139, 77.2090"),
         call(2, T5, target_number="9800000001", first_lat_lon="28.6200, 77.2100")],
    ),
    "cdr_duplicate_record": (
        [call(1, T, number="9000000001", seconds=45, direction="outgoing", target_number="9800000001"),
         call(2, T, number="9000000001", seconds=45, direction="outgoing", target_number="9800000001")],
        [call(1, T, number="9000000001", seconds=45, direction="outgoing", target_number="9800000001"),
         call(2, T5, number="9000000001", seconds=45, direction="outgoing", target_number="9800000001")],
    ),
}


def test_every_rule_has_a_pair():
    assert len(CASES) == len(rules.RULES)


@pytest.mark.parametrize("name", CASES)
def test_flags_the_disagreement(name):
    assert kinds(*CASES[name][0]) == [name]


@pytest.mark.parametrize("name", CASES)
def test_leaves_the_near_miss_alone(name):
    assert kinds(*CASES[name][1]) == []


def test_window_edges():
    said = lambda: chat(1, T, "main Delhi mein hoon")
    assert kinds(said(), debit(1, "2026-03-12T11:10:00+05:30", place="Pune")) == ["location"]
    assert kinds(said(), debit(1, "2026-03-12T11:10:01+05:30", place="Pune")) == []


def test_forwarded_and_negated_messages_are_not_statements():
    paid = lambda: debit(1, T5, place="Mumbai")
    assert kinds(chat(1, T, "main Pune mein hoon", is_forwarded=True), paid()) == []
    assert kinds(chat(1, T, "Pune mein nahi hoon, Mumbai mein hoon"), paid()) == []


def test_at_home_needs_the_home_city_from_the_notes():
    pair = lambda: [chat(1, T, "main ghar pe hoon"), debit(1, T5, place="Jaipur")]
    assert kinds(*pair()) == []
    assert kinds(*pair(), settings=CASE.model_copy(update={"home_city": "Delhi"})) == ["location"]


def test_hindi_text():
    assert kinds(chat(1, T, "मैं दिल्ली में हूँ"), debit(1, T5, place="Mumbai")) == ["location"]
    assert kinds(chat(1, T, "मैं मुंबई में हूँ"), debit(1, T5, place="Mumbai")) == []


@pytest.mark.parametrize("said, paid, expected", [
    ("1,50,000 bhej diye", 150000.0, []), ("dedh lakh bhej diye", 150000.0, []), ("5k bhej diye", 5000.0, []),
    ("pachaas hazaar bhej diye", 50000.0, []), ("1,50,000 bhej diye", 15000.0, ["amount"])])
def test_indian_amounts(said, paid, expected):
    assert kinds(chat(1, T5, said), debit(1, T, amount=paid)) == expected


@pytest.mark.parametrize("x, text", [(5, "Rs 5"), (999, "Rs 999"), (1000, "Rs 1,000"), (150000, "Rs 1,50,000"),
                                     (12345678, "Rs 1,23,45,678"), (99.5, "Rs 99.50"), (100000, "Rs 1,00,000")])
def test_rupees_are_grouped_the_indian_way(x, text):
    assert rules.rupees(x) == text


def test_call_time_matches_normalized_indian_phone_numbers():
    """CDR B-party numbers without +91 must still match +91 contacts in case_notes."""
    assert kinds(call(1, "2026-03-12T10:15:00+05:30", number="9000000001"),
                 chat(1, "2026-03-12T18:00:00+05:30", "maine 3 baje call kiya tha", "Caller")) == ["call_time"]
    assert kinds(call(1, "2026-03-12T15:15:00+05:30", number="9000000001"),
                 chat(1, "2026-03-12T18:00:00+05:30", "maine 3 baje call kiya tha", "Caller")) == []


def test_one_failing_rule_does_not_hide_the_others(monkeypatch):
    def broken(case):
        raise RuntimeError("boom")
        yield
    monkeypatch.setattr(rules, "RULES", [("RX", broken), *rules.RULES])
    from modules.timeline.timeline import build_timeline
    found, problems = rules.detect("T", build_timeline([chat(1, None, "x", raw_time="??")]).all, CASE)
    assert [f.subtype for f in found] == ["missing_timestamp"] and "RX did not finish" in problems[0]["error"]
