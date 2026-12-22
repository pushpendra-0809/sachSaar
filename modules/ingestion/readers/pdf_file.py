"""PDF: one event per page, one more for each line that carries a full date and time, and one for the document's own
creation date. A page with no text in it (a scan) goes through text recognition."""
from __future__ import annotations

import re
from pathlib import Path

import pypdfium2 as pdfium

from modules.ingestion.readers import ocr
from modules.ingestion.readers.common import ParseContext, detect_language, parse_amount
from modules.ingestion.readers.written_time import single_time
from modules.timeline.models import Event, SourceRef
from modules.timeline.time_normalizer import NormalizedTime, from_aware, parse_local

PAGES = 10  # per part
VERSION = f"pdf-1/{ocr.VERSION}"
PDF_DATE = re.compile(r"D:(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})(?:(Z)|([+-])(\d{2})'?(\d{2})?)?")


def page_count(path: Path) -> int:
    with pdfium.PdfDocument(path) as doc:
        return len(doc)


def look(path: Path, part: int) -> dict:
    """Pages part*PAGES+1 onwards. The file is read page by page, not loaded."""
    out: dict = {"pages": [], "created": ""}
    with pdfium.PdfDocument(path) as doc:
        if part == 0:
            out["created"] = doc.get_metadata_dict().get("CreationDate", "")
        for n in range(part * PAGES, min(len(doc), (part + 1) * PAGES)):
            page = doc[n]
            textpage = page.get_textpage()
            text = textpage.get_text_range().replace("\r\n", "\n").strip()
            textpage.close()
            found: dict = {"n": n + 1, "text": text, "how": "text in the file"}
            if len(text) < 10:
                found["how"] = "text not read: a scan, and no text recognition on this computer"
                if ocr.available():
                    picture = page.render(scale=2).to_pil()
                    lines = ocr.read(picture, *picture.size)
                    found |= {"how": "read from a scan", "text": "\n".join(r["text"] for r in lines),
                              "confidence": round(sum(r["confidence"] for r in lines) / len(lines), 2) if lines else None}
            page.close()
            out["pages"].append(found)
    return out


def to_events(ctx: ParseContext, found: dict) -> list[Event]:
    events = []

    def add(suffix: str, kind: str, segment: str, text: str, t: NormalizedTime, **meta) -> None:
        events.append(Event(
            event_id=ctx.event_id(suffix), case_id=ctx.case_id, time_utc=t.utc, time_ist=t.ist, time_status=t.status, raw_time=t.raw,
            source=SourceRef(evidence_id=ctx.evidence_id, file=ctx.display_name, segment=segment), source_kind="pdf", type=kind,
            text=text, language=detect_language(text), amount=parse_amount(text) if kind == "document_line" else None,
            meta={k: v for k, v in meta.items() if v is not None}, needs_review=t.status != "exact"))

    if found["created"]:
        t = _pdf_date(found["created"], ctx)
        add("D1", "file_created", "document properties", f"PDF created {found['created']}", t,
            time_kind="file_created" if t.utc else None, time_from="PDF CreationDate" if t.utc else None)
    for page in found["pages"]:
        add(f"P{page['n']}", "document_page", f"page {page['n']}", page["text"], from_aware(None, ""),
            how=page["how"], extraction_confidence=page.get("confidence"))
        for i, line in enumerate(page["text"].split("\n"), start=1):
            t = single_time(line, ctx.meta)
            if t:
                scan = page["how"] == "read from a scan"
                add(f"P{page['n']}L{i}", "document_line", f"page {page['n']} line {i}", line.strip(),
                    NormalizedTime(t.raw, t.utc, t.ist, "assumed") if scan else t,
                    how=page["how"], time_kind="recorded", time_from="written in the page", extraction_confidence=page.get("confidence"))
    return events


def _pdf_date(raw: str, ctx: ParseContext) -> NormalizedTime:
    m = PDF_DATE.match(raw)
    if not m:
        return from_aware(None, raw)
    y, mo, d, h, mi, s, z, sign, oh, om = m.groups()
    offset = "+00:00" if z else f"{sign}{oh}:{om or '00'}" if sign else ""
    t = parse_local(f"{y}-{mo}-{d} {h}:{mi}:{s}{offset}", [], ctx.meta.timezone, ctx.meta.timezone_confirmed)
    return NormalizedTime(raw, t.utc, t.ist, t.status)
