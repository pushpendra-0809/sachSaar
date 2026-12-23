"""Large live cases: import a folder by its path, work through it in the background, show results as they come.

    python -m modules.ingestion.large_case start  CASE_ID /path/to/folder     import and process
    python -m modules.ingestion.large_case status CASE_ID
    python -m modules.ingestion.large_case pause  CASE_ID                     stops after the current part
    python -m modules.ingestion.large_case resume CASE_ID                     also after a crash or a restart

One worker process per case, one heavy job at a time on the computer. Order: chats, tables and e-mails, then PDFs and
photos, then audio, then video. Each finished part is saved at once, so a run that is stopped or killed goes on from
there. New files put in the folder while it runs are picked up. SYNTHETIC evidence only (docs/CONTRIBUTING.md).
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import platform
import shutil
import stat
import subprocess
import sys
import time
import traceback
from itertools import islice
from pathlib import Path
from typing import Callable, Iterator, Optional

try:
    import fcntl
    import resource
except ImportError:  # Windows
    fcntl = resource = None
    import msvcrt

import modules.flags  # noqa: F401  (first: modules.ingestion.inputs and modules.flags import each other)
from modules.flags.claims import regex_claims
from modules.flags.rules import HOME, detect, is_speech, needs_a_time
from modules.ingestion.case_store import FINISHED, Cache, CaseStore, case_dir, home, natural
from modules.ingestion.hashing import compute_sha256
from modules.ingestion.inputs import DEFAULT_ZONE, guess_kind, meta_from, read_notes, settings_from
from modules.ingestion.metadata import REPO_ROOT, build_evidence_metadata, metadata_path_for_id, validate_evidence_id, write_metadata_json
from modules.ingestion.readers import image_file, media, ocr, pdf_file
from modules.ingestion.readers.chat import iter_chat
from modules.ingestion.readers.common import ParseContext, detect_language
from modules.ingestion.readers.docx_file import parse_docx
from modules.ingestion.readers.email_file import parse_email
from modules.ingestion.readers.json_file import parse_json_evidence
from modules.ingestion.readers.log_file import parse_log
from modules.ingestion.readers.sql_file import parse_sql
from modules.ingestion.readers.sqlite_file import parse_sqlite
from modules.ingestion.readers.tables import iter_call_log, iter_file_meta, iter_sms
from modules.ingestion.readers.text_file import parse_text
from modules.ingestion.readers.xml_file import parse_xml
from modules.ingestion.readers.zip_file import parse_zip
from modules.timeline.models import AsrSignals, CaseSettings, Event, SourceMeta, SourceRef
from modules.timeline.time_normalizer import TABLE_FORMATS, from_aware, parse_local
from modules.timeline.timeline import SANITY_DAYS
from modules.timeline.transcript_events import uncertainty

TEXT = {"chat": iter_chat, "sms": iter_sms, "call_log": iter_call_log, "file_meta": iter_file_meta}
STRUCTURED = {
    "xml": parse_xml,
    "sql": parse_sql,
    "sqlite": parse_sqlite,
    "zip": parse_zip,
    "log": parse_log,
    "text": parse_text,
    "json": parse_json_evidence,
    "docx": parse_docx,
}
IMAGES = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".tif", ".tiff", ".bmp", ".gif"}
SOUND = {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".amr", ".wma"}
VIDEO = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".3gp", ".webm"}
PRIORITY = {
    "chat": 1, "sms": 1, "call_log": 1, "file_meta": 1,
    "email": 2, "xml": 2, "sql": 2, "sqlite": 2, "log": 2, "text": 2, "json": 2, "zip": 2, "docx": 2,
    "pdf": 3, "image": 4, "audio": 5, "video": 6,
}
ANSWER_KEYS = {"ground_truth.json"}  # never opened
NOTES = "case_notes.json"
BATCH = 2000
HASH_PIECE = 4 << 20
UNHEARD = "speech, but no words recognised"
BIG_EMAIL = 64 << 20
FREE_SPACE = 2 << 30     # left free on the disk whatever happens
DATED_BY_EXPORT = ("chat", "sms", "email", "audio", "call_log", "file_meta")  # the kinds whose day/month order can be misread


class Paused(Exception):
    pass


class NotStored(ValueError):
    """The file could not be taken in; the message says why."""


# ---- taking files in -----------------------------------------------------------------------------------------------

def kind_of(path: Path) -> Optional[str]:
    suffix = path.suffix.lower()
    for kind, suffixes in (("image", IMAGES), ("audio", SOUND), ("video", VIDEO), ("pdf", {".pdf"})):
        if suffix in suffixes:
            return kind
    return guess_kind(path)


def create(case_id: str, folder: Path, synthetic: bool = True) -> CaseStore:
    folder = Path(folder).expanduser().resolve()
    if not folder.is_dir():
        raise ValueError(f"{folder} is not a folder on this computer")
    if home() == folder or folder in home().parents:
        raise ValueError("SachSaar keeps its own files inside that folder; choose the evidence folder itself")
    validate_evidence_id(case_id)
    if (case_dir(case_id) / "case.db").exists() and CaseStore(case_id).get("folder") != str(folder):
        raise ValueError(f"{case_id} already exists for another folder; choose another case ID")
    store = CaseStore(case_id, create=True)
    if store.get("folder") is None:
        notes = read_notes(folder / NOTES if (folder / NOTES).exists() else None)
        settings_from(notes)  # refuse unusable notes now, not halfway through
        store.put(folder=str(folder), notes=notes, synthetic=synthetic, created=time.time(), state="waiting")
        if not notes:
            store.put(notes_missing=True)
    return store


def scan(store: CaseStore) -> int:
    """List files that are new or changed since the last look. Reads names and sizes, and the header row of a CSV."""
    root = Path(store.get("folder"))
    known = {(r["name"], r["size"], r["mtime_ns"]) for r in store.files()}
    number = store.db.execute("SELECT COALESCE(MAX(file_id),0) FROM files").fetchone()[0]
    found = []
    for folder, subs, names in os.walk(root, followlinks=False):
        subs[:] = sorted(s for s in subs if not s.startswith("."))
        found += [Path(folder) / n for n in names if not n.startswith(".")]
    added = 0
    # Of two copies the first is kept: files the case notes describe come first, then those in outer folders.
    described = set((store.get("notes") or {}).get("sources") or {})
    for path in sorted(found, key=lambda p: (p.name not in described, len(p.parts), natural(p.relative_to(root).as_posix()))):
        name = path.relative_to(root).as_posix()
        if path.name in ANSWER_KEYS or name == NOTES or path.is_symlink():
            continue
        try:
            st = path.stat()
        except OSError:
            continue
        if (name, st.st_size, st.st_mtime_ns) in known:
            continue
        kind, error = None, "not a kind of file this engine reads"
        try:
            kind = ((store.get("notes") or {}).get("sources") or {}).get(path.name, {}).get("kind") or kind_of(path)
        except Exception as err:
            error = f"cannot be opened: {err}"
        if st.st_size == 0:
            kind, error = None, "the file is empty"
        number += 1
        added += 1
        store.db.execute(
            "INSERT INTO files(file_id,evidence_id,path,name,size,mtime_ns,kind,priority,state,error) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (number, f"EV{number:02d}", str(path), name, st.st_size, st.st_mtime_ns, kind, PRIORITY.get(kind, 9),
             "waiting" if kind in PRIORITY else "unsupported", None if kind in PRIORITY else error))
    store.put(last_look=time.time())
    return added


def instant_copy(source: Path, target: Path) -> str:
    """An APFS clone takes no extra space and never changes when the source does. Elsewhere: a normal copy, in pieces."""
    if platform.system() == "Darwin":
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.clonefile(os.fsencode(source), os.fsencode(target), 0) == 0:
            return "instant copy"
    if shutil.disk_usage(target.parent).free - source.stat().st_size < FREE_SPACE:
        raise NotStored("not enough free disk space to keep a copy of this file")
    with open(source, "rb") as src, open(target, "xb") as dst:
        shutil.copyfileobj(src, dst, HASH_PIECE)
    return "full copy"


def keep_original(store: CaseStore, f) -> Optional[Path]:
    """Hash, look for the same bytes in this case, copy, check the copy, make it read-only. None for a duplicate."""
    if f["stored"]:
        return Path(f["stored"])
    source = Path(f["path"])
    store.set_file(f["file_id"], stage="checking")
    sha = compute_sha256(source, HASH_PIECE)
    first = store.db.execute("SELECT evidence_id, name FROM files WHERE sha256=? AND stored IS NOT NULL AND file_id<>? ORDER BY file_id LIMIT 1",
                             (sha, f["file_id"])).fetchone()
    if first:
        store.set_file(f["file_id"], sha256=sha, state="duplicate", stage="", duplicate_of=first["evidence_id"],
                       error=f"the same bytes as {first['name']} ({first['evidence_id']}); recorded, not processed again")
        return None
    target = store.dir / "originals" / f"{f['evidence_id']}{source.suffix.lower()}"
    if target.exists():  # left by a run that was killed between copying and noting it
        os.chmod(target, 0o600)
        target.unlink()
    how = instant_copy(source, target)
    if compute_sha256(target, HASH_PIECE) != sha:
        target.unlink()
        raise NotStored("the file changed while it was being read; it is taken in again when it is complete")
    os.chmod(target, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    if REPO_ROOT.resolve() in target.resolve().parents:  # the team's provenance record, for modules that load it by ID
        out = metadata_path_for_id(f["evidence_id"], metadata_dir=_made(store.dir / "metadata"))
        if not out.exists():
            write_metadata_json(build_evidence_metadata(original_filename=source.name, storage_path=target, file_size_bytes=target.stat().st_size,
                                                        sha256=sha, evidence_id=f["evidence_id"]), out)
    store.set_file(f["file_id"], sha256=sha, stored=str(target))
    store.note(f["file_id"], f"original kept read-only ({how})")
    return target


def _made(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    return folder


# ---- events ----------------------------------------------------------------------------------------------------------

class Worker:
    def __init__(self, store: CaseStore, transcriber=None, say: Callable[[str], None] = print) -> None:
        self.store, self.cache, self.say = store, Cache(), say
        self.notes: dict = store.get("notes") or {}
        self.settings: CaseSettings = settings_from(self.notes)
        self._transcriber = transcriber
        self.last_beat, self.tried_pictures = 0.0, False
        self.worked, self.began = 0.0, time.time()

    @property
    def transcriber(self):
        if self._transcriber is None:
            from modules.transcription.long_audio import Transcriber
            self._transcriber = Transcriber(self.store.get("asr_model"))
        return self._transcriber

    # -- signals
    def beat(self, force: bool = False) -> None:
        """Between parts: say that we are alive, and stop here if someone asked for a pause."""
        now = time.time()
        if force or now - self.last_beat > 1:
            self.last_beat = now
            used = memory()
            self.store.put(heartbeat=now, work_s=round(self.worked + now - self.began, 1), memory=used, peak=max(self.store.get("peak", 0), used["peak"]))  # kept if we are killed
        if self.store.get("ask") == "pause":
            raise Paused

    def for_rules(self, e: Event) -> bool:
        """The records a rule can use. The rest are on the timeline but need not be in memory when rules run."""
        if e.source_kind in ("sms", "call_log", "file_meta"):
            return True
        if e.time_utc is None:
            return needs_a_time(e)
        if e.claims:
            return True
        return bool(e.source_kind == "chat" and self.settings.home_city and e.sender == self.settings.account_holder and HOME.search(e.text))

    def ready(self, e: Event) -> tuple[Event, bool]:
        if (e.source_kind == "chat" and e.type == "message") or is_speech(e):
            e.claims = regex_claims(e)
        return e, self.for_rules(e)

    # -- one file
    def do(self, f) -> None:
        fid, began = f["file_id"], time.time()
        self.store.set_file(fid, state="working")
        try:
            path = keep_original(self.store, f)
            if path is None:
                return
            given = dict((self.notes.get("sources") or {}).get(Path(f["name"]).name) or {})
            ctx = ParseContext(self.store.case_id, f["evidence_id"], f["name"], path, meta_from(given, f["kind"], self.notes), self.settings)
            f = self.store.file(fid)
            {"email": self.email, "pdf": self.pdf, "image": self.image, "audio": self.audio, "video": self.video}.get(
                f["kind"], self.structured if f["kind"] in STRUCTURED else self.text
            )(f, ctx)
            self.store.note(fid, *ctx.log)
            made = self.store.file(fid)["events"]
            self.store.set_file(fid, state="done", stage="", **({} if made else {"error": "no records recognised"}))
        except Paused:
            raise
        except NotStored as err:
            self.store.set_file(fid, state="failed", stage="", error=str(err))
        except Exception as err:  # one bad file must not stop the case; what was read from it is kept
            self.store.set_file(fid, state="failed", stage="", error=f"{err.__class__.__name__}: {err}")
            with open(self.store.dir / "worker.log", "a", encoding="utf-8") as log:
                log.write(f"{f['evidence_id']} {f['name']}\n{traceback.format_exc()}\n")
        finally:
            self.store.db.execute("UPDATE files SET seconds=seconds+? WHERE file_id=?", (time.time() - began, fid))

    def text(self, f, ctx: ParseContext) -> None:
        """Read from the top each time; parts that were already saved are passed over, so nothing is counted twice."""
        events: Iterator[Event] = TEXT[ctx.meta.kind](ctx)
        self.store.set_file(f["file_id"], stage="reading", total=f["size"])
        n = 0
        while batch := list(islice(events, BATCH)):
            if not self.store.part_done(f["file_id"], "text", n):
                self.store.add_part(f["file_id"], "text", n, [self.ready(e) for e in batch], done=ctx.stream.buffer.tell() if not ctx.stream.closed else f["size"])
            n += 1
            self.beat()
        self.store.set_file(f["file_id"], done=f["size"])

    def email(self, f, ctx: ParseContext) -> None:
        if f["size"] > BIG_EMAIL:
            raise ValueError(f"an e-mail of {f['size'] / 1e6:.0f} MB; only those up to {BIG_EMAIL / 1e6:.0f} MB are read")
        self.store.add_part(f["file_id"], "email", 0, [self.ready(e) for e in parse_email(ctx)], done=1, total=1)

    def structured(self, f, ctx: ParseContext) -> None:
        self.store.set_file(f["file_id"], stage="reading", total=1)
        events = STRUCTURED[ctx.meta.kind](ctx)
        self.store.add_part(f["file_id"], ctx.meta.kind, 0, [self.ready(e) for e in events], done=1, total=1)

    def pdf(self, f, ctx: ParseContext) -> None:
        pages = pdf_file.page_count(ctx.path)
        self.store.set_file(f["file_id"], stage="reading pages", total=pages)
        for n in range(-(-pages // pdf_file.PAGES)):
            if not self.store.part_done(f["file_id"], "pdf", n):
                found = self.once(lambda: pdf_file.look(ctx.path, n), f["sha256"], pdf_file.VERSION, n)
                self.store.add_part(f["file_id"], "pdf", n, [self.ready(e) for e in pdf_file.to_events(ctx, found)],
                                    done=min(pages, (n + 1) * pdf_file.PAGES))
            self.beat()

    def image(self, f, ctx: ParseContext) -> None:
        try:
            found = self.once(lambda: image_file.look(ctx.path), f["sha256"], image_file.VERSION, found_ok=lambda v: v["read"])
        except ocr.Down:  # the camera's own date needs no text recognition: show the photo now, add its text when the file is tried again
            found = image_file.look(ctx.path, read_text=False)
            self.store.add_part(f["file_id"], "image without text", 0, [self.ready(image_file.to_event(ctx, found))])
            raise
        self.store.add_part(f["file_id"], "image", 0, [self.ready(image_file.to_event(ctx, found))], instead_of="image without text", done=1, total=1)

    def once(self, work: Callable[[], dict], *key, found_ok: Callable[[dict], bool] = lambda v: True) -> dict:
        value = self.cache.get(*key)
        if value is None:
            value = work()
            if found_ok(value):
                self.cache.put(value, *key)
        return value

    # -- recordings
    def started(self, ctx: ParseContext, info: media.MediaInfo):
        """When the recording began: the case notes, or else the file's own creation time, which is only "assumed"."""
        t = parse_local(ctx.meta.recording_start or "", TABLE_FORMATS, ctx.meta.timezone, ctx.meta.timezone_confirmed)
        if t.dt_utc is not None:
            return t, "recording start in the case notes"
        if info.created:
            t = from_aware(_aware(info.created), info.created, zone_confirmed=False)
            return t, "creation time stored in the file (some devices write the end of the recording)"
        ctx.log.append("no recording start time, so its events have no clock time")
        return from_aware(None, ""), ""

    def audio(self, f, ctx: ParseContext) -> None:
        info = media.media_info(ctx.path)
        if not info.has_audio:
            raise ValueError("there is no sound in this file")
        self.store.set_file(f["file_id"], media_s=info.seconds, total=info.seconds)
        self.sound(f, ctx, info, base=0.0)

    def video(self, f, ctx: ParseContext) -> None:
        info = media.media_info(ctx.path)
        self.store.set_file(f["file_id"], media_s=info.seconds, total=info.seconds * (info.has_audio + info.has_video))
        if info.has_audio:
            self.sound(f, ctx, info, base=0.0)
        else:
            ctx.log.append("the video has no sound")
        if info.has_video:
            self.scenes(f, ctx, info, base=info.seconds if info.has_audio else 0.0)

    def sound(self, f, ctx: ParseContext, info: media.MediaInfo, base: float) -> None:
        """Transcribe piece by piece. A piece that is in the cache is not decoded or transcribed again."""
        began, clock = self.started(ctx, info)
        tr = self.transcriber
        self.store.set_file(f["file_id"], stage="listening")
        n, at, spoken, segments, language = 0, 0, 0, [], None
        pieces: Optional[Iterator[media.Piece]] = None
        bad: list = []
        while True:
            key = (f["sha256"], media.VERSION, tr.settings, n)
            found = self.cache.get(*key)
            if found is None or found["start"] != at:
                pieces = pieces or media.audio_pieces(ctx.path, at, bad)
                piece = next(pieces)
                keep, left_out = media.speech(piece.audio)
                heard = tr.transcribe(piece.audio, keep)
                key = (f["sha256"], media.VERSION, tr.settings, n)  # again: the settings change if the GPU was refused
                found = {"start": piece.start, "end": piece.end, "last": piece.last, "language": heard["language"], "segments": heard["segments"],
                         "speech_s": round(sum(e - s for s, e in keep) / media.RATE, 1),
                         "left_out": [[s / media.RATE, e / media.RATE, why, db] for s, e, why, db in left_out]
                         + [[s / media.RATE, e / media.RATE, UNHEARD, media.level_db(piece.audio[s:e])] for s, e in heard.get("unheard", [])]}
                self.cache.put(found, *key)
            else:
                pieces = None  # a later piece may be missing; decoding then starts at that place
            shift = found["start"] / media.RATE
            rows = [{**s, "start": round(s["start"] + shift, 2), "end": round(s["end"] + shift, 2)} for s in found["segments"]]
            language = language or found["language"]
            self.store.add_part(
                f["file_id"], "sound", n, [self.ready(self.spoken(ctx, began, clock, tr, len(segments) + i, s)) for i, s in enumerate(rows, start=1)],
                skipped=[(round(s + shift, 2), round(e + shift, 2), why, db) for s, e, why, db in found["left_out"]],
                done=base + found["end"] / media.RATE)
            segments += rows
            spoken += found["speech_s"]
            at, n = found["end"], n + 1
            self.beat()
            if found["last"]:
                break
        if bad:
            ctx.log.append(f"{len(bad)} damaged part(s) of the sound could not be decoded; the first is near {bad[0]} s")
        if tr.fell_back:
            ctx.log.append(tr.fell_back)
        ctx.log.append(f"{spoken / 60:.1f} of {at / media.RATE / 60:.1f} min transcribed with {tr.model_name} on {tr.device}; the rest is listed as skipped")
        from modules.transcription.long_audio import as_reviewable
        out = _made(self.store.dir / "transcripts") / f"{f['evidence_id']}.json"
        out.write_text(json.dumps(as_reviewable(f["evidence_id"], f["name"], f["sha256"], at / media.RATE, tr.model_name, tr.device, tr.compute, language, segments),
                                  ensure_ascii=False, indent=1), encoding="utf-8")

    def spoken(self, ctx: ParseContext, began, clock: str, tr, n: int, s: dict) -> Event:
        from datetime import timedelta
        from modules.transcription.long_audio import certainty

        t = from_aware(None, "")
        if began.dt_utc is not None:
            t = from_aware(began.dt_utc + timedelta(seconds=s["start"]), began.raw, zone_confirmed=began.status == "exact")
        unsure, why = uncertainty(s["avg_logprob"], s["no_speech_prob"], s["compression_ratio"])
        meta = {"segment": n, "transcript": "asr", "extraction_confidence": certainty(s["avg_logprob"])}
        if t.utc:
            meta |= {"time_kind": "recorded", "time_from": clock}
        return Event(
            event_id=ctx.event_id(f"S{n}"), case_id=ctx.case_id, time_utc=t.utc, time_ist=t.ist, time_status=t.status,
            raw_time=f"{began.raw or '?'} + {s['start']:.1f}s",
            source=SourceRef(evidence_id=ctx.evidence_id, file=ctx.display_name, audio_start=s["start"], audio_end=s["end"]),
            source_kind=ctx.meta.kind, type="call_segment", sender="speaker ?", text=s["text"], language=detect_language(s["text"]), meta=meta,
            asr=AsrSignals(engine="faster-whisper", model=tr.model_name, transcript_kind="asr", avg_logprob=s["avg_logprob"],
                           no_speech_prob=s["no_speech_prob"], compression_ratio=s["compression_ratio"], uncertain=unsure, uncertain_reason=why),
            confidence="low" if unsure else None, needs_review=unsure or t.status != "exact")

    def scenes(self, f, ctx: ParseContext, info: media.MediaInfo, base: float) -> None:
        """Read the text on screen where the picture changes. Only lines that were not on screen just before are kept."""
        if not ocr.available():
            ctx.log.append("text on screen not read: no text recognition on this computer")
            return
        began, clock = self.started(ctx, info)
        self.store.set_file(f["file_id"], stage="looking at scenes")
        plan = None
        before: list[str] = []
        looked = changed = 0
        for n in range(max(1, int(-(-info.seconds // media.PIECE_S)))):
            start, end = n * media.PIECE_S, (n + 1) * media.PIECE_S
            key = (f["sha256"], media.SCENE_VERSION, ocr.VERSION, n)
            found = self.cache.get(*key)
            if found is None:
                plan = plan or media.video_plan(ctx.path)
                found = self.look_at(ctx.path, plan, start, min(end, info.seconds), before)
                self.cache.put(found, *key)
            before = found["on_screen"]
            looked, changed = looked + found["frames"], changed + found["read"]
            self.store.add_part(f["file_id"], "scenes", n, [self.ready(self.shown(ctx, began, clock, n, i, s)) for i, s in enumerate(found["items"], start=1)],
                                done=base + min(end, info.seconds))
            self.beat()
        ctx.log.append(f"{looked} frames looked at, {changed} read because the picture had changed")

    def look_at(self, path: Path, plan: media.VideoPlan, start: float, end: float, before: list[str]) -> dict:
        items, thumb, frames, read, blank, last_read = [], None, 0, 0, 0, -1e9
        for t, frame in media.frames(path, plan, start):
            if t >= end:
                break
            frames += 1
            now = media.small(frame)
            if not media.scene_changed(thumb, now):
                continue
            if blank >= 5 and t - last_read < 5:  # moving pictures with no text in them: look every 5 s until there is some
                continue
            thumb, last_read, read = now, t, read + 1
            if items and items[-1]["end"] is None:
                items[-1]["end"] = round(t, 2)
            image = media.picture(frame)
            lines = ocr.read(image, *image.size)
            blank = 0 if lines else blank + 1
            new = [r for r in lines if not _seen(r["text"], before)]
            before = [r["text"] for r in lines]
            if sum(c.isalnum() for r in new for c in r["text"]) >= 6:  # not the phone's own clock
                items.append({"start": round(t, 2), "end": None, "lines": new})
        if items and items[-1]["end"] is None:
            items[-1]["end"] = round(end, 2)
        return {"items": items, "on_screen": before, "frames": frames, "read": read}

    def shown(self, ctx: ParseContext, began, clock: str, part: int, i: int, s: dict) -> Event:
        from datetime import timedelta
        t = from_aware(None, "")
        if began.dt_utc is not None:
            t = from_aware(began.dt_utc + timedelta(seconds=s["start"]), began.raw, zone_confirmed=began.status == "exact")
        text = "\n".join(r["text"] for r in s["lines"])
        meta = {"extraction_confidence": round(sum(r["confidence"] for r in s["lines"]) / len(s["lines"]), 2), "lines": s["lines"],
                "note": "the time is when it was on screen, not when it was written"}
        if t.utc:
            meta |= {"time_kind": "recorded", "time_from": clock}
        return Event(
            event_id=ctx.event_id(f"V{part + 1}.{i}"), case_id=ctx.case_id, time_utc=t.utc, time_ist=t.ist, time_status=t.status,
            raw_time=f"{began.raw or '?'} + {s['start']:.1f}s",
            source=SourceRef(evidence_id=ctx.evidence_id, file=ctx.display_name, audio_start=s["start"], audio_end=max(s["end"], s["start"]),
                             segment=f"on screen, text at {ocr.area(s['lines'])}"),
            source_kind="video", type="screen_text", text=text, language=detect_language(text), meta=meta, needs_review=t.status != "exact")

    # -- the whole case
    def read_pictures_again(self) -> bool:
        """Once, after everything else: files that failed only because macOS had stopped reading pictures."""
        if self.tried_pictures:
            return False
        self.tried_pictures = True
        ocr.try_again()
        return self.store.db.execute("UPDATE files SET state='waiting', error=NULL WHERE state='failed' AND error=?", (f"Down: {ocr.DOWN}",)).rowcount > 0

    def run(self) -> str:
        store = self.store
        store.put(state="working", pid=os.getpid(), ask=None, error=None, **({} if store.get("first_start") else {"first_start": time.time()}))
        self.worked, self.began, phase = store.get("work_s", 0), time.time(), 0
        dirty = store.get("flags_stale", False)
        try:
            self.beat(force=True)
            scan(store)
            while True:
                f = store.next_file()
                if (f is None or f["priority"] > max(phase, 2)) and dirty:  # each group of files, and each recording, ends with fresh flags
                    self.check_rules()
                    dirty = False
                    if not store.get("first_flags"):
                        store.put(first_flags=time.time())
                if f is None:
                    if scan(store) or self.read_pictures_again():
                        continue
                    break
                if shutil.disk_usage(store.dir).free < FREE_SPACE:
                    raise OSError(f"less than {FREE_SPACE >> 30} GB of disk space is free; make room and resume")
                self.beat(force=True)
                phase = f["priority"] - (f["priority"] >= PRIORITY["audio"])
                self.do(f)
                store.put(flags_stale=True)
                dirty = True
                self.say(f"{f['evidence_id']} {f['name']}: {store.file(f['file_id'])['state']}")
            self.export()
            store.put(state="finished", finished=time.time())
        except Paused:
            store.put(state="paused", ask=None)
        except Exception as err:
            store.put(state="stopped", error=str(err))
            with open(store.dir / "worker.log", "a", encoding="utf-8") as log:
                log.write(traceback.format_exc())
        finally:
            store.put(work_s=round(self.worked + time.time() - self.began, 1), memory=memory(), heartbeat=time.time(),
                      peak=max(store.get("peak", 0), memory()["peak"]))
        return store.get("state")

    def check_dates(self) -> None:
        """timeline.date_sanity, asked of the database: which files centre on a date far from all the others?"""
        from datetime import datetime, timezone

        mids = {}
        for f in self.store.files(f"kind IN ({','.join('?' * len(DATED_BY_EXPORT))})", DATED_BY_EXPORT):
            n = self.store.count("file_id=? AND ts IS NOT NULL", (f["file_id"],))
            if n:
                row = self.store.db.execute("SELECT ts FROM events WHERE file_id=? AND ts IS NOT NULL ORDER BY ts LIMIT 1 OFFSET ?", (f["file_id"], n // 2)).fetchone()
                mids[f["evidence_id"]] = (f["name"], datetime.fromtimestamp(row[0], timezone.utc))
        out = {}
        if len(mids) >= 3:
            ordered = sorted(m for _, m in mids.values())
            middle = ordered[(len(ordered) - 1) // 2]
            for evidence_id, (name, mid) in mids.items():
                gap = abs((mid - middle).days)
                if gap > SANITY_DAYS:
                    out[evidence_id] = (f"{name}: dates centre on {mid:%d %b %Y}, {gap} days from the other sources. "
                                        f"Check the day/month order for this source.")
        self.store.put(doubtful=out)

    def check_rules(self) -> None:
        """The same rules as everywhere else, over the records they can use, in the same order as the full timeline."""
        self.check_dates()
        chosen = {e.event_id: e for e in self.store.events("for_rules=1")}
        for e in [e for e in chosen.values() if e.time_utc and any(c.kind == "asleep_or_away" for c in e.claims)]:
            ts = self.store.db.execute("SELECT ts FROM events WHERE event_id=?", (e.event_id,)).fetchone()[0]
            for other in self.store.events("sender=? AND ts>=? AND ts<?", (e.sender.strip(), ts - 12 * 3600 - 1, ts)):
                chosen.setdefault(other.event_id, other)  # R8 asks what the same person did in the 12 hours before
        timed = sorted((e for e in chosen.values() if e.time_utc), key=lambda e: (e.time_utc, e.event_id))
        undated = sorted((e for e in chosen.values() if not e.time_utc), key=lambda e: e.event_id)
        flags, problems = detect(self.store.case_id, timed + undated, self.settings)
        self.store.replace_flags(flags, problems)
        self.store.put(flags_stale=False)

    def shared_messages(self) -> list[str]:
        """timeline.overlapping_exports, asked of the database."""
        rows = self.store.db.execute("""
            WITH twice AS (SELECT same FROM events WHERE same IS NOT NULL GROUP BY same HAVING COUNT(DISTINCT file_id) > 1),
                 copies AS (SELECT DISTINCT e.same, e.file_id FROM events e JOIN twice USING(same))
            SELECT a.file_id, b.file_id, COUNT(*) FROM copies a JOIN copies b ON a.same=b.same AND a.file_id<b.file_id GROUP BY 1, 2""").fetchall()
        name = {f["file_id"]: f["name"] for f in self.store.files()}
        return [f"{name[a]} and {name[b]}: {n} identical record(s) (same sender, time and text). All are kept; "
                f"a finding may appear once per copy." for a, b, n in rows]

    def export(self) -> None:
        """timeline.json and flags.json, in the shape modules/flags writes, one event at a time."""
        store, out = self.store, self.store.dir
        store.put(shared=self.shared_messages())
        dump = lambda v: json.dumps(v, ensure_ascii=False)
        with open(out / "timeline.json.part", "w", encoding="utf-8") as f:
            f.write(f'{{"case_id": {dump(store.case_id)}, "stored_in": "UTC", "display_time_zone": "Asia/Kolkata",\n')
            for key, where in (("events", "ts IS NOT NULL"), ("undated", "ts IS NULL")):
                f.write(f'"{key}": [')
                for i, e in enumerate(store.events(where, order="ts, event_id" if key == "events" else "event_id")):
                    f.write((",\n" if i else "\n") + dump(with_facts(e).model_dump(mode="json")))
                f.write("\n],\n")
            f.write(f'"warnings": {dump(list(store.get("doubtful", {}).values()))},\n"notes": {dump(case_notes_shown(store))},\n"problems": {dump(problems(store))}}}\n')
        os.replace(out / "timeline.json.part", out / "timeline.json")
        flags = [json.loads(r[0]) for r in store.db.execute("SELECT payload FROM flags ORDER BY n")]
        (out / "flags.json").write_text(json.dumps({"case_id": store.case_id, "flags": flags}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _aware(raw: str):
    from datetime import datetime, timezone
    t = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _seen(text: str, before: list[str]) -> bool:
    from rapidfuzz import fuzz
    digits = "".join(c for c in text if c.isdigit())
    return any(text == b or (digits == "".join(c for c in b if c.isdigit()) and fuzz.ratio(text, b) >= 85) for b in before)


TIME_KIND = {"file_meta": "file_created"}


def with_facts(e: Event) -> Event:
    """What kind of time this is and how sure the reading is, stated on every event."""
    meta = {"time_kind": TIME_KIND.get(e.source_kind, "recorded") if e.time_utc else None, "extraction_confidence": 1.0, **e.meta}
    return e.model_copy(update={"meta": meta})


def problems(store: CaseStore) -> list[dict]:
    """Every file or check that gave less than it should, duplicates included. Nothing is left out silently."""
    out = [{"file": f["name"], "error": f["error"]} for f in store.files("error IS NOT NULL")]
    return out + (store.get("rule_problems") or [])


def case_notes_shown(store: CaseStore) -> list[str]:
    out = [f"{f['name']}: {n}" for f in store.files("notes<>'[]'") for n in json.loads(f["notes"]) if not n.startswith("original kept")]
    if store.get("notes_missing"):
        out.insert(0, "No case_notes.json: every time zone is assumed, and rules that need the account holder, the contacts or the bank's "
                      "sender IDs cannot raise a flag.")
    return out + (store.get("shared") or [])


def memory() -> dict:
    """Bytes in use now and at the highest point. On a Mac this includes what the GPU holds, which RSS does not show."""
    if platform.system() == "Darwin":
        buf = (ctypes.c_uint64 * 64)()
        if ctypes.CDLL(None).proc_pid_rusage(os.getpid(), 4, ctypes.byref(buf)) == 0:
            return {"now": buf[2 + 7], "peak": buf[2 + 28]}  # ri_phys_footprint, ri_lifetime_max_phys_footprint
    if resource is None:
        return {"now": 0, "peak": 0}  # not measured on Windows
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if platform.system() == "Darwin" else 1024)
    return {"now": peak, "peak": peak}


# ---- starting, stopping, asking ---------------------------------------------------------------------------------------

class Busy(RuntimeError):
    pass


class Lock:
    """Held by the running worker. The system lets go of it when the process ends, however it ends."""

    def __init__(self, path: Path) -> None:
        self.file = open(path, "a+")

    def take(self, wait: bool = False) -> bool:
        if fcntl is None:
            while True:
                try:
                    self.file.seek(0)
                    msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
                    return True
                except OSError:
                    if not wait:
                        return False
                    time.sleep(1)
        try:
            fcntl.flock(self.file, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
            return True
        except BlockingIOError:
            return False

    def free(self) -> None:
        self.file.close()


def is_running(case_id: str) -> bool:
    lock = Lock(case_dir(case_id) / "worker.lock")
    try:
        return not lock.take()
    finally:
        lock.free()


def work(case_id: str, say: Callable[[str], None] = print) -> str:
    """Run the worker in this process until the case is finished or paused."""
    store = CaseStore(case_id)
    mine, turn = Lock(store.dir / "worker.lock"), Lock(home() / "heavy.lock")
    if not mine.take():
        raise Busy(f"{case_id} is already being processed")
    try:
        if not turn.take():
            store.put(state="waiting for another case", ask=None, pid=os.getpid())
            turn.take(wait=True)
        return Worker(store, say=say).run()
    finally:
        turn.free()
        mine.free()
        store.close()


def retry_failed(store: CaseStore) -> int:
    """Files that failed are tried again; what was already read from them is kept and not counted twice."""
    return store.db.execute("UPDATE files SET state='waiting', error=NULL WHERE state='failed'").rowcount


def start_in_background(case_id: str, retry: bool = False) -> int:
    """A separate process, so closing the browser or the app does not stop it. It keeps the Mac awake while it works."""
    if is_running(case_id):
        return CaseStore(case_id).get("pid") or 0
    store = CaseStore(case_id)
    if retry:
        retry_failed(store)
    store.put(state="starting", ask=None, error=None)
    store.close()
    log = open(case_dir(case_id) / "worker.log", "a")
    command = [sys.executable, "-m", "modules.ingestion.large_case", "work", case_id]
    if shutil.which("caffeinate"):
        command = ["caffeinate", "-i", *command]
    return subprocess.Popen(command, cwd=REPO_ROOT, stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True).pid


def pause(case_id: str) -> None:
    CaseStore(case_id).put(ask="pause")


def status(case_id: str) -> dict:
    store = CaseStore(case_id)
    state = store.get("state")
    running = is_running(case_id)
    if state in ("working", "waiting for another case") and not running:
        state = "interrupted"
    files = store.files()
    weight = lambda f: f["size"] or 1
    part = lambda f: 1.0 if f["state"] in FINISHED else min(1.0, f["done"] / f["total"]) if f["total"] else 0.0
    counts: dict = {}
    for f in files:
        counts[f["state"]] = counts.get(f["state"], 0) + 1
    out = {"case_id": case_id, "state": state, "running": running, "asked": store.get("ask"), "folder": store.get("folder"), "files": counts,
           "bytes": sum(f["size"] for f in files), "progress": sum(weight(f) * part(f) for f in files) / max(1, sum(map(weight, files))),
           "events": store.count("ts IS NOT NULL"), "undated": store.count("ts IS NULL"),
           "flags": store.db.execute("SELECT COUNT(*) FROM flags").fetchone()[0], "work_s": store.get("work_s", 0),
           "memory": store.get("memory"), "peak": max(store.get("peak", 0), (store.get("memory") or {}).get("peak", 0)), "error": store.get("error"),
           "now": next((f"{f['name']} ({f['stage']})" for f in files if f["state"] == "working"), "")}
    store.close()
    return out


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Process a large folder of SYNTHETIC evidence in the background.")
    sub = ap.add_subparsers(dest="do", required=True)
    for name in ("start", "work", "status", "pause", "resume"):
        p = sub.add_parser(name)
        p.add_argument("case_id")
        if name == "start":
            p.add_argument("folder", type=Path)
            p.add_argument("--model", help="speech model: large-v3-turbo (default) or small")
    a = ap.parse_args(argv)
    try:
        if a.do == "start":
            store = create(a.case_id, a.folder)
            if a.model:
                store.put(asr_model=a.model)
            store.close()
        if a.do in ("start", "resume"):
            start_in_background(a.case_id, retry=a.do == "resume")
            print(f"{a.case_id}: working in the background")
        elif a.do == "work":
            print(work(a.case_id))
        elif a.do == "pause":
            pause(a.case_id)
            print(f"{a.case_id}: will stop after the current part")
        else:
            print(json.dumps(status(a.case_id), indent=2, ensure_ascii=False))
    except (ValueError, LookupError, OSError, Busy) as err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
