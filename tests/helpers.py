"""Small synthetic records for the tests."""
from modules.flags.claims import add_claims
from modules.timeline.models import CaseSettings, Event, SourceRef
from modules.flags.rules import detect
from modules.timeline.time_normalizer import IST, instant
from modules.timeline.timeline import build_timeline

CASE = CaseSettings(account_holder="Asha", known_bank_sender_headers=["AX-MYBANK"], bank_keywords=["bank"],
                    contacts={"Caller": "+919000000001"})


def event(n, kind, time, text, sender="Asha", type="message", **kw):
    """time: ISO with an offset, or None. n is the line (chat) or row (tables)."""
    moment = instant(time) if time else None
    place = {"line": n} if kind in ("chat", "email") else {"audio_start": n, "audio_end": n + 1} if kind == "audio" else {"row": n}
    return Event(event_id=f"{kind}-{n}", case_id="T", source=SourceRef(evidence_id=kind, file=f"{kind}.txt", **place),
                 source_kind=kind, type=type, sender=sender, text=text, raw_time=kw.pop("raw_time", time or ""),
                 time_utc=moment and moment.isoformat(), time_ist=moment and moment.astimezone(IST).isoformat(), **kw)


def chat(n, time, text, sender="Asha", **kw):
    return event(n, "chat", time, text, sender, **kw)


def debit(n, time, text="Rs 100.00 debited", **kw):
    return event(n, "sms", time, text, "AX-MYBANK", "payment_debit", **kw)


def call(n, time, number="+919000000001", sender="Caller", seconds=60, direction="incoming", **extra_meta):
    return event(n, "call_log", time, f"{direction} call {number}", sender, "call",
                 meta={"number": number, "direction": direction, "duration_s": seconds, **extra_meta})


def file_row(n, created, modified):
    return event(n, "file_meta", created, "a.pdf", "", "file_created",
                 meta={"file_name": "a.pdf", "created_utc": created, "modified_utc": modified})


def flags(*events, settings=CASE):
    events = list(events)
    add_claims(events)
    found, problems = detect("T", build_timeline(events).all, settings)
    assert problems == []
    return found


def kinds(*events, **kw):
    return [f.subtype for f in flags(*events, **kw)]
