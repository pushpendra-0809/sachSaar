"""Runs the whole pipeline for one case and stores the result as a processing run.

ingest (already done at upload) -> integrity check -> parse -> transcribe -> extract claims
-> timeline -> rules -> store. A failure in one file is recorded and the rest of the case
still runs; nothing is silently skipped.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path

from modules.ingestion.readers.common import ParseContext as CoreParseContext
from modules.ingestion.readers.docx_file import parse_docx
from modules.ingestion.readers.json_file import parse_json_evidence
from modules.ingestion.readers.log_file import parse_log
from modules.ingestion.readers.pdf_file import parse_pdf
from modules.ingestion.readers.redaction import redact_pii
from modules.ingestion.readers.sql_file import parse_sql
from modules.ingestion.readers.sqlite_file import parse_sqlite
from modules.ingestion.readers.text_file import parse_text
from modules.ingestion.readers.xml_file import parse_xml
from modules.ingestion.readers.zip_file import parse_zip
from modules.timeline.models import CaseSettings as CoreCaseSettings, SourceMeta as CoreSourceMeta
from ui.services.engine import run_rules
from modules.timeline.timeline import build_timeline
from ui.config import get_settings
from ui.contracts.schemas import Event, Flag, SourceMeta, Transcript
from ui.db import repo
from ui.extraction.extract import extract_claims
from ui.ingestion import store
from ui.ingestion.chat_parser import parse_chat
from ui.ingestion.common import ParseContext
from ui.ingestion.csv_parser import parse_call_log, parse_file_meta, parse_sms
from ui.ingestion.email_parser import parse_email
from ui.review import audit
from ui.services.case_service import case_settings
from ui.transcription.engine import get_transcript
from ui.transcription.segments import transcript_to_events


def _adapt(reader):
    def _run(ctx: ParseContext) -> list[Event]:
        core_ctx = CoreParseContext(
            case_id=ctx.case_id,
            evidence_id=ctx.evidence_id,
            display_name=ctx.display_name,
            path=ctx.path,
            meta=CoreSourceMeta.model_validate(ctx.meta.model_dump(include={"kind", "timezone", "timezone_confirmed", "date_order", "recording_start"})),
            settings=CoreCaseSettings.model_validate(ctx.settings.model_dump()),
            log=ctx.log,
        )
        return [Event.model_validate(e.model_dump(mode="json")) for e in reader(core_ctx)]
    return _run


PARSERS = {
    "chat": parse_chat,
    "sms": parse_sms,
    "call_log": parse_call_log,
    "file_meta": parse_file_meta,
    "email": parse_email,
    "xml": _adapt(parse_xml),
    "sql": _adapt(parse_sql),
    "sqlite": _adapt(parse_sqlite),
    "zip": _adapt(parse_zip),
    "log": _adapt(parse_log),
    "text": _adapt(parse_text),
    "json": _adapt(parse_json_evidence),
    "pdf": _adapt(parse_pdf),
    "docx": _adapt(parse_docx),
}


@dataclass
class RunResult:
    run_id: int
    status: str
    events: list[Event]
    flags: list[Flag]
    log: list[str]
    failures: list[dict] = field(default_factory=list)
    transcripts: list[Transcript] = field(default_factory=list)
    extractor: str = "regex"


def process_case(case_id: str, actor: str, extractor: str = "regex") -> RunResult:
    settings = get_settings()
    case = repo.get_case(case_id)
    notes = case_settings(case_id)
    run_id = repo.start_run(case_id, extractor)
    repo.update_case(case_id, processing_status="processing")
    audit.log("processing_started", actor, case_id, run_id=run_id, extractor=extractor)
    log: list[str] = [f"case {case_id}: {case.title}"]
    failures: list[dict] = []
    events: list[Event] = []
    transcripts: list[Transcript] = []

    seconds: dict[str, float] = {}
    t0 = time.perf_counter()
    for ev in repo.list_evidence(case_id, role="evidence"):
        path = Path(ev.stored_path)
        if not store.verify(path, ev.sha256):
            failures.append({"evidence_id": ev.evidence_id, "file": ev.original_filename,
                             "error": "integrity check failed: stored file missing or changed"})
            log.append(f"{ev.original_filename}: SKIPPED, hash does not match the upload")
            continue
        try:
            meta = SourceMeta.model_validate(ev.source_meta)
        except Exception:
            failures.append({"evidence_id": ev.evidence_id, "file": ev.original_filename,
                             "error": "source details (kind, time zone) are missing or invalid"})
            continue
        ctx = ParseContext(case_id=case_id, evidence_id=ev.evidence_id, display_name=ev.original_filename,
                           path=path, meta=meta, settings=notes, log=log)
        try:
            if meta.kind == "audio":
                transcript = get_transcript(path, ev.sha256, ev.original_filename, settings, log)
                if transcript is None:
                    failures.append({"evidence_id": ev.evidence_id, "file": ev.original_filename,
                                     "error": "not transcribed: live speech recognition failed on this file (reason in the run log)"
                                     if settings.asr_live else
                                     "not transcribed: no saved transcript, and live speech recognition is off"})
                    continue
                transcripts.append(transcript)
                new = transcript_to_events(ctx, transcript)
            else:
                new = PARSERS[meta.kind](ctx)
        except Exception as err:  # a malformed file must not stop the case
            safe_err = redact_pii(f"{err.__class__.__name__}: {err}")
            failures.append({"evidence_id": ev.evidence_id, "file": ev.original_filename,
                             "error": safe_err})
            log.append(f"{ev.original_filename}: parse failed ({err.__class__.__name__})")
            continue
        # Preserve archive parent provenance on events extracted from ZIP members
        parent_id = (ev.provenance or {}).get("archive_parent_evidence_id")
        if parent_id:
            member_path = (ev.provenance or {}).get("archive_member_path", "")
            for item in new:
                item.meta["archive_parent_evidence_id"] = parent_id
                if member_path:
                    item.meta["archive_member_path"] = member_path
        log.append(f"{ev.original_filename}: {len(new)} events")
        events += new

    seconds["verify, parse and read transcripts"] = time.perf_counter() - t0
    effective_extractor = extractor
    if extractor in {"llm", "unified"} and not case.synthetic and not (settings.llm_is_local and settings.llm_on_device):
        log.append("External LLM blocked for non-synthetic case; fell back to the regex extractor")
        effective_extractor = "regex"
    try:
        t0 = time.perf_counter()
        used = extract_claims(events, effective_extractor, settings, log)
        seconds["extract claims"] = time.perf_counter() - t0
        log.append(f"claims extracted with {used}: {sum(len(e.claims) for e in events)}")
        t0 = time.perf_counter()
        timeline = build_timeline(events)
        seconds["build timeline"] = time.perf_counter() - t0
        log += [f"WARNING {w}" for w in timeline.warnings]
        t0 = time.perf_counter()
        flags = run_rules(case_id, timeline.all, notes)
        seconds["check rules"] = time.perf_counter() - t0
        log.append(f"{len(flags)} flags raised ({sum(f.needs_review for f in flags)} in the low band, sent to manual review)")
    except Exception as err:
        failures.append({"evidence_id": "", "file": "(pipeline)", "error": f"{err.__class__.__name__}: {err}"})
        log.append(f"pipeline failed ({err.__class__.__name__}: {err})")
        repo.finish_run(case_id, run_id, "failed", log, failures, {"extractor": effective_extractor, "transcripts": []}, [], [])
        repo.update_case(case_id, processing_status="failed")
        audit.log("processing_failed", actor, case_id, run_id=run_id, error=f"{err.__class__.__name__}: {err}")
        return RunResult(run_id, "failed", [], [], log, failures, transcripts, effective_extractor)

    status = "failed" if not timeline.all and failures else ("partial" if failures else "ok")
    engine_info = {"extractor": used,
                   "transcripts": [{"file": t.audio_file, "kind": t.kind, "engine": t.engine, "model": t.model,
                                    "cached": t.cached} for t in transcripts],
                   "seconds": {k: round(v, 5) for k, v in seconds.items()}}
    repo.finish_run(case_id, run_id, status, log, failures, engine_info, timeline.all, flags)
    repo.update_case(case_id, processing_status=status)
    _write_exports(case_id, timeline.all, flags, transcripts)
    audit.log("processing_finished", actor, case_id, run_id=run_id, status=status, events=len(timeline.all),
              flags=len(flags), failures=len(failures))
    return RunResult(run_id, status, timeline.all, flags, log, failures, transcripts, used)


def _write_exports(case_id: str, events: list[Event], flags: list[Flag], transcripts: list[Transcript]) -> None:
    out = store.case_root(case_id) / "processed"
    out.mkdir(parents=True, exist_ok=True)
    (out / "events.json").write_text(json.dumps([e.model_dump(mode="json") for e in events], indent=2,
                                                ensure_ascii=False), encoding="utf-8")
    (out / "flags.json").write_text(json.dumps([f.model_dump(mode="json") for f in flags], indent=2,
                                               ensure_ascii=False), encoding="utf-8")
    (out / "transcripts.json").write_text(json.dumps([t.model_dump(mode="json") for t in transcripts], indent=2,
                                                     ensure_ascii=False), encoding="utf-8")
