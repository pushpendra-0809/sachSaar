"""Plain text evidence parser (.txt) with recognition of existing text-export structures.

Recognizes WhatsApp chat exports (delegating to chat.py), RFC 2822 e-mails (delegating
to email_file.py), and structured plain text documents/notes line-by-line with exact
1-based line numbers and embedded timestamp/amount/UPI extraction.
"""
from __future__ import annotations

import re

from modules.ingestion.readers.common import ParseContext, detect_language, open_text, parse_amount
from modules.ingestion.readers.written_time import single_time
from modules.timeline.models import Event, SourceRef
from modules.timeline.time_normalizer import from_aware

MAX_TEXT_EVENTS = 5000
CHAT_LINE = re.compile(r"^\[?\d{1,2}/\d{1,2}/\d{2,4}")
EMAIL_HDR = re.compile(r"^(?:From|Date|Subject):\s+\S", re.I)
VPA = re.compile(r"\b[\w.\-]{2,}@(?:ok)?[a-z]{2,}\b(?!\.\w)", re.I)


def detect_txt_structure(text: str) -> str:
    """Detect whether a .txt file is a WhatsApp chat, RFC 2822 email, or plain text."""
    lines = [ln for ln in text.splitlines() if ln.strip()][:50]
    if any(CHAT_LINE.match(ln) for ln in lines):
        return "chat"
    if len(lines) >= 2 and sum(1 for ln in lines[:12] if EMAIL_HDR.match(ln)) >= 2:
        return "email"
    return "text"


def parse_text(ctx: ParseContext) -> list[Event]:
    """Parse plain text, delegating to chat or email parsers if structured headers match."""
    with open_text(ctx.path) as f:
        head = [line for _, line in zip(range(50), f)]
    kind = detect_txt_structure("".join(head))
    if kind == "chat":
        from modules.ingestion.readers.chat import parse_chat

        return parse_chat(ctx)
    if kind == "email":
        from modules.ingestion.readers.email_file import parse_email

        return parse_email(ctx)

    events: list[Event] = []
    with open_text(ctx.path) as f:
        ctx.stream = f
        for lineno, raw_line in enumerate(f, start=1):
            line = raw_line.strip()
            if not line:
                continue
            if len(events) >= MAX_TEXT_EVENTS:
                ctx.log.append(f"{ctx.display_name}: text line cap ({MAX_TEXT_EVENTS}) reached; remaining lines omitted")
                break
            t = single_time(line, ctx.meta) or from_aware(None, "")
            vpa = VPA.search(line)
            events.append(
                Event(
                    event_id=ctx.event_id(f"L{lineno}"),
                    case_id=ctx.case_id,
                    time_utc=t.utc,
                    time_ist=t.ist,
                    time_status=t.status,
                    raw_time=t.raw,
                    source=SourceRef(evidence_id=ctx.evidence_id, file=ctx.display_name, line=lineno),
                    source_kind="text",
                    type="text_line",
                    sender="",
                    text=line[:2000],
                    language=detect_language(line),
                    amount=parse_amount(line),
                    vpa=vpa.group(0).lower() if vpa else None,
                    meta={},
                    needs_review=t.status not in ("exact", "missing"),
                )
            )
    return events
