"""The deterministic rules. No AI. Times are compared only as moments in UTC, so the same moment written in
UTC and in IST can never look like a disagreement.

A rule is a generator that takes a CaseView and yields Findings. detect() runs them all in a fixed order; if one
fails, it is reported and the others still run. To add a rule, append it to RULES.
"""
from __future__ import annotations

import math
import re
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Callable, Iterator, Optional

from rapidfuzz import fuzz

from modules.flags.claims import NEGATION
from modules.flags.flags import Flag, Record, TimeGap, gap_between, record, span
from modules.timeline.models import CaseSettings, Claim, Event
from modules.flags.places import canonical
from modules.flags.scoring import score
from modules.flags.spoken import may_be_same_id
from modules.timeline.time_normalizer import IST, instant, ist_label

SETTINGS = {
    "R1_location": {"window_min": 30},
    "R2_amount": {"before_min": 30, "after_min": 5, "tolerance_rs": 1},
    "R3_upi_id": {"lookback_min": 60},
    "R4_otp_then_debit": {"window_min": 10},
    "R5_missing_time": {},
    "R6_repeated_sms": {"window_s": 60, "min_similarity": 0.95, "same_numbers": True},
    "R7_sender_id": {},
    "R8_asleep_but_active": {"lookback_h": 12, "night_hours_ist": "23:00-06:00"},
    "R9_call_time": {"lookback_h": 48, "tolerance_min": 60},
    "R10_file_dates": {},
    "R11_cdr_imei_change": {},
    "R12_cdr_imsi_change": {},
    "R13_cdr_overlapping_calls": {"min_overlap_s": 30},
    "R14_cdr_impossible_travel": {"min_distance_km": 50, "max_speed_kmh": 250},
    "R15_cdr_duplicate_record": {},
}
HOME = re.compile(r"\b(ghar\s*(?:pe|par|mein|me)|at\s+home)\b|घर\s*(?:पे|पर|में)", re.I)
PHONE = re.compile(r"\+?\d[\d\s-]{6,}")
NUMBERS = re.compile(r"\d+")
LAT_LON = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*[,/\s]\s*(-?\d+(?:\.\d+)?)\s*$")
NIGHT = {23, 0, 1, 2, 3, 4, 5}
SEPARATE = "These records disagree: "


def _phone_key(raw: str) -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    if re.fullmatch(r"\d+\.0+", s):
        s = s.split(".", 1)[0]
    digits = re.sub(r"\D", "", s)
    if not digits or len(digits) < len(re.sub(r"[\s+\-()]", "", s)):
        return s.lower()
    if len(digits) == 12 and digits.startswith("91"):
        return digits[2:]
    if len(digits) == 11 and digits.startswith("0"):
        return digits[1:]
    return digits


def _same_phone(a: str, b: str) -> bool:
    if not a or not b:
        return False
    return a.strip() == b.strip() or _phone_key(a) == _phone_key(b)


def _parse_lat_lon(raw: str) -> Optional[tuple[float, float]]:
    m = LAT_LON.match(str(raw or "").strip())
    if not m:
        return None
    lat, lon = float(m.group(1)), float(m.group(2))
    if (lat == 0.0 and lon == 0.0) or not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    return lat, lon


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(min(1.0, a)))


def _call_groups(case: CaseView) -> dict[str, list[Event]]:
    """Group timed call-log events by target line (or source file) in chronological order."""
    groups: dict[str, list[Event]] = {}
    for e in case.calls:
        key = str(e.meta.get("target_number") or e.source.evidence_id or e.source.file)
        groups.setdefault(key, []).append(e)
    for evs in groups.values():
        evs.sort(key=lambda e: (case.at(e), e.source.row or 0, e.event_id))
    return groups


def _is_voice_call(e: Event) -> bool:
    direction = str(e.meta.get("direction") or "").strip().lower()
    call_type = str(e.meta.get("call_type") or "").strip().upper()
    service = str(e.meta.get("service_type") or "").strip().lower()
    if direction.startswith("sms") or "forward" in direction or call_type in {"SMT", "SMO", "SMS-IN", "SMS-OUT", "CF", "CALL-FORWARDING"}:
        return False
    if service and service not in {"voice", "call"}:
        return False
    return int(e.meta.get("duration_s") or 0) > 0


@dataclass(frozen=True)
class Finding:
    type: str
    subtype: str
    a: Record
    b: Optional[Record]
    events: list[Event]
    reason: str
    not_shown: str
    kind: str = "linked"  # the scoring table's starting row
    claims: tuple[Claim, ...] = ()


class ByTime:
    """Records that can be asked for by time. Same answer, same order as testing every record; only quicker."""

    def __init__(self, events: list[Event], moments: dict[int, datetime]) -> None:
        self.events = events
        self.order = sorted(range(len(events)), key=lambda i: moments[id(events[i])])
        self.times = [moments[id(events[i])] for i in self.order]

    def between(self, first: datetime, last: datetime) -> list[tuple[int, Event]]:
        """(place in the list, record) for every record from first to last, both included."""
        found = self.order[bisect_left(self.times, first):bisect_right(self.times, last)]
        return [(i, self.events[i]) for i in sorted(found)]


@dataclass
class CaseView:
    """The merged events, sliced the ways the rules need. Rules read it and never change it."""
    events: list[Event]
    settings: CaseSettings
    problems: list[dict] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.holder = self.settings.account_holder
        timed = [e for e in self.events if e.time_utc]
        self.timed = timed
        self.moments = {id(e): instant(e.time_utc) for e in timed}
        self.talk = [
            e for e in timed
            if (e.source_kind == "chat" and e.type == "message")
            or is_speech(e)
            or (e.source_kind in ("text", "docx", "pdf") and e.claims)
        ]
        self.holder_talk = [e for e in self.talk if self.holder and e.sender == self.holder and not e.is_forwarded]
        self.sms = [e for e in timed if e.source_kind == "sms"]
        self.debits = [e for e in self.sms if e.type == "payment_debit"]
        self.calls = [e for e in timed if e.source_kind == "call_log"]
        self.debits_by_time = ByTime(self.debits, self.moments)
        self.sms_by_time = ByTime(self.sms, self.moments)
        self.calls_by_time = ByTime(self.calls, self.moments)
        self._timed_by_time: Optional[ByTime] = None

    def at(self, e: Event) -> datetime:
        return self.moments[id(e)]

    @property
    def timed_by_time(self) -> ByTime:
        if self._timed_by_time is None:
            self._timed_by_time = ByTime(self.timed, self.moments)
        return self._timed_by_time

    def numbers(self, e: Event, kind: str) -> Iterator[tuple[Claim, float]]:
        for c in claims_of(e, kind):
            try:
                value = float(c.value)
            except ValueError:
                value = math.nan
            if math.isfinite(value):
                yield c, value
            else:
                self.problem(e, f"the {kind} value \"{c.value}\" is not a number, so it was not checked")

    def problem(self, e: Event, what: str) -> None:
        self.problems.append({"file": e.source.file, "error": f"{e.source.label()}: {what}"})


def is_speech(e: Event) -> bool:
    """Something heard in a recording: a call, or the sound of a video. Text seen in a video is not speech."""
    return e.source_kind == "audio" or (e.source_kind == "video" and e.type == "call_segment")


def claims_of(e: Event, kind: str) -> list[Claim]:
    return [c for c in e.claims if c.kind == kind]


def when(e: Event) -> str:
    return ist_label(e.time_utc)


def rupees(x: float) -> str:
    """Indian grouping: 150000 is Rs 1,50,000."""
    whole, _, paise = f"{x:.2f}".partition(".")
    head, tail = whole[:-3], whole[-3:]
    groups = []
    while head:
        groups.insert(0, head[-2:])
        head = head[:-2]
    return "Rs " + ",".join([*groups, tail]) + (f".{paise}" if paise != "00" else "")


def location(case: CaseView) -> Iterator[Finding]:
    """R1: the city someone says they are in, against the city of a card payment."""
    s = case.settings
    window = timedelta(minutes=SETTINGS["R1_location"]["window_min"])
    home = canonical(s.home_city) or s.home_city.strip()
    last4 = s.account_last4.strip()
    for said in case.holder_talk:
        places = claims_of(said, "location")
        if home and not places:
            at_home = HOME.search(said.text)
            if at_home and not NEGATION.search(said.text):
                places = [Claim(kind="location", value=home, quote=at_home.group(0))]
        for c in places:
            for _, paid in case.debits_by_time.between(case.at(said) - window, case.at(said) + window):
                if not paid.place or paid.place == c.value:
                    continue
                other = " The SMS does not show the account number in the case notes." if last4 and last4 not in paid.text else ""
                yield Finding(
                    "claim_vs_evidence", "location", record(said, "stated location", c.value),
                    record(paid, "card payment location", paid.place), [said, paid],
                    f"{SEPARATE}{case.holder} states \"{c.quote}\" (location: {c.value}) at {when(said)}, and a card "
                    f"payment is recorded in {paid.place} at {when(paid)}.",
                    "A payment's city does not show where the account holder was. Someone else may have used the card, "
                    "or the shop may be registered in another city." + other, claims=(c,))


def amount(case: CaseView) -> Iterator[Finding]:
    """R2: the amount someone says they sent, against the nearest debit."""
    p = SETTINGS["R2_amount"]
    for said in case.holder_talk:
        for c, claimed in case.numbers(said, "amount_sent"):
            near = [d for _, d in case.debits_by_time.between(case.at(said) - timedelta(minutes=p["before_min"]),
                                                              case.at(said) + timedelta(minutes=p["after_min"]))
                    if d.amount is not None]
            if not near or any(abs(d.amount - claimed) < p["tolerance_rs"] for d in near):
                continue
            paid = min(near, key=lambda d: abs(case.at(d) - case.at(said)))
            yield Finding(
                "claim_vs_evidence", "amount", record(said, "stated amount", rupees(claimed)),
                record(paid, "debited amount", rupees(paid.amount)), [said, paid],
                f"{SEPARATE}{case.holder} says {rupees(claimed)} was sent (\"{c.quote}\") at {when(said)}, and the "
                f"nearest debit is {rupees(paid.amount)} at {when(paid)}.",
                "The debit may be a different payment. Other accounts and payment apps are not in the evidence.", claims=(c,))


def upi_id(case: CaseView) -> Iterator[Finding]:
    """R3: the UPI ID given in the conversation, against the UPI ID of the first payment after it.

    Only the first debit after a mention is compared: that is the payment the instruction was about. Later payments
    to shops or other people within the hour are not evidence that the given ID was not the one paid.
    """
    lookback = timedelta(minutes=SETTINGS["R3_upi_id"]["lookback_min"])
    first: dict[str, tuple[Event, list]] = {}
    with_id = ByTime([d for d in case.debits if d.vpa], case.moments)
    for e in case.talk:
        for c in claims_of(e, "upi_id"):
            after = [d for _, d in with_id.between(case.at(e), case.at(e) + lookback)]
            if after:
                d = min(after, key=case.at)
                first.setdefault(d.event_id, (d, []))[1].append((e, c))
    for paid, recent in first.values():
        if any(c.value.lower() == paid.vpa.lower() or (c.spoken and may_be_same_id(c.value, paid.vpa)) for _, c in recent):
            continue
        said, c = max(recent, key=lambda ec: case.at(ec[0]))
        yield Finding(
            "claim_vs_evidence", "upi_id", record(said, "UPI ID given", c.value), record(paid, "UPI ID paid", paid.vpa),
            [said, paid],
            f"{SEPARATE}UPI ID {c.value} is given at {when(said)}, and the debit at {when(paid)} went to {paid.vpa}.",
            "Who controls either UPI ID is not known from these records."
            + (" The first ID was read aloud and is written as heard, so check its spelling." if c.spoken else ""), claims=(c,))


def otp_then_debit(case: CaseView) -> Iterator[Finding]:
    """R4: an OTP is shared and money leaves the account soon after. A sequence to check, not a disagreement."""
    window = timedelta(minutes=SETTINGS["R4_otp_then_debit"]["window_min"])
    holder = {id(e) for e in case.holder_talk}
    speakers = case.holder_talk + [e for e in case.talk if is_speech(e) and id(e) not in holder]
    otp_sms = [s for s in case.sms if s.type == "otp_sms"]
    for said in speakers:
        for c in claims_of(said, "otp_shared"):
            after = [d for _, d in case.debits_by_time.between(case.at(said), case.at(said) + window)]
            if not after:
                continue
            paid = min(after, key=case.at)
            sms = [s for s in otp_sms if c.value in s.text.replace(" ", "")][:1]
            debit = rupees(paid.amount) if paid.amount is not None else "an amount that could not be read"
            yield Finding(
                "pattern", "otp_then_debit", record(said, "OTP shared", c.value), record(paid, "debited amount", debit),
                [said, paid, *sms],
                f"These records should be checked together: an OTP ({c.value}) is shared at {when(said)}, and "
                f"{debit} is debited at {when(paid)}."
                + (f" The same OTP is in {sms[0].source.label()}." if sms else ""),
                "The SMS does not show whether this OTP approved this debit.", claims=(c,))


def needs_a_time(e: Event) -> bool:
    """Documents, structured exports and photos often carry no timestamp per item. Keep them undated without a flag."""
    return e.source_kind not in (
        "image", "pdf", "video", "docx", "xml", "sql", "sqlite", "json", "text", "zip", "log",
    ) or is_speech(e)


def missing_time(case: CaseView) -> Iterator[Finding]:
    """R5: one finding per record, but one per recording when none of its segments has a clock time."""
    timed_files = {e.source.evidence_id for e in case.timed}
    whole: dict[str, list[Event]] = {}
    for e in case.events:
        if is_speech(e) and e.source.evidence_id not in timed_files:
            whole.setdefault(e.source.evidence_id, []).append(e)
    for e in case.events:
        if e.time_utc is not None or not needs_a_time(e):
            continue
        group = whole.get(e.source.evidence_id, [e]) if is_speech(e) else [e]
        if e is not group[0]:
            continue
        written = e.raw_time.strip(" ?")
        what = (f"none of the {len(group)} segments of {e.source.file} has a readable clock time" if len(group) > 1
                else f"{e.source.label()} has no readable date and time")
        yield Finding(
            "missing_timestamp", "missing_timestamp", record(e, "time as written", written or "(empty)"), None, group,
            f"This record cannot be compared by time: {what}"
            + (f" (written as \"{written}\")." if written else ".") + " It is kept in the undated list.",
            "When this happened. Check the original export or the device.", kind="exact")


def repeated_sms(case: CaseView) -> Iterator[Finding]:
    """R6: the same SMS more than once. Every number must match, or it is two payments."""
    p = SETTINGS["R6_repeated_sms"]
    grouped: set[str] = set()
    for i, a in enumerate(case.sms):
        if a.event_id in grouped:
            continue
        window = timedelta(seconds=p["window_s"])
        copies = [b for j, b in case.sms_by_time.between(case.at(a) - window, case.at(a) + window)
                  if j > i and b.event_id not in grouped and a.sender == b.sender
                  and NUMBERS.findall(a.text) == NUMBERS.findall(b.text)
                  and fuzz.ratio(a.text, b.text) / 100 >= p["min_similarity"]]
        if copies:
            group = [a, *copies]
            grouped.update(e.event_id for e in group)
            yield Finding(
                "possible_duplicate", "repeated_sms", record(a, "SMS text", a.text), record(copies[0], "SMS text", copies[0].text),
                group,
                f"These records repeat each other: {', '.join(e.source.label() for e in group)} hold the same SMS from "
                f"{a.sender}. Count it once unless the bank confirms more than one.",
                "Whether the bank sent it more than once, or the export repeated it.")


def sender_id(case: CaseView) -> Iterator[Finding]:
    """R7: an SMS that mentions the bank, from a sender that is not on the bank's list in the case notes."""
    known = sorted({h.upper() for h in case.settings.known_bank_sender_headers})
    words = [w.lower() for w in case.settings.bank_keywords] or ["bank"]
    for s in case.sms:
        if not known or s.sender.upper() in known or not any(w in s.text.lower() for w in words):
            continue
        phone = bool(PHONE.fullmatch(s.sender.strip()))
        yield Finding(
            "metadata_mismatch", "sender_id", record(s, "sender of the SMS", s.sender or "(empty)"),
            Record(what="bank sender IDs in the case notes", value=", ".join(known), file="case_notes.json"), [s],
            f"{SEPARATE}an SMS that mentions the bank came from \"{s.sender}\", and the case notes list only "
            f"{', '.join(known)}.",
            "Whether the message is genuine. The list may be incomplete"
            + (", and a personal message can also mention a bank." if phone else "."), kind="linked" if phone else "exact")


def asleep_but_active(case: CaseView) -> Iterator[Finding]:
    """R8: "I was asleep", and the same person was active that night."""
    lookback = timedelta(hours=SETTINGS["R8_asleep_but_active"]["lookback_h"])
    for said in case.talk:
        who = said.sender.strip()
        if not who or who == "?" or who.lower().startswith("speaker "):
            continue
        number = case.settings.contacts.get(who)
        for c in claims_of(said, "asleep_or_away"):
            active = [e for _, e in case.timed_by_time.between(case.at(said) - lookback, case.at(said))
                      if e is not said and case.at(e) < case.at(said) and case.at(e).astimezone(IST).hour in NIGHT
                      and (e.sender == who or (number and _same_phone(str(e.meta.get("number") or ""), number)))]
            if active:
                times = ", ".join(when(e) for e in active[:4])
                yield Finding(
                    "claim_vs_evidence", "asleep_but_active", record(said, "statement", c.quote),
                    record(active[0], "recorded activity", times), [said, *active[:4]],
                    f"{SEPARATE}{who} says \"{c.quote}\" at {when(said)}, and {len(active)} record(s) show activity "
                    f"from the same sender during the night: {times}.",
                    "Who was holding the phone at those times.", claims=(c,))


def _near(local: datetime, hour: int, tolerance: timedelta) -> bool:
    """"At 3" may be 03:00 or 15:00, on the day before, the same day or the day after (23:50 is near 12)."""
    return any(abs(local - (local.replace(hour=h, minute=0, second=0) + timedelta(days=d))) <= tolerance
               for h in (hour % 12, hour % 12 + 12) for d in (-1, 0, 1))


def call_time(case: CaseView) -> Iterator[Finding]:
    """R9: "I called at 3", against the call log."""
    p = SETTINGS["R9_call_time"]
    for said in case.talk:
        number = case.settings.contacts.get(said.sender)
        for c, hour in case.numbers(said, "call_time"):
            calls = [e for _, e in case.calls_by_time.between(case.at(said) - timedelta(hours=p["lookback_h"]), case.at(said))
                     if number and _same_phone(str(e.meta.get("number") or ""), number) and e.meta.get("duration_s", 0) > 0]
            if not calls or any(_near(case.at(e).astimezone(IST), int(hour), timedelta(minutes=p["tolerance_min"])) for e in calls):
                continue
            times = ", ".join(when(e) for e in calls)
            yield Finding(
                "time_conflict", "call_time", record(said, "stated call time", f"{c.value} o'clock"),
                record(calls[0], "logged call time", times), [said, *calls],
                f"{SEPARATE}{said.sender} says the call was at {c.value} o'clock (\"{c.quote}\"), and the call log shows "
                f"answered calls with {number} at {times}.",
                "Calls from other numbers or apps are not in the evidence.", claims=(c,))


def file_dates(case: CaseView) -> Iterator[Finding]:
    """R10: a file or document whose metadata says it was modified before it was created."""
    for e in case.events:
        created, modified = e.meta.get("created_utc"), e.meta.get("modified_utc")
        if e.type != "file_created" or not created or not modified:
            continue
        try:
            earlier = instant(modified) < instant(created)
        except (TypeError, ValueError):
            case.problem(e, f"the file dates \"{created}\" and \"{modified}\" cannot be read, so they were not checked")
            continue
        if earlier:
            yield Finding(
                "metadata_mismatch", "file_dates", record(e, "created", ist_label(created)),
                record(e, "modified", ist_label(modified)), [e],
                f"{SEPARATE}{e.meta.get('file_name') or 'the file'} is listed as modified at {ist_label(modified)}, before "
                f"it was created at {ist_label(created)}.",
                "Why the dates differ. Copying or downloading a file often resets the created date.", kind="exact")


def cdr_imei_change(case: CaseView) -> Iterator[Finding]:
    """R11: the same line is logged on a different device IMEI in consecutive CDR records."""
    for evs in _call_groups(case).values():
        prev: Optional[Event] = None
        prev_imei = ""
        for e in evs:
            imei = str(e.meta.get("imei") or "").strip()
            if not imei:
                continue
            if prev is not None and imei != prev_imei:
                yield Finding(
                    "metadata_mismatch", "cdr_imei_change",
                    record(prev, "device IMEI", prev_imei),
                    record(e, "device IMEI", imei),
                    [prev, e],
                    f"{SEPARATE}the line is logged on IMEI {prev_imei} at {when(prev)}, and on a different IMEI {imei} "
                    f"at {when(e)}.",
                    "Whether the account holder switched handsets, used a dual-SIM device, or someone else placed the "
                    "SIM in another phone.", kind="exact")
            prev, prev_imei = e, imei


def cdr_imsi_change(case: CaseView) -> Iterator[Finding]:
    """R12: the same line is logged with a different SIM IMSI in consecutive CDR records."""
    for evs in _call_groups(case).values():
        prev: Optional[Event] = None
        prev_imsi = ""
        for e in evs:
            imsi = str(e.meta.get("imsi") or "").strip()
            if not imsi:
                continue
            if prev is not None and imsi != prev_imsi:
                yield Finding(
                    "metadata_mismatch", "cdr_imsi_change",
                    record(prev, "SIM IMSI", prev_imsi),
                    record(e, "SIM IMSI", imsi),
                    [prev, e],
                    f"{SEPARATE}the line is logged with IMSI {prev_imsi} at {when(prev)}, and with a different IMSI "
                    f"{imsi} at {when(e)}.",
                    "Whether the subscriber requested a replacement SIM, moved to an eSIM, or an unauthorised SIM swap "
                    "occurred.", kind="exact")
            prev, prev_imsi = e, imsi


def _cdr_dup_key(e: Event) -> tuple:
    return (
        e.time_utc,
        str(e.meta.get("direction") or "").strip().lower(),
        _phone_key(str(e.meta.get("number") or "")),
        int(e.meta.get("duration_s") or 0),
    )


def cdr_overlapping_calls(case: CaseView) -> Iterator[Finding]:
    """R13: two distinct voice calls on the same line overlap in time by at least min_overlap_s."""
    min_ov = SETTINGS["R13_cdr_overlapping_calls"]["min_overlap_s"]
    for evs in _call_groups(case).values():
        voice = [e for e in evs if _is_voice_call(e)]
        active: list[tuple[Event, datetime, int]] = []
        for b in voice:
            start_b = case.at(b)
            dur_b = int(b.meta.get("duration_s") or 0)
            end_b = start_b + timedelta(seconds=dur_b)
            still_active: list[tuple[Event, datetime, int]] = []
            for a, end_a, dur_a in active:
                if end_a <= start_b:
                    continue
                still_active.append((a, end_a, dur_a))
                if _cdr_dup_key(a) == _cdr_dup_key(b):
                    continue  # exact duplicate rows are handled by R15_cdr_duplicate_record
                overlap = int((min(end_a, end_b) - start_b).total_seconds())
                if overlap >= min_ov:
                    yield Finding(
                        "time_conflict", "cdr_overlapping_calls",
                        record(a, "active voice call", f"{when(a)} ({dur_a} s)"),
                        record(b, "overlapping voice call", f"{when(b)} ({dur_b} s, overlaps by {span(overlap)})"),
                        [a, b],
                        f"{SEPARATE}a {dur_a} s voice call starting at {when(a)} overlaps by {span(overlap)} with "
                        f"another voice call starting at {when(b)}.",
                        "Whether call waiting, conference calling, or a network switch clock offset caused the overlap, "
                        "or whether a row was duplicated.", kind="exact")
            still_active.append((b, end_b, dur_b))
            active = still_active


def cdr_impossible_travel(case: CaseView) -> Iterator[Finding]:
    """R14: consecutive cell-tower coordinates on the same line are too far apart for the elapsed time."""
    p = SETTINGS["R14_cdr_impossible_travel"]
    for evs in _call_groups(case).values():
        prev: Optional[Event] = None
        prev_ll_str = ""
        prev_coords: Optional[tuple[float, float]] = None
        for e in evs:
            ll_str = str(e.meta.get("first_lat_lon") or "").strip()
            coords = _parse_lat_lon(ll_str)
            if coords is None:
                continue
            if prev is not None and prev_coords is not None:
                dist = _haversine_km(*prev_coords, *coords)
                if dist >= p["min_distance_km"]:
                    dt_s = (case.at(e) - case.at(prev)).total_seconds()
                    if dt_s <= 0 or (dist / (dt_s / 3600.0)) > p["max_speed_kmh"]:
                        speed_note = "at the same timestamp" if dt_s <= 0 else f"implied speed {dist / (dt_s / 3600.0):.0f} km/h"
                        yield Finding(
                            "time_conflict", "cdr_impossible_travel",
                            record(prev, "cell tower location", prev_ll_str),
                            record(e, "cell tower location", f"{ll_str} ({dist:.0f} km away)"),
                            [prev, e],
                            f"{SEPARATE}the line is recorded at cell tower {prev_ll_str} at {when(prev)}, and "
                            f"{dist:.0f} km away at {ll_str} at {when(e)} ({speed_note}).",
                            "Whether an outdated tower coordinate table, VoWiFi or roaming routing, or a cloned SIM "
                            "placed the two records far apart.", kind="linked")
            prev, prev_ll_str, prev_coords = e, ll_str, coords


def cdr_duplicate_record(case: CaseView) -> Iterator[Finding]:
    """R15: identical call-log rows (same line, timestamp, direction, number and duration)."""
    for evs in _call_groups(case).values():
        buckets: dict[tuple, list[Event]] = {}
        for e in evs:
            if not str(e.meta.get("number") or "").strip():
                continue
            buckets.setdefault(_cdr_dup_key(e), []).append(e)
        for group in buckets.values():
            if len(group) < 2:
                continue
            a, b = group[0], group[1]
            yield Finding(
                "possible_duplicate", "cdr_duplicate_record",
                record(a, "CDR entry", a.text),
                record(b, "CDR entry", b.text),
                group,
                f"These records repeat each other: {', '.join(x.source.label() for x in group)} record the same call "
                f"log entry at {when(a)}. Count it once unless the operator confirms separate records.",
                "Whether the operator switch logged the event twice or the export repeated the row.", kind="exact")


# The order fixes the FLAG_001... numbers. Add new rules at the end.
RULES: list[tuple[str, Callable[[CaseView], Iterator[Finding]]]] = [
    ("R1_location", location), ("R2_amount", amount), ("R3_upi_id", upi_id), ("R4_otp_then_debit", otp_then_debit),
    ("R5_missing_time", missing_time), ("R6_repeated_sms", repeated_sms), ("R7_sender_id", sender_id),
    ("R8_asleep_but_active", asleep_but_active), ("R9_call_time", call_time), ("R10_file_dates", file_dates),
    ("R11_cdr_imei_change", cdr_imei_change), ("R12_cdr_imsi_change", cdr_imsi_change),
    ("R13_cdr_overlapping_calls", cdr_overlapping_calls), ("R14_cdr_impossible_travel", cdr_impossible_travel),
    ("R15_cdr_duplicate_record", cdr_duplicate_record),
]


def detect(case_id: str, events: list[Event], settings: CaseSettings) -> tuple[list[Flag], list[dict]]:
    """All flags, and the checks that could not be completed."""
    case = CaseView(events, settings)
    flags: list[Flag] = []
    seen: set[tuple] = set()
    for rule_id, rule in RULES:
        try:
            for f in rule(case):
                ids = [e.event_id for e in f.events]
                key = (f.subtype, *sorted(ids))
                if key in seen:
                    continue
                seen.add(key)
                points, steps = score(f.kind, f.events, f.claims)
                gap = _file_gap(f) if rule_id == "R10_file_dates" else gap_between(*f.events[:2]) if f.b and len(f.events) > 1 else None
                flags.append(Flag(
                    flag_id=f"FLAG_{len(flags) + 1:03d}", case_id=case_id, type=f.type, subtype=f.subtype, reason=f.reason,
                    not_shown=f.not_shown, record_a=f.a, record_b=f.b, event_ids=ids, time_gap=gap, confidence=points,
                    confidence_steps=steps, detected_by="rule", rule_id=rule_id, rule_settings=SETTINGS[rule_id]))
        except Exception as err:  # one broken rule must not hide the others
            case.problems.append({"file": "(rules)", "error": f"{rule_id} did not finish: {err.__class__.__name__}: {err}"})
    return flags, case.problems


def _file_gap(f: Finding):
    m = f.events[0].meta
    seconds = int((instant(m["created_utc"]) - instant(m["modified_utc"])).total_seconds())
    return TimeGap(seconds=seconds, text=span(seconds))
