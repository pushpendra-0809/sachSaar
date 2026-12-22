"""WhatsApp-style chat exports (.txt): Android and iOS layouts, day-first or month-first.

One event per message. A line without a date header continues the previous message and
keeps that message's line pointer (the line where the message starts).
"""
from __future__ import annotations

import re
from typing import Iterator, Optional

from modules.timeline.time_normalizer import CHAT_FORMATS, CHAT_FORMATS_MDY, parse_local
from modules.timeline.models import Event, SourceRef
from modules.ingestion.readers.common import ParseContext, detect_language, iter_lines

ANDROID = re.compile(r"^(\d{1,2}/\d{1,2}/\d{2,4}(?:, ?[^-\]]{0,20}?)?) - ([^:]+?): (.*)$")
IOS = re.compile(r"^\[(\d{1,2}/\d{1,2}/\d{2,4}, \d{1,2}:\d{2}(?::\d{2})?(?:\s?[apAP][mM])?)\] ([^:]+?): (.*)$")
SYSTEM = re.compile(r"^\[?\d{1,2}/\d{1,2}/\d{2,4}.*? - [^:]+$")
FORWARD_MARKERS = ("forwarded", "*forwarded*", "fwd:")


def parse_chat(ctx: ParseContext) -> list[Event]:
    return list(iter_chat(ctx))


def iter_chat(ctx: ParseContext) -> Iterator[Event]:
    """One message at a time: a message is handed over when the next one starts, so its later lines are in it."""
    formats = CHAT_FORMATS_MDY if ctx.meta.date_order == "MDY" else CHAT_FORMATS
    last: Optional[Event] = None
    more: list[str] = []
    for lineno, raw in enumerate(iter_lines(ctx.path, ctx), start=1):
        line = raw.replace("\u200e", "")
        m = ANDROID.match(line) or IOS.match(line)
        if not m:
            if last is not None and line.strip() and not SYSTEM.match(line):
                more.append(line.strip())
            continue
        raw_time, sender, text = m.group(1).strip(), m.group(2).strip(), m.group(3).strip()
        t = parse_local(raw_time, formats, ctx.meta.timezone, ctx.meta.timezone_confirmed)
        sep = raw.find(f"{m.group(2)}: ")
        msg_offset = sep + len(m.group(2)) + 2 if sep >= 0 else max(0, raw.find(": ") + 2)
        start = raw.find(text, msg_offset) if text else -1
        lowered = text.lower()
        if last is not None:
            yield _finished(last, more)
            more = []
        last = Event(
            event_id=ctx.event_id(f"L{lineno}"), case_id=ctx.case_id,
            time_utc=t.utc, time_ist=t.ist, time_status=t.status, raw_time=raw_time,
            source=SourceRef(evidence_id=ctx.evidence_id, file=ctx.display_name, line=lineno,
                             char_span=(start, start + len(text)) if start >= 0 else None),
            source_kind="chat", type="media" if text == "<Media omitted>" else "message",
            sender=sender, text=text, language=detect_language(text),
            is_forwarded=lowered.startswith(FORWARD_MARKERS) or "forwarded message" in lowered,
            needs_review=t.status != "exact",
        )
    if last is None:
        ctx.log.append(f"{ctx.display_name}: no chat messages recognised")
    else:
        yield _finished(last, more)


def _finished(e: Event, more: list[str]) -> Event:
    if more:
        e.text = "\n".join([e.text, *more])
    return e
