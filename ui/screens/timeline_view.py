"""The investigation timeline: timed events grouped by IST day, each opening to its source and connections.

Owner: Himanshu (timeline). It only reads what the pipeline stored (the events.json contract and the flags):
no event, time or link is created here. Untimed events are never placed on a day; they have their own tab.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from modules.timeline.time_normalizer import IST, ist_label
from ui.contracts.schemas import Event, Flag
from ui.screens.components import CLAIM_NAMES, EVENT_NAMES, KIND_NAMES, STATUS, esc, finding_name

# The same shape as the event's mark on the chart above, so the two read as one key.
KIND_GLYPHS = {
    "chat": "●", "sms": "■", "email": "◆", "audio": "▲", "call_log": "⬟", "file_meta": "⬢",
    "pdf": "▣", "docx": "▤", "xml": "◇", "sql": "⬡", "sqlite": "⬢", "zip": "★",
    "log": "○", "text": "▪", "json": "◈",
}
TIME_NOTES = {"ambiguous": "Day and month order is ambiguous", "assumed_zone": "Time zone assumed, not confirmed"}
SHORT_TIME = {"ambiguous": "Date unclear", "assumed_zone": "Zone assumed"}


@dataclass(frozen=True)
class Mark:
    kind: str  # check | finding | reviewed
    text: str   # the full statement, shown when the event is opened
    short: str  # what fits on the row


@dataclass
class Row:
    event: Event
    clock: str


@dataclass
class Day:
    key: str
    label: str
    rows: list[Row] = field(default_factory=list)


def _ist(e: Event) -> datetime:
    return datetime.fromisoformat(e.time_utc).astimezone(IST)


def day_groups(events: list[Event]) -> list[Day]:
    """Timed events in time order, one group per IST calendar day. Untimed events are left out."""
    days: dict[str, Day] = {}
    for e in sorted((e for e in events if e.time_utc), key=lambda e: (e.time_utc, e.event_id)):
        moment = _ist(e)
        key = moment.strftime("%Y%m%d")
        day = days.setdefault(key, Day(key, moment.strftime("%a %d %b %Y")))
        day.rows.append(Row(e, moment.strftime("%H:%M:%S")))
    return [days[k] for k in sorted(days)]


def event_marks(e: Event, flags: list[Flag], states: dict) -> list[Mark]:
    """What is known about this record: reasons to check it, then the findings it is part of and their review."""
    marks = []
    if e.asr and e.asr.uncertain:
        marks.append(Mark("check", f"Speech recognition uncertain ({e.asr.uncertain_reason})", "Unclear audio"))
    elif e.time_status in TIME_NOTES:
        marks.append(Mark("check", TIME_NOTES[e.time_status], SHORT_TIME[e.time_status]))
    elif e.needs_review:
        marks.append(Mark("check", e.meta.get("review_note") or "Needs review", "Check"))
    for f in flags:
        if e.event_id not in f.event_ids:
            continue
        state = states.get(f.flag_key)
        status = state.status if state else "open"
        if status == "open":
            marks.append(Mark("finding", f"In {f.flag_id} {finding_name(f)}, not reviewed", f"{f.flag_id} open"))
        else:
            who = f" by {state.reviewer}" if state and state.reviewer else ""
            word = STATUS[status].split(" ", 1)[-1].lower()
            marks.append(Mark("reviewed", f"{f.flag_id} {finding_name(f)}, {word}{who}", f"{f.flag_id} {word}"))
    return marks


def _connections(e: Event, flags: list[Flag], by_id: dict[str, Event]) -> str:
    out = []
    for f in flags:
        if e.event_id not in f.event_ids:
            continue
        others = [by_id[i] for i in f.event_ids if i != e.event_id and i in by_id]
        items = "".join(
            f"<li><span class='t'>{esc(_ist(o).strftime('%d %b %H:%M') if o.time_utc else 'no time')}</span>"
            f"{esc(o.source.label())}<span class='q'>{esc(o.text[:90])}</span></li>" for o in others)
        out.append(f"<div class='conn'><b>{esc(f.flag_id)} {esc(finding_name(f))}</b>"
                   + (f"<ul>{items}</ul>" if items else "<p>Only this record.</p>") + "</div>")
    return "".join(out)


def _details(e: Event, flags: list[Flag], states: dict, by_id: dict[str, Event]) -> str:
    zone = TIME_NOTES.get(e.time_status, "")
    marks = event_marks(e, flags, states)
    facts = [("Status", "<br>".join(f"<span class='mk {m.kind}'>{esc(m.text)}</span>" for m in marks))] if marks else []
    facts += [("Source", f"{esc(e.source.label())}"),
             ("Time", f"{esc(ist_label(e.time_ist))}, written as <code>{esc(e.raw_time or 'no time')}</code>"
                      + (f". {esc(zone)}" if zone else "")),
             ("Record", f"<span class='rec'>{esc(e.text)}</span>")]
    if e.asr:
        facts.append(("Transcript", "speech recognition, may contain errors" if e.asr.transcript_kind == "asr"
                      else "hand-written reference, not speech recognition"))
    claims = [f"{esc(CLAIM_NAMES.get(c.kind, c.kind))} <code>{esc(c.value)}</code> from “{esc(c.quote)}”"
              + ("" if c.explicit else ", implied") for c in e.claims]
    if claims:
        facts.append(("Extracted", "<br>".join(claims)))
    links = _connections(e, flags, by_id)
    return ("<dl>" + "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in facts) + "</dl>"
            + (f"<div class='links'><div class='h'>Connected records</div>{links}</div>" if links else ""))


def timeline_markup(days: list[Day], flags: list[Flag], states: dict, by_id: dict[str, Event]) -> str:
    """HTML for the whole timeline. Every piece of evidence text is escaped."""
    jump = "".join(f"<a href='#tl-{d.key}'>{esc(d.label)}<span>{len(d.rows)}</span></a>" for d in days)
    out = [f"<nav class='ss-tl-days' aria-label='Jump to a day'>{jump}</nav>"] if len(days) > 1 else []
    for d in days:
        rows = []
        for r in d.rows:
            e = r.event
            marks = event_marks(e, flags, states)
            tags = "".join(f"<span class='mk {m.kind}'>{esc(('! ' if m.kind == 'check' else '✓ ' if m.kind == 'reviewed' else '') + m.short)}</span>"
                           for m in marks)
            who = f"<b>{esc(e.sender)}</b> " if e.sender and not e.sender.lower().startswith("speaker") else ""
            rows.append(
                f"<li><details class='ev {e.source_kind}{' linked' if any(m.kind != 'check' for m in marks) else ''}'>"
                f"<summary><time>{r.clock}</time>"
                f"<span class='src'><i aria-hidden='true'>{KIND_GLYPHS.get(e.source_kind, '•')}</i>"
                f"{esc(KIND_NAMES.get(e.source_kind, e.source_kind))}<small>{esc(EVENT_NAMES.get(e.type, e.type))}</small></span>"
                f"<span class='txt'>{who}{esc(e.text.replace(chr(10), ' '))}</span>"
                f"<span class='mks'>{tags}</span></summary>"
                f"<div class='more'>{_details(e, flags, states, by_id)}</div></details></li>")
        out.append(f"<section class='ss-tl-day' id='tl-{d.key}'><h4>{esc(d.label)}<span>{len(d.rows)} "
                   f"event{'s' if len(d.rows) != 1 else ''}</span></h4><ol>{''.join(rows)}</ol></section>")
    return "<div class='ss-tl'>" + "".join(out) + "</div>"
