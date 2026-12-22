"""Check an events.json against docs/EVENT_FORMAT.md and list each problem in plain language.

    python -m modules.timeline.validate_events path/to/events.json

Exit code 0 when there are no problems, 1 when there are, 2 when the file cannot be read.
It only reads the file. It never changes it and never fills in a value.
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

KINDS = ("audio", "call_log", "chat", "email", "file_meta", "image", "sms", "video")
SMS_TYPES = ("payment_debit", "payment_credit", "otp_sms", "bank_notice", "other_sms")
TIME_KINDS = ("happened", "recorded", "file_created")
PRECISION = ("exact", "approximate", "relative", "unknown")
# Keys every event must carry. The value may be null when the record does not say.
NULLABLE = ("sender", "receiver", "amount", "upi_id", "location", "event_date", "time_text", "timezone", "time_kind")
GUESSES = {"unknown", "n/a", "na", "none", "null", "-", "?", "not known", "not available", "tbd"}
POSITION = {  # where in the original file the event is, by kind of source
    "chat": [("line", "the line number in the file")], "email": [("line", "the line number in the file")],
    "sms": [("row", "the row number in the file")], "call_log": [("row", "the row number in the file")],
    "file_meta": [("row", "the row number in the file")],
    "audio": [("start_time", "the start second in the recording"), ("end_time", "the end second in the recording")],
    "video": [("start_time", "the start second in the video"), ("end_time", "the end second in the video")],
    "image": [("region", "the area of the image ({x, y, width, height} in pixels)")],
}
EXTRA = {"call_log": [("phone_number", "the phone number"), ("duration_s", "the call length in seconds")],
         "file_meta": [("created", "the file's created time"), ("modified", "the file's modified time")]}


def _is_guess(v) -> bool:
    return isinstance(v, str) and v.strip().lower() in GUESSES


def _number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def check_event(e: dict) -> list[str]:
    if not isinstance(e, dict):
        return [f"An event is not a JSON object: {json.dumps(e)[:60]}"]
    kind = e.get("source_kind")
    name = f"{e.get('event_id') or '(no event_id)'}" + (f" ({kind})" if kind in KINDS else "")
    out: list[str] = []
    say = lambda text: out.append(f"{name}: {text}")  # noqa: E731

    if not e.get("event_id"):
        say("event_id is missing.")
    if kind not in KINDS:
        say(("source_kind is missing." if kind is None else f'source_kind "{kind}" is not allowed.')
            + f" Use one of: {', '.join(KINDS)}.")
    src = e.get("source")
    if not isinstance(src, dict):
        say("source is missing. Every event must point to the file and the place in it.")
        src = {}
    if not src.get("evidence_id"):
        say("the evidence ID is missing (source.evidence_id).")
    if not src.get("file"):
        say("the source file name is missing (source.file).")
    if not (isinstance(src.get("quote"), str) and src["quote"].strip()):
        say("the original text is missing (source.quote). Copy it exactly as it appears in the record.")
    for key, what in POSITION.get(kind, []):
        v = src.get(key)
        if v is None:
            say(f"{what} is missing (source.{key}).")
        elif key == "region":
            if not (isinstance(v, dict) and all(_number(v.get(k)) and v[k] >= 0 for k in ("x", "y", "width", "height"))):
                say("source.region needs x, y, width and height as numbers of pixels.")
        elif not _number(v) or v < (1 if key in ("line", "row") else 0):
            say(f"source.{key} must be a {'whole number from 1' if key in ('line', 'row') else 'number of seconds'}, not {v!r}.")
    if _number(src.get("start_time")) and _number(src.get("end_time")) and src["end_time"] < src["start_time"]:
        say("source.end_time is before source.start_time.")

    if not e.get("event_type"):
        say("event_type is missing.")
    elif kind == "sms" and e["event_type"] not in SMS_TYPES:
        say(f'a bank SMS needs event_type to be one of: {", ".join(SMS_TYPES)}, not "{e["event_type"]}".')

    for key in NULLABLE:
        if key not in e:
            what = {"upi_id": "UPI ID", "amount": "amount", "sender": "sender", "receiver": "receiver",
                    "location": "location", "timezone": "stated time zone"}.get(key, "time")
            say(f'"{key}" is missing. If the record has no {what}, write null.')
        elif _is_guess(e[key]):
            say(f'{key} is "{e[key]}". Write null when a value is not in the record.')

    amount = e.get("amount")
    if amount is not None and not _is_guess(amount) and not (_number(amount) and amount > 0):
        say(f'amount must be a number in rupees, like 150000, not "{amount}".')
    if kind == "sms" and e.get("event_type") in ("payment_debit", "payment_credit") and amount is None:
        say("this payment SMS has no amount. Copy it from the SMS text.")

    date, text = e.get("event_date"), e.get("time_text")
    if date is not None and not _is_guess(date):
        try:
            moment = datetime.fromisoformat(str(date).replace("Z", "+00:00"))
            if moment.tzinfo is None and not e.get("timezone"):
                say("event_date has no UTC offset and timezone is null, so the moment is unclear. "
                    "Add the offset only if the record states it.")
        except ValueError:
            say(f'event_date "{date}" is not an ISO 8601 date and time, like 2026-03-18T10:38:00+05:30.')
        if "time_text" in e and text is None:
            say("event_date is filled in but time_text is null. Copy the time exactly as written, "
                "or set event_date to null if the record states no time.")
    tz = e.get("timezone")
    if tz is not None and not _is_guess(tz):
        try:
            ZoneInfo(str(tz))
        except (ZoneInfoNotFoundError, ValueError):
            say(f'timezone "{tz}" is not a time zone name. Use one like "Asia/Kolkata", or null.')
    if e.get("time_kind") is not None and not _is_guess(e.get("time_kind")) and e["time_kind"] not in TIME_KINDS:
        say(f'time_kind "{e["time_kind"]}" is not allowed. Use one of: {", ".join(TIME_KINDS)}, or null.')
    if e.get("date_precision", "unknown") not in PRECISION:
        say(f'date_precision "{e["date_precision"]}" is not allowed. Use one of: {", ".join(PRECISION)}.')
    conf = e.get("confidence")
    if not (_number(conf) and 0 <= conf <= 1):
        say("confidence is missing." if conf is None else f"confidence must be a number from 0 to 1, not {conf!r}.")

    for key, what in EXTRA.get(kind, []):
        if e.get(key) is None:
            say(f'{what} is missing ("{key}"). Write null only if the log really has no value.')
    return out


def check(data) -> list[str]:
    events = data.get("events") if isinstance(data, dict) else data
    if not isinstance(events, list):
        return ['The file must be a JSON object with an "events" list.']
    problems: list[str] = []
    for e in events:
        problems += check_event(e)
    ids = Counter(e.get("event_id") for e in events if isinstance(e, dict) and e.get("event_id"))
    problems += [f"{i}: this event ID is used {n} times. Each event needs its own ID." for i, n in ids.items() if n > 1]
    kinds = {e.get("source_kind") for e in events if isinstance(e, dict)}
    if events and "sms" not in kinds:
        problems.append('The file has no bank SMS events (source_kind "sms"). The amount, UPI ID and OTP '
                        "rules have nothing to compare against.")
    if events and not kinds & {"chat", "audio", "video"}:
        problems.append("The file has no chat, call or video events. No rule has a statement to check.")
    return problems


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__.strip().splitlines()[2].strip())
        return 2
    path = Path(argv[1])
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as err:
        print(f"{path} cannot be read: {err}")
        return 2
    problems = check(data)
    if not problems:
        print(f"{path}: No problems. {len(data.get('events', data) if isinstance(data, dict) else data)} events checked.")
        return 0
    print(f"{path}: {len(problems)} problem{'s' if len(problems) > 1 else ''}")
    for p in problems:
        print(f"  - {p}")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
