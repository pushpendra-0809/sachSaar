"""CSV and Excel exports: bank SMS, call logs (including operator CDRs) and file metadata.
One event per data row; the row number counts data rows from 1 (the header is not counted)."""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator

from modules.timeline.time_normalizer import TABLE_FORMATS, is_epoch_ms, parse_epoch_ms, parse_local
from modules.timeline.models import Event, SourceRef
from modules.flags.places import find_place
from modules.ingestion.readers.cdr import (
    CDR_DATE,
    CDR_DIRECTIONS,
    CDR_DURATION,
    CDR_NUMBER,
    CDR_TIME,
    CDR_TYPE,
    EXCEL_EXTENSIONS,
    canonical_phone,
    cdr_header_row,
    clean_cdr_value,
    excel_to_csv,
    extract_cdr_meta,
    header_cells,
    normalize_cdr,
    parse_lat_lon,
    read_header_for_path as table_header_for_path,
)
from modules.ingestion.readers.common import ParseContext, detect_language, open_text, parse_amount

VPA = re.compile(r"VPA\s+([\w.\-]+@[a-zA-Z]+)")
EXTRA_COMMAS = "more columns than the header (an unquoted comma?); the last column was rejoined"
TXN_PLACE = re.compile(r"\bat\s+(.+?)\s+on\s", re.I)


@dataclass(frozen=True)
class CsvRow:
    values: dict[str, str]
    raw_cells: list[str]
    extra_commas: bool = False


def table_text(path: Path) -> str:
    """Return CSV text for either a CSV file or an Excel workbook."""
    if path.suffix.lower() in EXCEL_EXTENSIONS:
        return excel_to_csv(path.read_bytes(), path.suffix.lower())
    with open_text(path) as f:
        return normalize_cdr(f.read())


def table_rows(text: str) -> tuple[list[str], list[CsvRow]]:
    return table_header(io.StringIO(text)), list(iter_table(io.StringIO(text)))


def table_header(lines: Iterable[str]) -> list[str]:
    return header_cells(lines)


def iter_table(lines: Iterable[str]) -> Iterator[CsvRow]:
    """Data rows one at a time. An unclosed quote cannot swallow the file: csv stops at its field size limit."""
    reader = csv.reader(lines)
    cols = [(h or "").strip().lower() for h in next(reader, [])]
    for raw in reader:
        if not raw:  # a completely blank line; a row of empty cells is still a record
            continue
        extra = len(raw) > len(cols)
        if extra and cols:
            fixed = [c.strip() for c in raw[: len(cols) - 1]] + [",".join(raw[len(cols) - 1 :]).strip()]
        else:
            fixed = [c.strip() for c in raw[: len(cols)]] + [""] * max(0, len(cols) - len(raw))
        yield CsvRow(values={k: v for k, v in zip(cols, fixed) if k}, raw_cells=fixed, extra_commas=extra)


def _needs_cdr_norm(path: Path) -> bool:
    if path.suffix.lower() in EXCEL_EXTENSIONS:
        return True
    with open_text(path) as f:
        head = [line for _, line in zip(range(45), f)]
    rows = list(csv.reader(io.StringIO("".join(head))))
    first = {" ".join(str(c or "").split()).lower() for c in rows[0]} if rows else set()
    if {"datetime", "number", "direction", "duration_s"} <= first or "body" in first or "file_name" in first:
        return False
    return cdr_header_row(rows) is not None


def _rows(ctx: ParseContext) -> Iterator[CsvRow]:
    if _needs_cdr_norm(ctx.path):
        stream = io.TextIOWrapper(io.BytesIO(table_text(ctx.path).encode("utf-8")), encoding="utf-8")
        try:
            ctx.stream = stream
            for n, row in enumerate(iter_table(stream), start=1):
                if row.extra_commas:
                    ctx.log.append(f"{ctx.display_name} row {n}: {EXTRA_COMMAS}")
                yield row
        finally:
            stream.close()
        return
    with open_text(ctx.path) as f:
        ctx.stream = f
        for n, row in enumerate(iter_table(f), start=1):
            if row.extra_commas:
                ctx.log.append(f"{ctx.display_name} row {n}: {EXTRA_COMMAS}")
            yield row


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
    return list(iter_sms(ctx))


def iter_sms(ctx: ParseContext) -> Iterator[Event]:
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
        yield Event(
            event_id=ctx.event_id(f"R{row_no}"), case_id=ctx.case_id,
            time_utc=t.utc, time_ist=t.ist, time_status=t.status, raw_time=raw_time,
            source=SourceRef(evidence_id=ctx.evidence_id, file=ctx.display_name, row=row_no),
            source_kind="sms", type=kind, sender=row.get("sender") or row.get("address") or "",
            text=body, language=detect_language(body),
            amount=parse_amount(body) if kind in ("payment_debit", "payment_credit", "otp_sms") else None,
            place=place, vpa=vpa.group(1).lower() if vpa else None, meta=_note(csv_row),
            needs_review=t.status != "exact" or csv_row.extra_commas,
        )


def parse_call_log(ctx: ParseContext) -> list[Event]:
    return list(iter_call_log(ctx))


def iter_call_log(ctx: ParseContext) -> Iterator[Event]:
    by_number = {v: k for k, v in ctx.settings.contacts.items()}
    by_canon = {canonical_phone(v): k for k, v in ctx.settings.contacts.items() if canonical_phone(v)}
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
        yield Event(
            event_id=ctx.event_id(f"R{row_no}"), case_id=ctx.case_id,
            time_utc=t.utc, time_ist=t.ist, time_status=t.status, raw_time=row.get("datetime", ""),
            source=SourceRef(evidence_id=ctx.evidence_id, file=ctx.display_name, row=row_no),
            source_kind="call_log", type="call", sender=who, text=text, language="en",
            meta={"number": number, "direction": row.get("direction", ""), "duration_s": duration,
                  "recording": row.get("recording", ""), **cdr_meta, **_note(csv_row)},
            needs_review=t.status != "exact" or csv_row.extra_commas,
        )


def parse_file_meta(ctx: ParseContext) -> list[Event]:
    return list(iter_file_meta(ctx))


def iter_file_meta(ctx: ParseContext) -> Iterator[Event]:
    for row_no, csv_row in enumerate(_rows(ctx), start=1):
        row = csv_row.values
        created = _time(ctx, row.get("created", ""))
        modified = _time(ctx, row.get("modified", ""))
        yield Event(
            event_id=ctx.event_id(f"R{row_no}"), case_id=ctx.case_id,
            time_utc=created.utc, time_ist=created.ist, time_status=created.status, raw_time=row.get("created", ""),
            source=SourceRef(evidence_id=ctx.evidence_id, file=ctx.display_name, row=row_no),
            source_kind="file_meta", type="file_created", sender=row.get("origin", ""),
            text=f"{row.get('file_name', '?')} created {row.get('created', '?')}, modified {row.get('modified', '?')}",
            language="en",
            meta={"file_name": row.get("file_name", ""), "created_utc": created.utc, "modified_utc": modified.utc,
                  **_note(csv_row)},
            needs_review=created.status != "exact" or csv_row.extra_commas,
        )
