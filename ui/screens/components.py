"""Reusable UI pieces: page header, status chips, strips, the finding layout and the source viewer.

Wherever a finding or source is shown, four layers are labelled the same way: original record,
extracted by SachSaar, SachSaar's interpretation, investigator. Evidence text is always escaped.
"""
from __future__ import annotations

import base64
import html
import math
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Optional

import pandas as pd
import streamlit as st
from PIL import Image, ImageDraw

from modules.timeline.time_normalizer import IST, ist_label
from ui.contracts.schemas import FINDING_NAMES, Event, Flag
from ui.db import repo
from ui.ingestion import store
from ui.ingestion.common import AMOUNT, read_text
from ui.ingestion.csv_parser import table_rows, table_text

CSS_PATH = Path(__file__).with_name("theme.css")

KIND_NAMES = {
    "chat": "Chat", "sms": "SMS", "email": "E-mail", "audio": "Call recording",
    "call_log": "Call log", "file_meta": "File metadata",
    "pdf": "PDF document", "docx": "Word document", "xml": "XML file",
    "sql": "SQL dump", "sqlite": "SQLite database", "zip": "ZIP archive",
    "log": "Log file", "text": "Plain text", "json": "JSON data",
}
EVENT_NAMES = {
    "message": "Message", "media": "Media placeholder", "payment_debit": "Payment out",
    "payment_credit": "Payment in", "otp_sms": "OTP SMS", "bank_notice": "Bank notice",
    "other_sms": "Other SMS", "email": "E-mail", "call": "Call", "file_created": "File metadata",
    "call_segment": "Call segment",
    "document_page": "PDF page", "document_line": "Document line",
    "document_heading": "Document heading", "document_paragraph": "Document paragraph",
    "document_table_row": "Document table row",
    "xml_record": "XML element", "sql_schema": "SQL schema", "sql_record": "SQL record",
    "db_schema": "Database schema", "db_record": "Database record",
    "archive_manifest": "ZIP manifest", "archive_member": "ZIP member",
    "log_entry": "Log entry", "log_warning": "Log warning", "log_error": "Log error",
    "text_line": "Text line", "json_record": "JSON record",
}
CLAIM_NAMES = {"location": "location", "amount_sent": "amount sent", "upi_id": "UPI ID", "otp_shared": "OTP shared",
               "asleep_or_away": "asleep or away", "call_time": "call time"}
PROCESSING = {"ok": ("✓ Processed", "accepted"), "partial": ("! Processed with failures", "review"),
              "failed": ("✕ Processing failed", "failed"), "processing": ("… Processing", "review"),
              "needs_processing": ("! Needs processing", "review"), "not_processed": ("○ Not processed", "neutral")}
STATUS = {"open": "○ Open", "accepted": "✓ Accepted", "rejected": "✕ Rejected", "edited": "✎ Edited"}
CASE_STATUS = {"open": "Open", "under_review": "Under review", "closed": "Closed", "archived": "Archived"}
INTEGRITY = {"verified": "✓ Verified", "failed": "✕ Verification failed", "unchecked": "○ Not yet verified"}
AUTO_CHECK_BYTES = 25 * 1024 * 1024
CHECK_EVERY_S = 60

# Mirrors the tokens in theme.css (Gotham-inspired dark slate sidebar + light workspace).
PALETTE = {"bg": "#F5F6F7", "surface": "#FFFFFF", "raised": "#EEF2F5", "line": "#D5DDE3", "line_soft": "#E3E8EC",
           "ink": "#1A232B", "ink_2": "#4A5A67", "ink_3": "#6C7D8B", "accent": "#4C718D", "deep": "#263440", "marker": "#FFFFFF"}

LOGO_PATH = Path(__file__).resolve().parent.parent / "assets" / "sachsaar_logo.jpg"
# As an inline data URI: st.html serves it reliably without external/static path issues.
LOGO = (
    "<img alt='SachSaar' width='32' height='32' "
    "style='object-fit:contain;display:block;' "
    f"src='data:image/jpeg;base64,{base64.b64encode(LOGO_PATH.read_bytes()).decode()}'>"
)


def tab_icon() -> Image.Image:
    with Image.open(LOGO_PATH) as img:
        return img.convert("RGB").resize((64, 64), Image.LANCZOS)


def load_css() -> None:
    st.markdown(f"<style>{CSS_PATH.read_text(encoding='utf-8')}</style>", unsafe_allow_html=True)


def show(html_text: str) -> None:
    """st.html, not markdown: evidence text must never be read as markdown."""
    st.html(html_text)


def esc(value: object) -> str:
    return html.escape(str(value if value is not None else ""))


def badge(text: str, kind: str = "neutral", title: str = "") -> str:
    tip = f" title='{esc(title)}'" if title else ""
    return f"<span class='ss-badge ss-{esc(kind)}'{tip}>{esc(text)}</span>"


def model_provenance_badge(
    provider: Optional[str] = None,
    model_name: Optional[str] = None,
    needs_review: bool = False,
    disagreement_note: Optional[str] = None,
) -> str:
    """Restrained monochrome provenance indicator for multi-model extraction."""
    parts = []
    if needs_review:
        parts.append(badge("Models disagree", "review", title=disagreement_note or "Requires human review"))
    if provider or model_name:
        label = " / ".join(p for p in (provider, model_name) if p)
        parts.append(f"<span class='ss-badge ss-neutral'>{esc(label)}</span>")
    return "".join(parts)


def info(text: str) -> None:
    show(f"<div class='ss-info'>{esc(text)}</div>")


def empty(title: str, what_next: str) -> None:
    show(f"<div class='ss-empty'><b>{esc(title)}</b>{esc(what_next)}</div>")


def strip(items: Iterable[tuple], slim: bool = False) -> None:
    """(label, value, note) or (label, value, note, tone) with tone amber, green or red."""
    show(f"<div class='ss-strip{' slim' if slim else ''}'>" + "".join(
        f"<div class='{('t-' + it[3]) if len(it) > 3 and it[3] else ''}'><div class='l'>{esc(it[0])}</div>"
        f"<div class='v'>{esc(it[1])}</div><div class='s'>{esc(it[2])}</div></div>" for it in items) + "</div>")


def table(headers: list[str], rows: list[list[str]]) -> None:
    """Cells are HTML: callers escape their own text."""
    show("<div class='ss-wrap'><table class='ss-table'><thead><tr>" + "".join(f"<th>{esc(h)}</th>" for h in headers)
         + "</tr></thead><tbody>" + "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
         + "</tbody></table></div>")


def when(dt: Optional[datetime]) -> str:
    """Database times are UTC; SQLite returns them without a zone."""
    if dt is None:
        return ""
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(IST).strftime("%d %b %Y, %H:%M IST")


# ------------------------------------------------------------------ page header
def page_header(module: str, case=None, sub: str = "") -> None:
    facts = ""
    if case is not None:
        sub = f"<b>{esc(case.case_id)}</b>&ensp;{esc(case.title)}"
        run = repo.latest_run(case.case_id, successful_only=False)
        text, kind = PROCESSING.get(case.processing_status, (case.processing_status, "neutral"))
        items = [("Case status", esc(CASE_STATUS.get(case.status, case.status))),
                 ("Evidence files", len(repo.list_evidence(case.case_id, role="evidence"))),
                 ("Last processed", esc(when(run.finished_at or run.started_at)) if run else "Never"),
                 ("Processing", badge(text, kind))]
        facts = "<dl>" + "".join(f"<div><dt>{k}</dt><dd>{v}</dd></div>" for k, v in items) + "</dl>"
    else:
        sub = esc(sub)
    show(f"<div class='ss-head'><div><h1>{esc(module)}</h1><div class='sub'>{sub}</div></div>{facts}</div>")
    if case is not None:
        case_banner(case)


def case_banner(case) -> None:
    if case.synthetic:
        show("<div class='ss-banner'><b>Synthetic demonstration data.</b> No real people, accounts or cases. "
             "Findings are leads for an investigator to verify, not certified evidence.</div>")
    else:
        show("<div class='ss-banner'><b>Restricted case data.</b> Do not send to external services. "
             "Findings are leads for an investigator to verify, not certified evidence.</div>")


# ------------------------------------------------------------------ integrity
def integrity(case_id: str, force: bool = False) -> dict[str, tuple[str, str]]:
    """{evidence_id: (state, checked at)}. 'verified' only ever comes from re-hashing the stored file.

    Small cases are re-hashed at most once a minute while a page is open; above 25 MB the
    reviewer starts the check, and files stay 'unchecked' until then.
    """
    rows = repo.list_evidence(case_id)
    cache = st.session_state.setdefault("integrity", {}).setdefault(case_id, {})
    auto = sum(r.size_bytes for r in rows) <= AUTO_CHECK_BYTES
    now = time.time()
    out = {}
    for r in rows:
        hit = cache.get(r.evidence_id)
        if force or (auto and (hit is None or now - hit[2] > CHECK_EVERY_S)):
            ok = store.verify(Path(r.stored_path), r.sha256)
            hit = cache[r.evidence_id] = ("verified" if ok else "failed",
                                          datetime.now(IST).strftime("%d %b %Y, %H:%M:%S IST"), now)
        out[r.evidence_id] = (hit[0], hit[1]) if hit else ("unchecked", "")
    return out


def integrity_summary(states: dict[str, tuple[str, str]]) -> tuple[str, str]:
    n = len(states)
    bad = sum(1 for s, _ in states.values() if s == "failed")
    good = sum(1 for s, _ in states.values() if s == "verified")
    if not n:
        return "No files", ""
    if bad:
        return f"{bad} failed", f"of {n} stored files"
    if good == n:
        return "Verified", f"{n} of {n} files match SHA-256"
    return "Not yet verified", f"{good} of {n} files checked"


# ------------------------------------------------------------------ a finding
def finding_name(flag: Flag) -> str:
    return FINDING_NAMES.get(flag.subtype, flag.subtype.replace("_", " "))


def flag_badges(flag: Flag, status: str) -> str:
    out = badge(STATUS.get(status, status), status)
    if flag.needs_review and status == "open":
        out += badge("! Needs review", "review", "Low confidence band: check the source before relying on it")
    out += badge(f"{flag.confidence.band.capitalize()} confidence band", flag.confidence.band,
                 "Set by a fixed table from the rule, the evidence and the model. Not a probability.")
    return out + badge("Reviewed by a person" if status != "open" else "System finding, not reviewed", "neutral")


@dataclass(frozen=True)
class FaceOff:
    """Two facts that do not fit together, in the records' own words (or the clock times of the records)."""
    stated: str
    found: str
    gap: str
    heard: bool = False  # the first words come from speech recognition, not from a written record


CLAIM_FOR = {"amount_mismatch": "amount_sent", "identifier_mismatch": "upi_id", "claim_vs_evidence_location": "location",
             "time_conflict": "call_time", "claim_vs_activity": "asleep_or_away"}


def face_off(flag: Flag, by_id: dict[str, Event]) -> Optional[FaceOff]:
    """None unless both facts can be taken word for word from the stored records."""
    records = [by_id[i] for i in flag.event_ids if i in by_id]
    if flag.subtype not in CLAIM_FOR or len(records) < 2 or len(records) != len(flag.event_ids):
        return None
    first, others = records[0], records[1:]
    second = others[0]
    quotes = [c.quote for c in first.claims if c.kind == CLAIM_FOR[flag.subtype]
              and not (c.kind == "location" and c.value == second.place)]
    if flag.subtype == "amount_mismatch":
        hit = AMOUNT.search(second.text)
        found = hit.group(0) if hit else ""
    elif flag.subtype == "identifier_mismatch":
        found = _as_written(second.vpa, second.text)
    elif flag.subtype == "claim_vs_evidence_location":
        found = _as_written(second.place, second.text)
    else:
        found = ", ".join(_moment(e).strftime("%H:%M") for e in others if e.time_utc)
    if not quotes or not found or quotes[0] not in first.text:
        return None
    gap = ""
    if len(others) == 1 and first.time_utc and second.time_utc:
        mins = round(abs((_moment(second) - _moment(first)).total_seconds()) / 60)
        gap = f"{mins} min apart" if mins else "same minute"
    return FaceOff(quotes[0], found, gap, heard=bool(first.asr and first.asr.transcript_kind == "asr"))


def _moment(e: Event) -> datetime:
    return datetime.fromisoformat(e.time_utc).astimezone(IST)


def _as_written(value: Optional[str], text: str) -> str:
    hit = re.search(re.escape(value), text, re.I) if value else None
    return hit.group(0) if hit else ""


def _fact(text: str, heard: bool = False) -> str:
    kind = "ss-fact" + (" long" if len(text) > 18 else "") + (" heard" if heard else "")
    return f"<span class='{kind}'>{esc(text)}</span>"


def face_facts(face: FaceOff) -> str:
    """One line for lists: the two facts and the time between them."""
    first = "Heard on the call" if face.heard else "One record says"
    return (f"<div class='ss-versus'><div><span class='side'>{first}</span>{_fact(face.stated, face.heard)}</div>"
            f"<i>{esc(face.gap or 'against')}</i><div><span class='side'>Another record shows</span>{_fact(face.found)}</div></div>")


def lane_name(file: str) -> str:
    """Short label for a chart lane. The bundled demo files all share one long prefix."""
    return re.sub(r"^SYNTHETIC_case[A-Z]_", "", file)


def access_label(bound: str, host: str) -> tuple[str, str]:
    """(words, state). Local only if the server listens on this computer and the page was opened on it (no tunnel)."""
    from ui.demo import is_demo
    if is_demo():
        return "Public demo, synthetic only", "on"
    name = host.rsplit(":", 1)[0] if not host.endswith("]") else host
    if bound not in ("localhost", "127.0.0.1", "::1"):
        return "! Open to the network", "alert"
    if name not in ("", "localhost", "127.0.0.1", "[::1]"):
        return "! Shared by public link", "alert"
    return "This computer only", "on"


def reason_block(flag: Flag, face: Optional[FaceOff] = None) -> None:
    show(reason_markup(flag, face))


def reason_markup(flag: Flag, face: Optional[FaceOff] = None) -> str:
    r = flag.reason
    heard = bool(face and face.heard)
    first = "<div class='ss-layer extracted'>What speech recognition heard" if heard else "<div class='ss-layer source'>What the record states"
    gap = f"<span class='ss-gap'>{esc(face.gap)}</span>" if face and face.gap else ""
    second = "Another record" if len(flag.event_ids) > 1 else "What was checked"
    return ("<div class='ss-face'>"
         f"<div>{first}</div>{_fact(face.stated, heard) if face else ''}<p>{esc(r.stated)}</p></div>"
         f"<div><div class='ss-layer source'>{second}</div>{_fact(face.found) if face else ''}<p>{esc(r.observed)}</p></div>{gap}</div>"
         "<div class='ss-interp'>"
         "<div><div class='ss-layer interp'>SachSaar's interpretation <i>(not a confirmed fact)</i></div>"
         f"<p>{esc(r.inferred)}</p></div>"
         f"<div><div class='ss-layer interp'>What is not known</div><p>{esc(r.unverified)}</p></div></div>")


def confidence_block(flag: Flag) -> None:
    c = flag.confidence
    with st.expander(f"Why the {c.band} confidence band"):
        show("<ul class='ss-basis'>" + "".join(f"<li>{esc(b)}</li>" for b in c.basis) + "</ul>")
        st.caption(f"Rule type: {c.rule}. Evidence: {c.completeness}. Model involvement: {c.model.replace('_', ' ')}. "
                   f"Rule {flag.rule_id}, fixed parameters {flag.rule_params}. The band follows a fixed table "
                   "(docs/confidence.md); it is not a probability.")


# ------------------------------------------------------------------ original source
def extracted_terms(event: Event) -> list[str]:
    """The exact words the rules used from this record, as they appear in it."""
    terms = [c.quote for c in event.claims]
    if event.type in ("payment_debit", "email"):
        m = AMOUNT.search(event.text)
        terms += [m.group(0)] if m else []
        terms += [t for t in (event.place, event.vpa) if t]
    return [t for t in terms if t.strip()]


def underline(text: str, terms: Iterable[str]) -> str:
    """Escape text and underline terms. Only markup is added; the characters stay the same."""
    terms = sorted(set(terms), key=len, reverse=True)
    if not terms:
        return html.escape(text)
    out, pos = [], 0
    for m in re.finditer("|".join(re.escape(t) for t in terms), text, re.I):
        out += [html.escape(text[pos:m.start()]), "<u>", html.escape(m.group(0)), "</u>"]
        pos = m.end()
    return "".join(out) + html.escape(text[pos:])


def _highlight(text: str, span: Optional[tuple[int, int]], terms: Iterable[str] = ()) -> str:
    if not span or not (0 <= span[0] < span[1] <= len(text)):
        return underline(text, terms)
    a, b = span
    return html.escape(text[:a]) + "<mark>" + underline(text[a:b], terms) + "</mark>" + html.escape(text[b:])


def _lines_view(lines: list[str], target: int, span: Optional[tuple[int, int]], context: int = 6,
                terms: Iterable[str] = (), all_lines: bool = False) -> str:
    lo, hi = max(1, target - context), min(len(lines), target + context)
    out = []
    for n in range(lo, hi + 1):
        text = lines[n - 1]
        body = _highlight(text, span, terms) if n == target else underline(text, terms if all_lines else ())
        out.append(f"<span class='{'ln hit' if n == target else 'ln'}'><span class='no'>{n}</span><span>{body}</span></span>")
    return "<div class='ss-src'>" + "".join(out) + "</div>"


def not_located(reason: str) -> None:
    st.error(f"The original item could not be located: {reason}. No source text is shown.")


def source_viewer(case_id: str, event: Optional[Event], key: str, events: Iterable[Event] = (), context: int = 6) -> None:
    """The stored original, re-hashed now, at the exact line, row or second, then what was extracted from it."""
    if event is None:
        not_located("the event is not in the current processing run")
        return
    s = event.source
    try:
        ev_row = repo.get_evidence(case_id, s.evidence_id)
    except repo.NotFound:
        not_located(f"evidence {s.evidence_id} is not in this case")
        return
    path = Path(ev_row.stored_path)
    intact = store.verify(path, ev_row.sha256)
    zone = "" if event.time_status == "exact" else f", {event.time_status.replace('_', ' ')}"
    show(f"<div class='ss-meta'><b>{esc(s.label())}</b> "
         + badge("✓ Hash verified" if intact else "✕ Hash mismatch", "verified" if intact else "failed")
         + f"<br>{esc(KIND_NAMES.get(event.source_kind, event.source_kind))}, {esc(event.event_id)}, "
           f"SHA-256 <code>{ev_row.sha256[:16]}…</code>"
         + f"<br>{esc(ist_label(event.time_ist))}{esc(zone)}, written as <code>{esc(event.raw_time or 'no time')}</code></div>")
    if not intact:
        not_located("the stored original is missing or its hash no longer matches")
        return
    show("<div class='ss-layer source tight'>Original record</div>")
    terms = extracted_terms(event)
    if event.source_kind == "audio":
        _audio_view(event, path, events)
    elif event.source_kind == "pdf":
        _pdf_view(event, path)
    elif event.source_kind == "docx":
        _docx_view(event, path)
    elif event.source_kind == "sqlite":
        _sqlite_view(event, path)
    elif event.source_kind == "zip":
        _zip_view(path)
    elif event.source_kind in ("xml", "json"):
        _structured_text_view(event, path, terms)
    elif event.source_kind in ("sql", "log", "text") and s.line is not None:
        lines = read_text(path).splitlines()
        if s.line > len(lines):
            not_located(f"line {s.line} is past the end of the file")
            return
        show(_lines_view(lines, s.line, s.char_span, context, terms))
    elif s.row is not None:
        _csv_view(path, s.row, terms, context if context > 6 else max(1, context // 3))
    elif event.source_kind == "email":
        _email_view(path, s.line, terms)
    elif s.line is not None:
        lines = read_text(path).splitlines()
        if s.line > len(lines):
            not_located(f"line {s.line} is past the end of the file")
            return
        show(_lines_view(lines, s.line, s.char_span, context, terms))
    elif s.segment:
        show(f"<div class='ss-src'><span class='ln hit'><span class='no'>{esc(s.segment)}</span>"
             f"<span>{underline(event.text, terms)}</span></span></div>")
    else:
        not_located("the event has no line, row or audio pointer")
        return
    extracted(event)


def extracted(event: Event) -> None:
    parts = [f"Event type: <code>{esc(EVENT_NAMES.get(event.type, event.type))}</code>"]
    if event.amount is not None:
        parts.append(f"Amount: <code>{event.amount:,.2f}</code>")
    parts += [f"{k}: <code>{esc(v)}</code>" for k, v in (("Place", event.place), ("UPI ID", event.vpa)) if v]
    for label, key in (("Target", "target_number"), ("IMEI", "imei"), ("IMSI", "imsi"),
                       ("First CGI", "first_cgi"), ("Tower Lat/Long", "first_lat_lon"),
                       ("Call forwarding", "call_forwarding"), ("Table", "table"),
                       ("Level", "level"), ("XML path", "xml_path"), ("JSON path", "json_path"),
                       ("Parent archive", "archive_parent_evidence_id"),
                       ("Archive member", "archive_member_path")):
        if event.meta.get(key):
            parts.append(f"{label}: <code>{esc(event.meta[key])}</code>")
    for c in event.claims:
        how = ("" if c.explicit else ", implied") + (", by LLM" if c.extractor == "llm" else "")
        parts.append(f"Claim, {esc(CLAIM_NAMES.get(c.kind, c.kind))}: <code>{esc(c.value)}</code> from “{esc(c.quote)}”{how}")
    show("<div class='ss-ext'><div class='ss-layer extracted'>Extracted by SachSaar <i>(highlighted above where it "
         "appears in the record)</i></div>" + "<br>".join(parts) + "</div>")


def _csv_view(path: Path, row: int, terms: list[str], context: int) -> None:
    header, parsed = table_rows(table_text(path))
    data = [r.raw_cells for r in parsed]
    if not header or row > len(data):
        not_located(f"row {row} is past the end of the file")
        return
    body = ""
    for n in range(max(1, row - context), min(len(data), row + context) + 1):
        cells = "".join(f"<td{' class=nw' if len(c) <= 22 else ''}>{underline(c, terms) if n == row else esc(c)}</td>"
                        for c in data[n - 1])
        body += f"<tr{' class=hit' if n == row else ''}><td>{n}</td>{cells}</tr>"
    show("<div class='ss-wrap'><table class='ss-table ss-rows'><thead><tr><th>row</th>"
         + "".join(f"<th>{esc(h)}</th>" for h in header) + f"</tr></thead><tbody>{body}</tbody></table></div>")
    st.caption(f"Row {row} in full: " + " | ".join(f"{h}: {v}" for h, v in zip(header, data[row - 1])))


def _email_view(path: Path, line: Optional[int], terms: Iterable[str] = ()) -> None:
    lines = read_text(path).splitlines()
    target = line if line and line <= len(lines) else 1
    show(_lines_view(lines, target, None, context=40, terms=terms, all_lines=True))


def _pdf_view(event: Event, path: Path) -> None:
    from modules.ingestion.readers.pdf_file import pdf_preview

    target_page = int(event.meta.get("page") or 1)
    prev = pdf_preview(path, start_page=target_page, max_pages=1)
    if prev["metadata"]:
        st.caption("PDF metadata: " + " | ".join(f"{k}: {v}" for k, v in list(prev["metadata"].items())[:6]))
    for p in prev["pages"]:
        st.caption(f"Page {p['page']} of {prev['total_pages']}")
        st.code(p["text"][:15_000], language=None)


def _docx_view(event: Event, path: Path) -> None:
    from modules.ingestion.readers.docx_file import docx_preview

    prev = docx_preview(path, max_paragraphs=40, max_tables=5)
    if prev["metadata"]:
        st.caption("DOCX metadata: " + " | ".join(f"{k}: {v}" for k, v in prev["metadata"].items()))
    show(f"<div class='ss-src'><span class='ln hit'><span class='no'>{esc(event.source.segment or 'docx')}</span>"
         f"<span>{esc(event.text)}</span></span></div>")
    st.caption(f"Document contains {prev['total_paragraphs']} paragraph(s) and {prev['total_tables']} table(s).")


def _sqlite_view(event: Event, path: Path) -> None:
    from modules.ingestion.readers.sqlite_file import sqlite_preview

    tbl = event.meta.get("table")
    offset = max(0, (event.source.row or 1) - 3)
    prev = sqlite_preview(path, table=tbl, limit=10, offset=offset)
    if prev["selected_table"] and prev["headers"]:
        st.caption(f"Read-only SQLite table `{prev['selected_table']}` ({prev['total_rows']:,} total rows)")
        rows_html = []
        for idx, row in enumerate(prev["rows"], start=offset + 1):
            mark = " class='hit'" if event.source.row == idx else ""
            cells = "".join(f"<td>{esc(c)}</td>" for c in row)
            rows_html.append(f"<tr{mark}><td>{idx}</td>{cells}</tr>")
        show("<div class='ss-wrap'><table class='ss-table ss-rows'><thead><tr><th>row</th>"
             + "".join(f"<th>{esc(h)}</th>" for h in prev["headers"]) + f"</tr></thead><tbody>{''.join(rows_html)}</tbody></table></div>")
    else:
        show(f"<div class='ss-src'><span class='ln hit'><span class='no'>sqlite</span><span>{esc(event.text)}</span></span></div>")


def _zip_view(path: Path) -> None:
    from modules.ingestion.readers.zip_file import zip_preview

    prev = zip_preview(path)
    st.caption(f"ZIP archive: {prev['total_members']} member(s), {prev['total_uncompressed_bytes']:,} bytes uncompressed")
    if prev["members"]:
        table(["Member path", "Size", "Modified", "Status"], [
            [esc(m["path"]), f"{m['size_bytes']:,} B", esc(m["modified"]), esc(m["status"])]
            for m in prev["members"][:50]
        ])


def _structured_text_view(event: Event, path: Path, terms: Iterable[str] = ()) -> None:
    show(f"<div class='ss-src'><span class='ln hit'><span class='no'>{esc(event.source.segment or event.source_kind)}</span>"
         f"<span>{underline(event.text, terms)}</span></span></div>")
    raw = read_text(path)
    with st.expander(f"Preview stored {event.source_kind.upper()} (bounded)"):
        st.code(raw[:15_000], language=event.source_kind)


def _audio_view(event: Event, path: Path, events: Iterable[Event]) -> None:
    s, a = event.source, event.asr
    fmt = "audio/wav" if path.suffix.lower() == ".wav" else "audio/mpeg"
    st.audio(path.read_bytes(), format=fmt, start_time=int(math.floor(s.audio_start)),
             end_time=int(math.ceil(s.audio_end)) + 1)
    st.caption(f"Plays {s.audio_start:.1f}s to {s.audio_end:.1f}s of the original recording. "
               "The recording is the evidence; the transcript is not.")
    show("<div class='ss-layer extracted tight'>Transcript <i>("
         + ("hand-written" if a and a.transcript_kind == "reference_transcript" else "written by speech recognition, may contain errors")
         + ")</i></div>")
    near = sorted((e for e in events if e.source.evidence_id == s.evidence_id and e.source.audio_start is not None),
                  key=lambda e: e.source.audio_start) or [event]
    i = next((n for n, e in enumerate(near) if e.event_id == event.event_id), 0)
    show("<div class='ss-src'>" + "".join(
        f"<span class='{'ln hit' if e.event_id == event.event_id else 'ln'}'><span class='no'>{e.source.audio_start:.1f}s</span>"
        f"<span>{esc(e.sender)}: {esc(e.text)}</span></span>" for e in near[max(0, i - 2):i + 3]) + "</div>")
    if a is None:
        return
    kind = ("Hand-written reference transcript, not speech recognition" if a.transcript_kind == "reference_transcript"
            else f"Speech recognition: {a.engine} {a.model}")
    show(badge(kind) + (badge("! Uncertain segment", "review") if a.uncertain else ""))
    signals = {k: v for k, v in {"avg_logprob": a.avg_logprob, "no_speech_prob": a.no_speech_prob,
                                 "compression_ratio": a.compression_ratio}.items() if v is not None}
    if a.uncertain or signals:
        st.caption((f"Marked uncertain because {a.uncertain_reason}. " if a.uncertain else "")
                   + ("Raw signals, not probabilities: " + ", ".join(f"{k} {v}" for k, v in signals.items()) if signals else ""))


def events_frame(events: list[Event], flagged: dict[str, list[str]]) -> pd.DataFrame:
    return pd.DataFrame([{
        "Time (IST)": ist_label(e.time_ist) if e.time_ist else "No time",
        "Source": KIND_NAMES.get(e.source_kind, e.source_kind), "Event": EVENT_NAMES.get(e.type, e.type),
        "Sender": e.sender, "Text": e.text.replace("\n", " ")[:200],
        "Findings": ", ".join(flagged.get(e.event_id, [])), "Check": "! Needs review" if e.needs_review else "",
        "Location": e.source.label(), "event_id": e.event_id,
    } for e in events])
