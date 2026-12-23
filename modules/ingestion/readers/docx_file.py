"""Word document (.docx) forensic parser.

Validates the OOXML ZIP container (blocking ZIP bombs and path traversal and
verifying ``word/document.xml`` exists) before parsing paragraphs, headings,
tables, and core document properties with python-docx.
"""
from __future__ import annotations

import io
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from docx import Document
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table
from docx.text.paragraph import Paragraph

from modules.ingestion.readers.common import ParseContext, detect_language, parse_amount
from modules.ingestion.readers.written_time import single_time
from modules.ingestion.readers.zip_file import UnsafeZipError, inspect_zip_bytes
from modules.timeline.models import Event, SourceRef
from modules.timeline.time_normalizer import from_aware

MAX_DOCX_EVENTS = 5000


def validate_docx_bytes(data: bytes) -> None:
    """Validate actual .docx structure (OOXML ZIP containing word/document.xml) safely."""
    try:
        inspection = inspect_zip_bytes(data, extract_data=False)
    except UnsafeZipError as exc:
        raise ValueError(f"The Word document failed archive safety checks: {exc}") from exc
    names = {m.member_path.lower() for m in inspection.members}
    if "word/document.xml" not in names:
        raise ValueError("The file is named .docx but does not contain a valid Word document (word/document.xml missing).")
    try:
        Document(io.BytesIO(data))
    except Exception as exc:
        raise ValueError(f"The .docx file appears corrupted or encrypted: {exc}") from exc


def _dt_to_normalized(dt: datetime | None, raw_label: str):
    if dt is None:
        return from_aware(None, "")
    aware = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return from_aware(aware, raw_label, zone_confirmed=True)


def parse_docx(ctx: ParseContext) -> list[Event]:
    """Extract metadata, headings, paragraphs, and table rows from a .docx file in document order."""
    data = ctx.path.read_bytes()
    validate_docx_bytes(data)
    doc = Document(io.BytesIO(data))
    events: list[Event] = []

    # 1. Core document metadata (author, title, created, modified)
    cp = doc.core_properties
    meta_parts = []
    if cp.title:
        meta_parts.append(f"title={cp.title.strip()}")
    if cp.author:
        meta_parts.append(f"author={cp.author.strip()}")
    if cp.last_modified_by:
        meta_parts.append(f"last_modified_by={cp.last_modified_by.strip()}")
    created_t = _dt_to_normalized(cp.created, cp.created.isoformat() if cp.created else "")
    modified_t = _dt_to_normalized(cp.modified, cp.modified.isoformat() if cp.modified else "")
    if cp.created:
        meta_parts.append(f"created={cp.created.isoformat()}")
    if cp.modified:
        meta_parts.append(f"modified={cp.modified.isoformat()}")
    if meta_parts:
        events.append(
            Event(
                event_id=ctx.event_id("D1"),
                case_id=ctx.case_id,
                time_utc=created_t.utc,
                time_ist=created_t.ist,
                time_status=created_t.status,
                raw_time=created_t.raw,
                source=SourceRef(evidence_id=ctx.evidence_id, file=ctx.display_name, segment="document properties"),
                source_kind="docx",
                type="file_created",
                sender=(cp.author or "").strip()[:120],
                text=f"DOCX metadata: {', '.join(meta_parts)}",
                language="en",
                meta={
                    "file_name": ctx.display_name,
                    "title": (cp.title or "").strip(),
                    "author": (cp.author or "").strip(),
                    "created_utc": created_t.utc,
                    "modified_utc": modified_t.utc,
                },
                needs_review=False,
            )
        )

    # 2. Walk body paragraphs, headings, and tables in document reading order
    para_num = 0
    table_num = 0
    for child in doc.element.body.iterchildren():
        if len(events) >= MAX_DOCX_EVENTS:
            ctx.log.append(f"{ctx.display_name}: DOCX element cap ({MAX_DOCX_EVENTS}) reached; remaining content omitted")
            break
        if isinstance(child, CT_P):
            para = Paragraph(child, doc)
            text = " ".join(para.text.split()).strip()
            if not text:
                continue
            para_num += 1
            style_name = (para.style.name if para.style else "") or ""
            is_heading = style_name.lower().startswith("heading") or style_name.lower() == "title"
            t = single_time(text, ctx.meta) or from_aware(None, "")
            events.append(
                Event(
                    event_id=ctx.event_id(f"P{para_num}"),
                    case_id=ctx.case_id,
                    time_utc=t.utc,
                    time_ist=t.ist,
                    time_status=t.status,
                    raw_time=t.raw,
                    source=SourceRef(
                        evidence_id=ctx.evidence_id,
                        file=ctx.display_name,
                        line=para_num,
                        segment=f"{'heading' if is_heading else 'paragraph'} {para_num}",
                    ),
                    source_kind="docx",
                    type="document_heading" if is_heading else "document_paragraph",
                    sender=(cp.author or "").strip()[:120],
                    text=text[:2000],
                    language=detect_language(text),
                    amount=parse_amount(text),
                    meta={"style": style_name} if style_name else {},
                    needs_review=t.status not in ("exact", "missing"),
                )
            )
        elif isinstance(child, CT_Tbl):
            table = Table(child, doc)
            table_num += 1
            headers: list[str] = []
            for r_idx, row in enumerate(table.rows, start=1):
                if len(events) >= MAX_DOCX_EVENTS:
                    break
                cells = [" ".join(c.text.split()).strip() for c in row.cells]
                if not any(cells):
                    continue
                if r_idx == 1:
                    headers = cells
                    row_text = f"Table {table_num} headers: " + " | ".join(cells)
                else:
                    if headers and len(headers) == len(cells):
                        row_text = f"Table {table_num} row {r_idx}: " + ", ".join(
                            f"{h}={v}" for h, v in zip(headers, cells) if v
                        )
                    else:
                        row_text = f"Table {table_num} row {r_idx}: " + " | ".join(cells)
                t = single_time(row_text, ctx.meta) or from_aware(None, "")
                events.append(
                    Event(
                        event_id=ctx.event_id(f"T{table_num}R{r_idx}"),
                        case_id=ctx.case_id,
                        time_utc=t.utc,
                        time_ist=t.ist,
                        time_status=t.status,
                        raw_time=t.raw,
                        source=SourceRef(
                            evidence_id=ctx.evidence_id,
                            file=ctx.display_name,
                            row=r_idx,
                            segment=f"table {table_num}",
                        ),
                        source_kind="docx",
                        type="document_table_row",
                        sender="",
                        text=row_text[:2000],
                        language=detect_language(row_text),
                        amount=parse_amount(row_text),
                        meta={"table": table_num, "row": r_idx},
                        needs_review=t.status not in ("exact", "missing"),
                    )
                )
    return events


def docx_preview(path: Path, max_paragraphs: int = 80, max_tables: int = 10) -> dict[str, Any]:
    """Structured metadata, paragraphs, and tables preview for the Source Viewer."""
    doc = Document(str(path))
    cp = doc.core_properties
    metadata = {
        "title": (cp.title or "").strip(),
        "author": (cp.author or "").strip(),
        "last_modified_by": (cp.last_modified_by or "").strip(),
        "created": cp.created.isoformat() if cp.created else "",
        "modified": cp.modified.isoformat() if cp.modified else "",
    }
    paras = []
    for p in doc.paragraphs:
        txt = " ".join(p.text.split()).strip()
        if txt:
            style = (p.style.name if p.style else "") or ""
            paras.append({"index": len(paras) + 1, "style": style, "text": txt})
    tables = []
    for t_idx, tbl in enumerate(doc.tables[:max_tables], start=1):
        rows = [[" ".join(c.text.split()).strip() for c in r.cells] for r in tbl.rows[:30]]
        tables.append({"table": t_idx, "total_rows": len(tbl.rows), "rows": rows})
    return {
        "metadata": {k: v for k, v in metadata.items() if v},
        "total_paragraphs": len(paras),
        "paragraphs": paras[:max_paragraphs],
        "total_tables": len(doc.tables),
        "tables": tables,
    }
