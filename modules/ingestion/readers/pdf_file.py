"""PDF: one event per page, one more for each line that carries a full date and time, and one for the document's own
creation date. A page with no text in it (a scan) goes through text recognition."""
from __future__ import annotations

import io
import re
from pathlib import Path
from typing import Any

from modules.ingestion.readers import ocr
from modules.ingestion.readers.common import ParseContext, detect_language, parse_amount
from modules.ingestion.readers.written_time import single_time
from modules.timeline.models import Event, SourceRef
from modules.timeline.time_normalizer import NormalizedTime, from_aware, parse_local

PAGES = 10  # per part
MAX_PDF_PAGES = 200
VERSION = f"pdf-1/{ocr.VERSION}"
PDF_DATE = re.compile(r"D:(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})(?:(Z)|([+-])(\d{2})'?(\d{2})?)?")


def _load_pdfium():
    """Lazily import pypdfium2 so DLL load failures never break startup or text PDFs."""
    try:
        import pypdfium2 as pdfium
        return pdfium
    except Exception:
        return None


def _pypdf_metadata(reader) -> dict[str, str]:
    raw_meta = reader.metadata or {}
    out: dict[str, str] = {}
    for k, v in raw_meta.items():
        if v is None:
            continue
        key = str(k).lstrip("/")
        val = str(v).strip()
        if key and val:
            out[key] = val
    return out


def _open_pypdf(src: Path | bytes):
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(src)) if isinstance(src, (bytes, bytearray)) else PdfReader(str(src))
    if reader.is_encrypted:
        try:
            if not reader.decrypt(""):
                raise ValueError("The PDF document is password-encrypted and cannot be read without a password.")
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError("The PDF document is password-encrypted and cannot be read.") from exc
    return reader


def validate_pdf_bytes(data: bytes) -> None:
    """Verify PDF magic header and check that the PDF is readable and not password-encrypted."""
    if not data[:5] == b"%PDF-":
        raise ValueError("The file is named .pdf but does not have a valid %PDF- header.")
    try:
        reader = _open_pypdf(data)
        if len(reader.pages) == 0:
            raise ValueError("The PDF document has no pages.")
    except ValueError:
        raise
    except Exception as pypdf_exc:
        pdfium = _load_pdfium()
        if pdfium is None:
            raise ValueError(f"The PDF document appears corrupted or password-protected: {pypdf_exc}") from pypdf_exc
        try:
            doc = pdfium.PdfDocument(data)
            n = len(doc)
            doc.close()
            if n == 0:
                raise ValueError("The PDF document has no pages.")
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(f"The PDF document appears corrupted or password-protected: {exc}") from exc


def page_count(path: Path) -> int:
    try:
        return len(_open_pypdf(path).pages)
    except Exception:
        pdfium = _load_pdfium()
        if pdfium is None:
            raise
        with pdfium.PdfDocument(path) as doc:
            return len(doc)


def _render_ocr_page(path: Path, page_index: int) -> dict[str, Any] | None:
    pdfium = _load_pdfium()
    if pdfium is None or not ocr.available():
        return None
    try:
        with pdfium.PdfDocument(path) as doc:
            page = doc[page_index]
            picture = page.render(scale=2).to_pil()
            page.close()
        lines = ocr.read(picture, *picture.size)
        return {
            "how": "read from a scan",
            "text": "\n".join(r["text"] for r in lines),
            "confidence": round(sum(r["confidence"] for r in lines) / len(lines), 2) if lines else None,
        }
    except Exception:
        return None


def look(path: Path, part: int) -> dict:
    """Pages part*PAGES+1 onwards. The file is read page by page, not loaded."""
    out: dict = {"pages": [], "created": "", "modified": "", "metadata": {}}
    try:
        reader = _open_pypdf(path)
        if part == 0:
            meta_dict = _pypdf_metadata(reader)
            out["metadata"] = meta_dict
            out["created"] = meta_dict.get("CreationDate", "")
            out["modified"] = meta_dict.get("ModDate", "")
        total = len(reader.pages)
        for n in range(part * PAGES, min(total, (part + 1) * PAGES)):
            raw_text = reader.pages[n].extract_text() or ""
            text = raw_text.replace("\r\n", "\n").strip()
            found: dict = {"n": n + 1, "text": text, "how": "text in the file"}
            if len(text) < 10:
                found["how"] = "text not read: a scan, and no text recognition on this computer"
                ocr_res = _render_ocr_page(path, n)
                if ocr_res is not None:
                    found |= ocr_res
            out["pages"].append(found)
        return out
    except Exception:
        pdfium = _load_pdfium()
        if pdfium is None:
            raise
    with pdfium.PdfDocument(path) as doc:
        if part == 0:
            meta_dict = {k: str(v).strip() for k, v in (doc.get_metadata_dict() or {}).items() if v}
            out["metadata"] = meta_dict
            out["created"] = meta_dict.get("CreationDate", "")
            out["modified"] = meta_dict.get("ModDate", "")
        for n in range(part * PAGES, min(len(doc), (part + 1) * PAGES)):
            page = doc[n]
            textpage = page.get_textpage()
            text = textpage.get_text_range().replace("\r\n", "\n").strip()
            textpage.close()
            found = {"n": n + 1, "text": text, "how": "text in the file"}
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

    created_raw = found.get("created", "")
    modified_raw = found.get("modified", "")
    pdf_meta = found.get("metadata") or {}
    if created_raw or modified_raw or pdf_meta:
        t = _pdf_date(created_raw, ctx) if created_raw else from_aware(None, "")
        mod_t = _pdf_date(modified_raw, ctx) if modified_raw else from_aware(None, "")
        desc = f"PDF created {created_raw}" if created_raw else "PDF metadata: " + ", ".join(
            f"{k}={v}" for k, v in list(pdf_meta.items())[:6]
        )
        add("D1", "file_created", "document properties", desc, t,
            file_name=ctx.display_name,
            created_utc=t.utc,
            modified_utc=mod_t.utc,
            title=pdf_meta.get("Title"),
            author=pdf_meta.get("Author"),
            time_kind="file_created" if t.utc else None, time_from="PDF CreationDate" if t.utc else None)
    for page in found["pages"]:
        add(f"P{page['n']}", "document_page", f"page {page['n']}", page["text"], from_aware(None, ""),
            how=page["how"], page=page["n"], extraction_confidence=page.get("confidence"))
        for i, line in enumerate(page["text"].split("\n"), start=1):
            t = single_time(line, ctx.meta)
            if t:
                scan = page["how"] == "read from a scan"
                add(f"P{page['n']}L{i}", "document_line", f"page {page['n']} line {i}", line.strip(),
                    NormalizedTime(t.raw, t.utc, t.ist, "assumed") if scan else t,
                    how=page["how"], page=page["n"], time_kind="recorded", time_from="written in the page",
                    extraction_confidence=page.get("confidence"))
    return events


def parse_pdf(ctx: ParseContext) -> list[Event]:
    """Read a PDF page-by-page in bounded batches for UI and single-case ingestion."""
    total = page_count(ctx.path)
    limit = min(total, MAX_PDF_PAGES)
    if total > limit:
        ctx.log.append(f"{ctx.display_name}: indexed first {limit} of {total} PDF pages (bounded preview)")
    events: list[Event] = []
    parts = max(1, (limit + PAGES - 1) // PAGES)
    for part in range(parts):
        found = look(ctx.path, part)
        events.extend(to_events(ctx, found))
    return events


def pdf_preview(path: Path, start_page: int = 1, max_pages: int = 10) -> dict[str, Any]:
    """Paginated page-by-page PDF preview + document metadata for Source Viewer."""
    try:
        reader = _open_pypdf(path)
        total = len(reader.pages)
        meta = _pypdf_metadata(reader)
        lo = max(0, start_page - 1)
        hi = min(total, lo + max_pages)
        pages = []
        for idx in range(lo, hi):
            txt = (reader.pages[idx].extract_text() or "").replace("\r\n", "\n").strip()
            pages.append({"page": idx + 1, "text": txt or "(no embedded text — scanned or blank page)"})
        return {"total_pages": total, "metadata": meta, "pages": pages}
    except Exception:
        pdfium = _load_pdfium()
        if pdfium is None:
            raise
    with pdfium.PdfDocument(path) as doc:
        total = len(doc)
        meta = {k: str(v).strip() for k, v in (doc.get_metadata_dict() or {}).items() if v}
        lo = max(0, start_page - 1)
        hi = min(total, lo + max_pages)
        pages = []
        for idx in range(lo, hi):
            page = doc[idx]
            tp = page.get_textpage()
            txt = tp.get_text_range().replace("\r\n", "\n").strip()
            tp.close()
            page.close()
            pages.append({"page": idx + 1, "text": txt or "(no embedded text — scanned or blank page)"})
    return {"total_pages": total, "metadata": meta, "pages": pages}


def _pdf_date(raw: str, ctx: ParseContext) -> NormalizedTime:
    m = PDF_DATE.match(raw)
    if not m:
        return from_aware(None, raw)
    y, mo, d, h, mi, s, z, sign, oh, om = m.groups()
    offset = "+00:00" if z else f"{sign}{oh}:{om or '00'}" if sign else ""
    t = parse_local(f"{y}-{mo}-{d} {h}:{mi}:{s}{offset}", [], ctx.meta.timezone, ctx.meta.timezone_confirmed)
    return NormalizedTime(raw, t.utc, t.ist, t.status)
