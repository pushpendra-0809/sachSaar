"""E-mail (.eml). One event per message, pointing at the Date header line; the source
viewer shows the full headers and body."""
from __future__ import annotations

from email import policy
from email.parser import BytesParser

from modules.timeline.time_normalizer import parse_email_date
from modules.timeline.models import Event, SourceRef
from modules.flags.places import find_place
from modules.ingestion.readers.common import ParseContext, detect_language, parse_amount


def parse_email(ctx: ParseContext) -> list[Event]:
    raw_bytes = ctx.path.read_bytes()
    msg = BytesParser(policy=policy.default).parsebytes(raw_bytes)
    lines = raw_bytes.decode("utf-8", errors="replace").splitlines()
    date_line = next((i for i, l in enumerate(lines, start=1) if l.lower().startswith("date:")), None)
    subject_line = next((i for i, l in enumerate(lines, start=1) if l.lower().startswith("subject:")), None)
    from_line = next((i for i, l in enumerate(lines, start=1) if l.lower().startswith("from:")), 1)
    anchor_line = date_line or subject_line or from_line
    raw_time = str(msg.get("Date", "") or "")
    t = parse_email_date(raw_time)
    try:
        body = msg.get_body(preferencelist=("plain",))
        body_text = body.get_content().strip() if body else ""
    except (KeyError, LookupError, UnicodeDecodeError):
        body_text = ""
        ctx.log.append(f"{ctx.display_name}: body could not be decoded; headers only")
    subject = str(msg.get("Subject", "") or "")
    text = f"Subject: {subject}\n{body_text}".strip()
    hit = find_place(f"{subject} {body_text}")
    return [Event(
        event_id=ctx.event_id(f"L{anchor_line}"), case_id=ctx.case_id,
        time_utc=t.utc, time_ist=t.ist, time_status=t.status, raw_time=raw_time,
        source=SourceRef(evidence_id=ctx.evidence_id, file=ctx.display_name, line=anchor_line),
        source_kind="email", type="email", sender=str(msg.get("From", "") or ""), text=text,
        language=detect_language(text), amount=parse_amount(body_text), place=hit.place if hit else None,
        meta={"subject": subject, "to": str(msg.get("To", "") or ""), "message_id": str(msg.get("Message-ID", "") or "")},
        needs_review=t.status != "exact",
    )]
