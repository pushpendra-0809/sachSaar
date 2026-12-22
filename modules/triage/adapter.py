"""Read-only: turns what the pipeline already produced into a CaseContext. The only file that knows both sides."""
from __future__ import annotations

from typing import Any, Iterable, Optional

from modules.flags.pipeline import Result
from modules.triage.models import CaseContext, CaseEvent, CaseFlag, SourceFile

POINTER = ("file", "line", "row", "audio_start", "audio_end", "segment")


def event(e: Any) -> CaseEvent:
    """An event of modules/timeline, or the app's own event: both have the same fields where it matters."""
    pointer = {k: v for k in POINTER if (v := getattr(e.source, k, None)) is not None}
    ids = [c.value for c in e.claims if c.kind == "upi_id"] + ([e.vpa] if e.vpa else [])
    return CaseEvent(
        event_id=e.event_id, evidence_id=e.source.evidence_id, pointer=pointer, transcript_id=getattr(e.source, "transcript_id", None),
        kind=e.source_kind, sender=e.sender, text=e.text, time_utc=e.time_utc, time_status=e.time_status, amount=e.amount,
        upi_ids=tuple(dict.fromkeys(ids)), unsure_speech=bool(e.asr and e.asr.uncertain))


def from_result(result: Result, files: Optional[Iterable[SourceFile]] = None) -> CaseContext:
    """From modules/flags: the outcome of run_case or run_events."""
    events = tuple(event(e) for e in result.events)
    known = {f.evidence_id: f for f in files or ()}
    for e in events:
        known.setdefault(e.evidence_id, SourceFile(evidence_id=e.evidence_id, file=e.pointer["file"]))
    names = {f.file for f in known.values()}
    for n, p in enumerate((p for p in result.problems if p.get("file") not in names | {"(rules)"} and "record" not in p), start=1):
        known[f"UNREAD{n:02d}"] = SourceFile(evidence_id=f"UNREAD{n:02d}", file=str(p["file"]), problem=str(p["error"]))
    flags = tuple(CaseFlag(flag_id=f.flag_id, rule=f.subtype, reason=f.reason, not_shown=f.not_shown, event_ids=tuple(f.event_ids),
                           support=round(f.confidence * 100)) for f in result.flags)
    return CaseContext(case_id=result.case_id, files=tuple(known.values()), events=events, flags=flags)
