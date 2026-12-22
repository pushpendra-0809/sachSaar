"""One large case on disk: its files, how far each has come, its events and its flags. SQLite, one file per case.

Nothing here holds a whole case in memory. Events are written in batches in the same transaction as the note that
their part of the file is done, so a crash can never leave half a part, or count a part twice.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import zlib
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional

from modules.ingestion.metadata import REPO_ROOT, validate_evidence_id
from modules.timeline.models import Event
from modules.timeline.time_normalizer import instant

SCHEMA = """
CREATE TABLE IF NOT EXISTS info(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS files(
  file_id INTEGER PRIMARY KEY, evidence_id TEXT UNIQUE NOT NULL, path TEXT NOT NULL, name TEXT NOT NULL,
  size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL, kind TEXT, priority INTEGER NOT NULL, state TEXT NOT NULL,
  stage TEXT DEFAULT '', done REAL DEFAULT 0, total REAL DEFAULT 0, sha256 TEXT, stored TEXT, duplicate_of TEXT,
  error TEXT, notes TEXT DEFAULT '[]', seconds REAL DEFAULT 0, events INTEGER DEFAULT 0, media_s REAL);
CREATE INDEX IF NOT EXISTS files_sha ON files(sha256);
CREATE TABLE IF NOT EXISTS parts(file_id INTEGER, stage TEXT, n INTEGER, PRIMARY KEY(file_id, stage, n));
CREATE TABLE IF NOT EXISTS skipped(file_id INTEGER, start REAL, "end" REAL, reason TEXT, level_db REAL);
CREATE TABLE IF NOT EXISTS events(
  seq INTEGER PRIMARY KEY, event_id TEXT UNIQUE NOT NULL, file_id INTEGER NOT NULL, kind TEXT NOT NULL,
  sender TEXT, ts REAL, for_rules INTEGER NOT NULL, same INTEGER, payload BLOB NOT NULL);
CREATE INDEX IF NOT EXISTS events_ts ON events(ts, event_id);
CREATE INDEX IF NOT EXISTS events_file ON events(file_id, ts);
CREATE INDEX IF NOT EXISTS events_rules ON events(for_rules) WHERE for_rules = 1;
CREATE INDEX IF NOT EXISTS events_sender ON events(sender, ts);
CREATE TABLE IF NOT EXISTS flags(n INTEGER PRIMARY KEY, subtype TEXT, confidence REAL, payload TEXT NOT NULL);
"""
FINISHED = ("done", "failed", "duplicate", "unsupported")


def home() -> Path:
    return Path(os.getenv("SACHSAAR_LARGE_HOME") or REPO_ROOT / "data" / "processed" / "large_cases").resolve()


def case_dir(case_id: str) -> Path:
    return home() / validate_evidence_id(case_id)


def list_cases() -> list[str]:
    root = home()
    return sorted(p.parent.name for p in root.glob("*/case.db")) if root.is_dir() else []


def connect(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path, timeout=60, isolation_level=None, check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=NORMAL")
    db.execute("PRAGMA temp_store=FILE")
    return db


class CaseStore:
    def __init__(self, case_id: str, create: bool = False) -> None:
        self.case_id, self.dir = case_id, case_dir(case_id)
        if not create and not (self.dir / "case.db").exists():
            raise LookupError(f"there is no large case called {case_id}")
        (self.dir / "originals").mkdir(parents=True, exist_ok=True)
        self.db = connect(self.dir / "case.db")
        self.db.executescript(SCHEMA)
        self._names: dict[int, tuple[str, str]] = {}

    def close(self) -> None:
        self.db.close()

    @contextmanager
    def change(self) -> Iterator[sqlite3.Connection]:
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield self.db
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    # ---- small facts about the case
    def get(self, key: str, default: Any = None) -> Any:
        row = self.db.execute("SELECT value FROM info WHERE key=?", (key,)).fetchone()
        return default if row is None else json.loads(row[0])

    def put(self, **facts: Any) -> None:
        self.db.executemany("INSERT INTO info VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                            [(k, json.dumps(v, ensure_ascii=False)) for k, v in facts.items()])

    # ---- files
    def files(self, where: str = "1", args: tuple = ()) -> list[sqlite3.Row]:
        return self.db.execute(f"SELECT * FROM files WHERE {where} ORDER BY file_id", args).fetchall()

    def file(self, file_id: int) -> sqlite3.Row:
        return self.db.execute("SELECT * FROM files WHERE file_id=?", (file_id,)).fetchone()

    def set_file(self, file_id: int, **cols: Any) -> None:
        self.db.execute(f"UPDATE files SET {', '.join(f'{c}=?' for c in cols)} WHERE file_id=?", (*cols.values(), file_id))

    def note(self, file_id: int, *lines: str) -> None:
        old = json.loads(self.file(file_id)["notes"])
        new = [line for line in dict.fromkeys(lines) if line not in old]
        if new:
            self.set_file(file_id, notes=json.dumps((old + new)[:200], ensure_ascii=False))

    def next_file(self) -> Optional[sqlite3.Row]:
        return self.db.execute("SELECT * FROM files WHERE state IN ('waiting','working') ORDER BY priority, file_id LIMIT 1").fetchone()

    def part_done(self, file_id: int, stage: str, n: int) -> bool:
        return self.db.execute("SELECT 1 FROM parts WHERE file_id=? AND stage=? AND n=?", (file_id, stage, n)).fetchone() is not None

    # ---- events
    def add_part(self, file_id: int, stage: str, n: int, rows: Iterable[tuple[Event, bool]],
                 skipped: Iterable[tuple[float, float, str, float]] = (), instead_of: str = "", **progress: Any) -> int:
        """Events, skipped ranges and the "done" mark for one part of one file: all of it, or none of it.

        instead_of names an earlier, incomplete stage of the same file whose events these ones replace.
        """
        packed = [self._pack(file_id, e, for_rules) for e, for_rules in rows]
        with self.change() as db:
            if db.execute("INSERT OR IGNORE INTO parts VALUES(?,?,?)", (file_id, stage, n)).rowcount == 0:
                return 0
            if instead_of and db.execute("DELETE FROM parts WHERE file_id=? AND stage=?", (file_id, instead_of)).rowcount:
                db.execute("DELETE FROM events WHERE file_id=?", (file_id,))
                db.execute("UPDATE files SET events=0 WHERE file_id=?", (file_id,))
            db.executemany("INSERT INTO events(event_id,file_id,kind,sender,ts,for_rules,same,payload) VALUES(?,?,?,?,?,?,?,?)", packed)
            db.executemany("INSERT INTO skipped VALUES(?,?,?,?,?)", [(file_id, *s) for s in skipped])
            db.execute("UPDATE files SET events=events+? WHERE file_id=?", (len(packed), file_id))
            if progress:
                db.execute(f"UPDATE files SET {', '.join(f'{c}=?' for c in progress)} WHERE file_id=?", (*progress.values(), file_id))
        return len(packed)

    def _pack(self, file_id: int, e: Event, for_rules: bool) -> tuple:
        ts = instant(e.time_utc).timestamp() if e.time_utc else None
        same = None
        if ts is not None and e.text.strip():  # a fingerprint, to find messages that two exports share
            same = zlib.crc32(f"{e.source_kind}|{e.sender}|{ts}|".encode()) << 31 | zlib.crc32(e.text.encode("utf-8", "replace")) >> 1
        body = e.model_dump(mode="json", exclude_defaults=True, exclude={"event_id", "case_id", "source_kind"})
        for known in ("evidence_id", "file"):
            body["source"].pop(known, None)
        return (e.event_id, file_id, e.source_kind, e.sender, ts, int(for_rules), same,
                json.dumps(body, ensure_ascii=False, separators=(",", ":")))

    def unpack(self, row: sqlite3.Row, doubtful: frozenset[str] = frozenset()) -> Event:
        if row["file_id"] not in self._names:
            f = self.file(row["file_id"])
            self._names[row["file_id"]] = (f["evidence_id"], f["name"])
        evidence_id, name = self._names[row["file_id"]]
        body = json.loads(row["payload"])
        body["source"] |= {"evidence_id": evidence_id, "file": name}
        if evidence_id in doubtful and row["ts"] is not None:
            body |= {"time_status": "ambiguous", "needs_review": True}
        return Event(event_id=row["event_id"], case_id=self.case_id, source_kind=row["kind"], **body)

    def doubtful(self) -> frozenset[str]:
        """Files whose dates look misread, from the last date check."""
        return frozenset(self.get("doubtful", {}))

    def events(self, where: str, args: tuple = (), order: str = "ts, event_id", limit: int = -1, offset: int = 0) -> Iterator[Event]:
        doubtful = self.doubtful()
        for row in self.db.execute(f"SELECT * FROM events WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?", (*args, limit, offset)):
            yield self.unpack(row, doubtful)

    def count(self, where: str = "1", args: tuple = ()) -> int:
        return self.db.execute(f"SELECT COUNT(*) FROM events WHERE {where}", args).fetchone()[0]

    # ---- flags
    def replace_flags(self, flags: list, problems: list[dict]) -> None:
        with self.change() as db:
            db.execute("DELETE FROM flags")
            db.executemany("INSERT INTO flags VALUES(?,?,?,?)", [
                (n, f.subtype, f.confidence, f.model_dump_json()) for n, f in enumerate(flags, start=1)])
            db.execute("INSERT INTO info VALUES('rule_problems',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                       (json.dumps(problems, ensure_ascii=False),))


class Cache:
    """Finished work by the SHA-256 of the file, the settings used and the part. Shared by every case, so the same
    recording is transcribed once, and a run that was killed goes on from its last finished part."""

    def __init__(self) -> None:
        home().mkdir(parents=True, exist_ok=True)
        self.db = connect(home() / "cache.db")
        self.db.execute("CREATE TABLE IF NOT EXISTS cache(key TEXT PRIMARY KEY, value BLOB, made REAL)")
        self.hits = 0

    def get(self, *key: Any) -> Optional[dict]:
        row = self.db.execute("SELECT value FROM cache WHERE key=?", ("|".join(map(str, key)),)).fetchone()
        if row is None:
            return None
        self.hits += 1
        return json.loads(zlib.decompress(row[0]))

    def put(self, value: dict, *key: Any) -> None:
        self.db.execute("INSERT OR REPLACE INTO cache VALUES(?,?,?)",
                        ("|".join(map(str, key)), zlib.compress(json.dumps(value, ensure_ascii=False).encode()), time.time()))


def natural(name: str) -> list:
    """photo2 before photo10."""
    return [int(p) if p.isdigit() else p.lower() for p in re.split(r"(\d+)", name)]
