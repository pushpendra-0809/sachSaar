"""Three ways in, one kind of event out.

  read_case_folder   raw files: chats .txt, SMS / call log / file metadata .csv, e-mails .eml, recordings .wav
  read_events_file   events.json, either the SachSaar app's format or the team repository's (Himani's extraction)

Nothing is guessed. A source without a stated time zone is read in its configured default and marked "assumed".
What a format does not carry is written as "not provided". Files and records that cannot be used are listed.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from pydantic import ValidationError

from modules.timeline.models import CaseSettings, Claim, Event, SourceMeta, SourceRef, Transcript
from modules.timeline.transcript_events import transcript_to_events
from modules.ingestion.hashing import compute_sha256
from modules.ingestion.readers.chat import parse_chat
from modules.ingestion.readers.common import ParseContext, open_text
from modules.ingestion.readers.email_file import parse_email
from modules.ingestion.readers.cdr import EXCEL_EXTENSIONS, read_header_for_path as table_header_for_path
from modules.ingestion.readers.docx_file import parse_docx
from modules.ingestion.readers.json_file import parse_json_evidence
from modules.ingestion.readers.log_file import parse_log
from modules.ingestion.readers.pdf_file import parse_pdf
from modules.ingestion.readers.sql_file import parse_sql
from modules.ingestion.readers.sqlite_file import parse_sqlite
from modules.ingestion.readers.tables import parse_call_log, parse_file_meta, parse_sms
from modules.ingestion.readers.text_file import detect_txt_structure, parse_text
from modules.ingestion.readers.xml_file import parse_xml
from modules.ingestion.readers.zip_file import inspect_zip_bytes, parse_zip
from modules.timeline.time_normalizer import IST, from_aware, instant, zone

READERS = {
    "chat": parse_chat,
    "sms": parse_sms,
    "call_log": parse_call_log,
    "file_meta": parse_file_meta,
    "email": parse_email,
    "xml": parse_xml,
    "sql": parse_sql,
    "sqlite": parse_sqlite,
    "zip": parse_zip,
    "log": parse_log,
    "text": parse_text,
    "json": parse_json_evidence,
    "pdf": parse_pdf,
    "docx": parse_docx,
}
AUDIO = {".wav", ".mp3", ".m4a", ".flac", ".ogg"}
NOT_EVIDENCE = {"case_notes.json", "ground_truth.json"}
TRANSCRIPTS = Path(__file__).resolve().parents[2] / "data" / "synthetic_cases" / "transcripts"
DEFAULT_ZONE = "Asia/Kolkata"
MISSING = "not provided"


class InputError(ValueError):
    """The input as a whole cannot be used."""


@dataclass
class Loaded:
    case_id: str
    events: list[Event]
    settings: CaseSettings
    synthetic: bool = False
    notes: list[str] = field(default_factory=list)
    problems: list[dict] = field(default_factory=list)  # files or records that could not be used


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as err:
        raise InputError(f"{path}: {err}") from err


def read_notes(path: Optional[Path]) -> dict:
    if path is None:
        return {}
    notes = read_json(path)
    if not isinstance(notes, dict):
        raise InputError(f"{path}: expected a JSON object")
    return notes


def settings_from(notes: dict) -> CaseSettings:
    try:
        return CaseSettings.model_validate({k: notes[k] for k in CaseSettings.model_fields if k in notes})
    except ValidationError as err:
        raise InputError(f"case notes: {err}") from err


# ---- raw files -------------------------------------------------------------------------------------------------

def guess_kind(path: Path) -> Optional[str]:
    suffix = path.suffix.lower()
    if suffix in AUDIO:
        return "audio"
    if suffix == ".eml":
        return "email"
    if suffix == ".txt":
        with open_text(path) as f:
            head = "".join(line for _, line in zip(range(50), f))
        return detect_txt_structure(head)
    if suffix in {".xml", ".sql", ".log", ".json", ".pdf", ".docx", ".zip"}:
        return suffix.lstrip(".")
    if suffix in {".sqlite", ".sqlite3", ".db"}:
        return "sqlite"
    if suffix == ".csv" or suffix in EXCEL_EXTENSIONS:
        cols = {h.lower() for h in table_header_for_path(path)}
        if "body" in cols:
            return "sms"
        if "number" in cols:
            return "call_log"
        if "file_name" in cols:
            return "file_meta"
    return None


def source_meta(path: Path, notes: dict, default_zone: Optional[str]) -> Optional[SourceMeta]:
    """The zone is confirmed only when the case notes state it for this file. Otherwise: the file's own
    default_timezone, then --default-tz, then the case's default_timezone, then IST. All of those are "assumed"."""
    given = dict((notes.get("sources") or {}).get(path.name) or {})
    kind = given.get("kind") or guess_kind(path)
    return None if kind is None else meta_from(given, kind, notes, default_zone)


def meta_from(given: dict, kind: str, notes: dict, default_zone: Optional[str] = None) -> SourceMeta:
    stated = given.get("timezone")
    name = stated or given.get("default_timezone") or default_zone or notes.get("default_timezone") or DEFAULT_ZONE
    if kind != "email":  # an e-mail's Date header carries its own offset
        zone(name)
    return SourceMeta(kind=kind, timezone=name, timezone_confirmed=bool(stated) and given.get("timezone_confirmed", True),
                      date_order=given.get("date_order", "DMY"), recording_start=given.get("recording_start"))


def find_transcript(audio: Path) -> Optional[Transcript]:
    """A saved speech-recognition result for exactly this recording, matched by SHA-256. Never a hand-written one."""
    digest = compute_sha256(audio)
    for p in sorted(TRANSCRIPTS.glob(f"{digest}__*.json")):
        return Transcript.model_validate({**read_json(p), "cached": True})
    return None


def read_case_folder(folder: Path, default_zone: Optional[str] = None) -> Loaded:
    if not folder.is_dir():
        raise InputError(f"{folder}: no such folder")
    notes_path = folder / "case_notes.json"
    notes = read_notes(notes_path if notes_path.exists() else None)
    out = Loaded(str(notes.get("case_id") or folder.name), [], settings_from(notes), notes.get("synthetic") is True)
    if not notes:
        out.notes.append("No case_notes.json: every time zone is assumed, and rules that need the account holder, the "
                         "contacts or the bank's sender IDs cannot raise a flag.")
    files = sorted(p for p in folder.iterdir() if p.is_file() and p.name not in NOT_EVIDENCE and not p.name.startswith("."))
    for name in sorted(set(notes.get("sources") or {}) - {p.name for p in files}):
        out.problems.append({"file": name, "error": "listed in the case notes but not in the folder"})
    for n, path in enumerate(files, start=1):
        try:
            meta = source_meta(path, notes, default_zone)
            if meta is None:
                out.problems.append({"file": path.name, "error": "not a kind of file this engine reads"})
                continue
            ctx = ParseContext(out.case_id, f"EV{n:02d}", path.name, path, meta, out.settings, out.notes)
            if meta.kind == "audio":
                transcript = find_transcript(path)
                if transcript is None:
                    out.problems.append({"file": path.name, "error": "no transcript for this recording in transcripts/"})
                    continue
                new = transcript_to_events(ctx, transcript)
            elif meta.kind == "zip":
                new = parse_zip(ctx)
                new += _read_zip_members_cli(path, out, n, notes, default_zone)
            else:
                new = READERS[meta.kind](ctx)
            if not new:
                out.problems.append({"file": path.name, "error": "no records recognised"})
            out.events += new
        except Exception as err:  # one bad file must not stop the case
            out.problems.append({"file": path.name, "error": f"{err.__class__.__name__}: {err}"})
    from modules.flags.claims import add_claims
    add_claims(out.events)
    return out


def _read_zip_members_cli(
    zip_path: Path,
    out: Loaded,
    parent_idx: int,
    notes: dict,
    default_zone: Optional[str],
) -> list[Event]:
    """Safely extract and parse supported members from a ZIP in folder-based CLI mode."""
    import tempfile

    events: list[Event] = []
    inspection = inspect_zip_bytes(zip_path.read_bytes(), extract_data=True)
    for m_idx, member in enumerate(inspection.members, start=1):
        if member.encrypted or member.data is None:
            out.problems.append({"file": f"{zip_path.name}::{member.member_path}", "error": member.skip_reason or "encrypted"})
            continue
        if member.filename.lower().endswith(".zip"):
            continue
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_file = Path(tmp_dir) / member.filename
            tmp_file.write_bytes(member.data)
            try:
                m_meta = source_meta(tmp_file, notes, default_zone)
                if m_meta is None or m_meta.kind not in READERS or m_meta.kind == "zip":
                    continue
                m_ctx = ParseContext(
                    out.case_id,
                    f"EV{parent_idx:02d}M{m_idx:02d}",
                    f"{zip_path.name}::{member.member_path}",
                    tmp_file,
                    m_meta,
                    out.settings,
                    out.notes,
                )
                for ev in READERS[m_meta.kind](m_ctx):
                    ev.meta["archive_parent_file"] = zip_path.name
                    ev.meta["archive_member_path"] = member.member_path
                    events.append(ev)
            except Exception as err:
                out.problems.append({
                    "file": f"{zip_path.name}::{member.member_path}",
                    "error": f"{err.__class__.__name__}: {err}",
                })
    return events


# ---- events.json -----------------------------------------------------------------------------------------------

def read_events_file(path: Path, notes_path: Optional[Path] = None, default_zone: Optional[str] = None) -> Loaded:
    return from_events(read_json(path), read_notes(notes_path), default_zone, path.name)


def from_events(data: Any, notes: Optional[dict] = None, default_zone: Optional[str] = None, name: str = "events") -> Loaded:
    notes = notes or {}
    records = data.get("events") if isinstance(data, dict) else data
    if not isinstance(records, list):
        raise InputError(f"{name}: expected a list of events, or an object with an \"events\" list")
    team = any(isinstance(r, dict) and "event_type" in r for r in records)
    out = Loaded(str(notes.get("case_id") or ""), [], settings_from(notes), notes.get("synthetic") is True)
    zone_name = default_zone or notes.get("default_timezone") or DEFAULT_ZONE
    zone(zone_name)
    ids = set()
    for i, r in enumerate(records):
        try:
            if team:
                e = from_team_event(r, out.case_id or "CASE", zone_name, notes)
            else:
                e = check_time(Event.model_validate(r), out.notes)
                ids.add(e.case_id)
            out.events.append(e)
        except (ValidationError, ValueError, KeyError, TypeError, AttributeError) as err:
            out.problems.append({"file": name, "error": f"event {i}: {err.__class__.__name__}: {err}", "record": r})
    if len(ids) > 1:
        raise InputError(f"the events belong to more than one case: {', '.join(sorted(ids))}")
    out.case_id = out.case_id if team else (ids.pop() if ids else out.case_id)
    out.case_id = out.case_id or "CASE"
    if team:
        from modules.flags.claims import add_claims
        out.notes.append("Team format: it has no original time text, file name, line or row, sender, amount or UPI ID "
                         "field. These are written as \"not provided\", and values are read only from the quote.")
        add_claims([e for e in out.events if not e.claims])
    if not notes:
        out.notes.append("No case notes: rules that need the account holder, the contacts or the bank's sender IDs "
                         "cannot raise a flag.")
    return out


def from_team_event(r: dict, case_id: str, default_zone: str, notes: dict) -> Event:
    """One event from schemas/events.schema.json in the team repository.

    event_date is when the described thing happened, as the extraction step understood it. A date with no offset is
    read in the default zone and marked assumed. Exactly midnight is what a date without a time turns into, so it is
    marked ambiguous, as is any date the extraction called approximate or relative.
    """
    src = r["source"]
    raw = r.get("event_date")
    moment = datetime.fromisoformat(raw) if raw else None
    status = "missing"
    if moment is not None:
        precise = r.get("date_precision") == "exact" and (moment.hour, moment.minute, moment.second) != (0, 0, 0)
        status = "exact" if moment.tzinfo and precise else "assumed" if precise else "ambiguous"
        moment = moment if moment.tzinfo else moment.replace(tzinfo=zone(default_zone))
    t = from_aware(moment, "")
    start, end = src.get("start_time"), src.get("end_time")
    names = notes.get("evidence_files") or {}
    e = Event(
        event_id=r["event_id"], case_id=case_id, time_utc=t.utc, time_ist=t.ist, time_status=status,
        raw_time=f"{raw} (as extracted; original text {MISSING})" if raw else "",
        source=SourceRef(evidence_id=src["evidence_id"], file=names.get(src["evidence_id"]) or f"evidence {src['evidence_id']}",
                         audio_start=start, audio_end=end if end is not None else start,
                         segment=src.get("segment_id") or (None if start is not None else "(quote only)")),
        source_kind="audio" if src.get("transcript_id") else "unknown", type=r["event_type"],
        sender=(r.get("actors") or [""])[0], text=src["quote"],
        meta={"description": r["description"], "extraction_confidence": r["confidence"]}, needs_review=status != "exact")
    from modules.flags.claims import add_claims
    from modules.flags.places import canonical
    add_claims([e])
    city = canonical(r.get("location") or "")
    if city and not any(c.kind == "location" for c in e.claims):
        e.claims.append(Claim(kind="location", value=city, quote=r["location"], explicit=False, extractor="llm"))
    return e


def check_time(e: Event, notes: list[str]) -> Event:
    """One spelling for every time, worked out again from time_utc. A doubtful time is marked; its text is kept."""
    if not e.time_utc:
        return e
    try:
        if len(e.time_utc) <= 10:
            raise ValueError("a date without a time")
        moment = instant(e.time_utc)
    except ValueError:
        notes.append(f"{e.event_id}: time_utc \"{e.time_utc}\" cannot be read, so the event is undated.")
        return e.model_copy(update={"time_utc": None, "time_ist": None, "time_status": "missing",
                                    "raw_time": e.raw_time or e.time_utc, "needs_review": True})
    update: dict[str, Any] = {"time_utc": moment.isoformat(), "time_ist": moment.astimezone(IST).isoformat()}
    doubt = None
    if not _has_offset(e.time_utc):
        doubt = "assumed"
        notes.append(f"{e.event_id}: time_utc has no offset and was read as UTC.")
    if e.time_ist and not _same_moment(e.time_ist, moment):
        doubt = "ambiguous"
        notes.append(f"{e.event_id}: time_utc and time_ist name different moments. time_utc was used.")
    if doubt:
        update |= {"time_status": doubt, "needs_review": True}
    return e.model_copy(update=update)


def _has_offset(iso: str) -> bool:
    return iso.endswith(("Z", "z")) or "+" in iso[10:] or "-" in iso[10:]


def _same_moment(iso: str, moment: datetime) -> bool:
    try:
        return instant(iso if _has_offset(iso) else iso + "+05:30") == moment
    except ValueError:
        return False
