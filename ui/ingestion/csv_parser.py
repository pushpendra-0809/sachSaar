"""CSV and Excel exports: bank SMS, call logs (including operator CDRs) and file metadata.
One event per data row; the row number counts data rows from 1 (the header is not counted)."""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from modules.ingestion.readers.cdr import (
    CDR_DATE,
    CDR_DIRECTIONS,
    CDR_DURATION,
    CDR_NUMBER,
    CDR_TIME,
    CDR_TYPE,
    EXCEL_EXTENSIONS,
    canonical_phone,
    clean_cdr_value,
    excel_to_csv,
    extract_cdr_meta,
    normalize_cdr,
)
from modules.timeline.time_normalizer import TABLE_FORMATS, is_epoch_ms, parse_epoch_ms, parse_local
from ui.contracts.schemas import Event, SourceRef
from ui.extraction.places import find_place
from ui.ingestion.common import ParseContext, detect_language, parse_amount, read_text

VPA = re.compile(r"VPA\s+([\w.\-]+@[a-zA-Z]+)")
EXTRA_COMMAS = "more columns than the header (an unquoted comma?); the last column was rejoined"
TXN_PLACE = re.compile(r"\bat\s+(.+?)\s+on\s", re.I)


@dataclass(frozen=True)
class CsvRow:
    values: dict[str, str]
    raw_cells: list[str]
    extra_commas: bool = False


def table_rows(text: str) -> tuple[list[str], list[CsvRow]]:
    reader = csv.reader(io.StringIO(text))
    try:
        raw_header = next(reader)
    except StopIteration:
        return [], []
    header = [(h or "").strip() for h in raw_header]
    cols = [h.lower() for h in header]
    rows: list[CsvRow] = []
    for raw in reader:
        if not raw:  # a completely blank line; a row of empty cells is still a record
            continue
        extra = len(raw) > len(cols)
        if extra and cols:
            fixed = [c.strip() for c in raw[: len(cols) - 1]] + [",".join(raw[len(cols) - 1 :]).strip()]
        else:
            fixed = [c.strip() for c in raw[: len(cols)]] + [""] * max(0, len(cols) - len(raw))
        rows.append(CsvRow(values={k: v for k, v in zip(cols, fixed) if k}, raw_cells=fixed, extra_commas=extra))
    return header, rows


@lru_cache(maxsize=8)
def _table_text_cached(path_str: str, mtime_ns: int, size: int) -> str:
    path = Path(path_str)
    if path.suffix.lower() in EXCEL_EXTENSIONS:
        return excel_to_csv(path.read_bytes(), path.suffix.lower())
    return normalize_cdr(read_text(path))


def table_text(path: Path) -> str:
    """Return CSV text for either a CSV file or an Excel workbook (cached by path, mtime, size)."""
    st = path.stat()
    return _table_text_cached(str(path.resolve()), st.st_mtime_ns, st.st_size)


def _rows(ctx: ParseContext) -> list[CsvRow]:
    _, rows = table_rows(table_text(ctx.path))
    ctx.log += [f"{ctx.display_name} row {n}: {EXTRA_COMMAS}" for n, r in enumerate(rows, start=1) if r.extra_commas]
    return rows


def _note(row: CsvRow) -> dict:
    return {"review_note": EXTRA_COMMAS} if row.extra_commas else {}


def _time(ctx: ParseContext, raw: str):
    if is_epoch_ms(raw):
        return parse_epoch_ms(raw)
    return parse_local(raw, TABLE_FORMATS, ctx.meta.timezone, ctx.meta.timezone_confirmed)


def classify_sms(body: str) -> str:
    b = body.lower()
    if "otp" in b:
        return "otp_sms"
    if "debited" in b or "spent" in b:
        return "payment_debit"
    if "credited" in b:
        return "payment_credit"
    if any(k in b for k in ("kyc", "a/c", "bank")):
        return "bank_notice"
    return "other_sms"


def parse_sms(ctx: ParseContext) -> list[Event]:
    events = []
    for row_no, csv_row in enumerate(_rows(ctx), start=1):
        row = csv_row.values
        raw_time = row.get("datetime") or row.get("date") or ""
        body = row.get("body", "")
        t = _time(ctx, raw_time)
        kind = classify_sms(body)
        place = None
        if kind == "payment_debit":
            m = TXN_PLACE.search(body)
            hit = find_place(m.group(1)) if m else None
            place = hit.place if hit else None
        vpa = VPA.search(body)
        events.append(Event(
            event_id=ctx.event_id(f"R{row_no}"), case_id=ctx.case_id,
            time_utc=t.utc, time_ist=t.ist, time_status=t.status, raw_time=raw_time,
            source=SourceRef(evidence_id=ctx.evidence_id, file=ctx.display_name, row=row_no),
            source_kind="sms", type=kind, sender=row.get("sender") or row.get("address") or "",
            text=body, language=detect_language(body),
            amount=parse_amount(body) if kind in ("payment_debit", "payment_credit", "otp_sms") else None,
            place=place, vpa=vpa.group(1).lower() if vpa else None, meta=_note(csv_row),
            needs_review=t.status != "exact" or csv_row.extra_commas,
        ))
    return events


def parse_call_log(ctx: ParseContext) -> list[Event]:
    by_number = {v: k for k, v in ctx.settings.contacts.items()}
    by_canon = {canonical_phone(v): k for k, v in ctx.settings.contacts.items() if canonical_phone(v)}
    events = []
    for row_no, csv_row in enumerate(_rows(ctx), start=1):
        row = csv_row.values
        t = _time(ctx, row.get("datetime", ""))
        number = clean_cdr_value(row.get("number", ""))
        who = by_number.get(number) or by_canon.get(canonical_phone(number)) or number
        dur_raw = clean_cdr_value(row.get("duration_s", ""))
        duration = int(dur_raw or 0) if (dur_raw or "0").isdigit() else 0
        direction = row.get("direction", "?")
        if direction.lower().startswith("sms"):
            text = f"{direction} {number} ({who})"
        else:
            text = f"{direction} call {number} ({who}), {duration} s"
        if row.get("recording"):
            text += f", recording {row['recording']}"
        cdr_meta = extract_cdr_meta(row)
        events.append(Event(
            event_id=ctx.event_id(f"R{row_no}"), case_id=ctx.case_id,
            time_utc=t.utc, time_ist=t.ist, time_status=t.status, raw_time=row.get("datetime", ""),
            source=SourceRef(evidence_id=ctx.evidence_id, file=ctx.display_name, row=row_no),
            source_kind="call_log", type="call", sender=who, text=text, language="en",
            meta={"number": number, "direction": row.get("direction", ""), "duration_s": duration,
                  "recording": row.get("recording", ""), **cdr_meta, **_note(csv_row)},
            needs_review=t.status != "exact" or csv_row.extra_commas,
        ))
    return events


def parse_file_meta(ctx: ParseContext) -> list[Event]:
    events = []
    for row_no, csv_row in enumerate(_rows(ctx), start=1):
        row = csv_row.values
        created = _time(ctx, row.get("created", ""))
        modified = _time(ctx, row.get("modified", ""))
        events.append(Event(
            event_id=ctx.event_id(f"R{row_no}"), case_id=ctx.case_id,
            time_utc=created.utc, time_ist=created.ist, time_status=created.status, raw_time=row.get("created", ""),
            source=SourceRef(evidence_id=ctx.evidence_id, file=ctx.display_name, row=row_no),
            source_kind="file_meta", type="file_created", sender=row.get("origin", ""),
            text=f"{row.get('file_name', '?')} created {row.get('created', '?')}, modified {row.get('modified', '?')}",
            language="en",
            meta={"file_name": row.get("file_name", ""), "created_utc": created.utc, "modified_utc": modified.utc,
                  **_note(csv_row)},
            needs_review=created.status != "exact" or csv_row.extra_commas,
        ))
    return events
