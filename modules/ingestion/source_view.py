"""The exact place an event points at, read from the stored original without loading the whole file."""
from __future__ import annotations

import re
from itertools import islice
from pathlib import Path

from modules.ingestion.case_store import CaseStore
from modules.ingestion.readers import media
from modules.ingestion.readers.common import iter_lines, open_text
from modules.ingestion.readers.tables import iter_table, table_header
from modules.timeline.models import Event


def open_source(store: CaseStore, e: Event) -> dict:
    """{kind: lines | rows | sound | picture, ...} plus the path of the original."""
    row = store.files("evidence_id=?", (e.source.evidence_id,))[0]
    path, s = Path(row["stored"]), e.source
    if s.line is not None:
        first = max(1, s.line - 4)
        return {"kind": "lines", "path": path, "at": s.line, "lines": list(enumerate(islice(iter_lines(path), first - 1, s.line + 4), start=first))}
    if s.row is not None:
        first = max(1, s.row - 3)
        with open_text(path) as f:
            header = table_header(f)
            f.seek(0)
            rows = [(n, r.raw_cells) for n, r in enumerate(islice(iter_table(f), first - 1, s.row + 3), start=first)]
        return {"kind": "rows", "path": path, "at": s.row, "header": header, "rows": rows}
    if e.source_kind == "pdf":
        import pypdfium2 as pdfium
        page = re.match(r"page (\d+)", s.segment or "")
        with pdfium.PdfDocument(path) as doc:
            return {"kind": "picture", "path": path, "picture": doc[int(page.group(1)) - 1 if page else 0].render(scale=1.5).to_pil(), "lines": []}
    if e.source_kind == "image":
        return {"kind": "picture", "path": path, "picture": path, "lines": e.meta.get("lines", [])}
    out = {"kind": "sound", "path": path, "start": s.audio_start, "end": s.audio_end}
    if e.type == "screen_text":
        return {"kind": "picture", "path": path, "picture": media.frame_at(path, s.audio_start), "lines": e.meta.get("lines", [])}
    return out | {"wav": media.clip(path, s.audio_start, s.audio_end)}
