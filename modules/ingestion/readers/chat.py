"""WhatsApp-style chat exports (.txt): Android and iOS layouts, day-first or month-first.

One event per message. A line without a date header continues the previous message and
keeps that message's line pointer (the line where the message starts).
"""
from __future__ import annotations

import re

from modules.timeline.time_normalizer import CHAT_FORMATS, CHAT_FORMATS_MDY, parse_local
from modules.timeline.models import Event, SourceRef
from modules.ingestion.readers.common import ParseContext, detect_language, read_text

ANDROID = re.compile(r"^(\d{1,2}/\d{1,2}/\d{2,4}(?:, ?[^-\]]{0,20}?)?) - ([^:]+?): (.*)$")
IOS = re.compile(r"^\[(\d{1,2}/\d{1,2}/\d{2,4}, \d{1,2}:\d{2}(?::\d{2})?(?:\s?[apAP][mM])?)\] ([^:]+?): (.*)$")
SYSTEM = re.compile(r"^\[?\d{1,2}/\d{1,2}/\d{2,4}.*? - [^:]+$")
FORWARD_MARKERS = ("forwarded", "*forwarded*", "fwd:")


def parse_chat(ctx: ParseContext) -> list[Event]:
    formats = CHAT_FORMATS_MDY if ctx.meta.date_order == "MDY" else CHAT_FORMATS
    events: list[Event] = []
    for lineno, raw in enumerate(read_text(ctx.path).splitlines(), start=1):
        line = raw.replace("\u200e", "")
        m = ANDROID.match(line) or IOS.match(line)
        if not m:
            if events and line.strip() and not SYSTEM.match(line):
                events[-1].text += "\n" + line.strip()
            continue
        raw_time, sender, text = m.group(1).strip(), m.group(2).strip(), m.group(3).strip()
        t = parse_local(raw_time, formats, ctx.meta.timezone, ctx.meta.timezone_confirmed)
        sep = raw.find(f"{m.group(2)}: ")
        msg_offset = sep + len(m.group(2)) + 2 if sep >= 0 else max(0, raw.find(": ") + 2)
        start = raw.find(text, msg_offset) if text else -1
        lowered = text.lower()
        events.append(Event(
            event_id=ctx.event_id(f"L{lineno}"), case_id=ctx.case_id,
            time_utc=t.utc, time_ist=t.ist, time_status=t.status, raw_time=raw_time,
            source=SourceRef(evidence_id=ctx.evidence_id, file=ctx.display_name, line=lineno,
                             char_span=(start, start + len(text)) if start >= 0 else None),
            source_kind="chat", type="media" if text == "<Media omitted>" else "message",
            sender=sender, text=text, language=detect_language(text),
            is_forwarded=lowered.startswith(FORWARD_MARKERS) or "forwarded message" in lowered,
            needs_review=t.status != "exact",
        ))
    if not events:
        ctx.log.append(f"{ctx.display_name}: no chat messages recognised")
    return events
